"""Unit tests run on the in-memory store, even when .env points DATABASE_URL at PostgreSQL.
test_postgres_persistence.py injects PostgresAuditStore explicitly instead."""
import os

os.environ["STORAGE_ADAPTER"] = "memory"
