"""Reads .env, config/agent.yaml and config/slo.yaml (re-read whenever the file changes)."""
from __future__ import annotations

import copy
import os
import threading
from pathlib import Path
from typing import Any, Mapping

import yaml

from backend.core.domain.config import ConfigError, SloConfig


def load_env(path: Path) -> None:
    """Minimal .env loader; real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip("\"'")
        os.environ.setdefault(key.strip(), value)


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(path.name, f"cannot be read: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(path.name, "must contain a mapping")
    return data


class SloConfigProvider:
    """The file is the source of truth. PUT /slo overrides in memory until the file is edited again."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._override: dict[str, Any] | None = None
        self._override_mtime = 0

    def raw(self) -> dict[str, Any]:
        with self._lock:
            if self._override is not None and self._path.stat().st_mtime_ns == self._override_mtime:
                return copy.deepcopy(self._override)
            self._override = None
            return load_yaml(self._path)

    def source(self) -> str:
        with self._lock:
            self.raw()
            return "runtime override" if self._override is not None else str(self._path.name)

    def __call__(self) -> SloConfig:
        return SloConfig.from_mapping(self.raw())

    def update(self, patch: Mapping[str, Any]) -> SloConfig:
        """Merge a partial update, validate, then apply. Invalid input changes nothing."""
        with self._lock:
            data = self.raw()
            services = data.get("services", {})
            target = patch.get("service") or next(iter(services), None)
            if target not in services:
                raise KeyError(target)
            for key in ("objective", "window_days"):
                if patch.get(key) is not None:
                    services[target][key] = patch[key]
            for change in patch.get("exclusions") or []:
                rules = data.setdefault("exclusions", [])
                rule = next((r for r in rules if r["id"] == change["id"]), None)
                values = {k: v for k, v in change.items() if v is not None}
                if rule is None:
                    rules.append(values)
                else:
                    rule.update(values)
            for key in ("burn_rate_ladder", "history_assumption"):
                if patch.get(key) is not None:
                    data[key] = patch[key]
            if patch.get("sev1_burn_factor") is not None:
                data.setdefault("severity", {})["sev1_burn_factor"] = patch["sev1_burn_factor"]
            config = SloConfig.from_mapping(data)
            self._override = data
            self._override_mtime = self._path.stat().st_mtime_ns
            return config
