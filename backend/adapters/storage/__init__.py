"""Storage adapters for the AuditStore port (memory for unit tests, postgres for shared multi-instance state)."""


class StoreBusy(Exception):
    """A cross-instance lock could not be taken in time; the caller should retry the request."""
