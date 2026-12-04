"""Dataclasses to JSON-ready values. Datetimes: UTC value plus a UTC+6 display field."""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping

from backend.core.domain.models import to_display


def to_jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        for f in fields(value):
            name = f.name.lstrip("_")
            item = getattr(value, f.name)
            out[name] = to_jsonable(item)
            if isinstance(item, datetime):
                out[f"{name}_display"] = to_display(item)
        return out
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Mapping):
        return {k: to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return value
