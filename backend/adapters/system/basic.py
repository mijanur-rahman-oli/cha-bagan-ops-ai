"""Clock and Notification adapters."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

log = logging.getLogger("ops.notify")


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class LogNotification:
    def notify(self, incident_id: str, severity: str, message: str) -> None:
        log.warning("%s %s %s", incident_id, severity, message)
