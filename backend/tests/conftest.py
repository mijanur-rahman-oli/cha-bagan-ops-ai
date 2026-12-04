"""Unit tests run on the in-memory store, even when .env points DATABASE_URL at PostgreSQL.
test_postgres_persistence.py injects PostgresAuditStore explicitly instead."""
import os

os.environ["STORAGE_ADAPTER"] = "memory"
# Offline by default: fixture telemetry and a no-op self-telemetry exporter. test_wave3d_otel_and_swap.py swaps both
# explicitly (env + injected httpx transports), so no test ever needs the docker stack.
os.environ["TELEMETRY_ADAPTER"] = "fixture"
os.environ["OTEL_SDK_DISABLED"] = "true"
