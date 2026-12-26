"""Add report timestamps to existing stores without assigning dates to old rows."""

TABLES = ("execution_events", "execution_chains", "compaction_events",
          "pending_evidence", "delivery_receipts", "delivery_retry")


def ensure_clock(db, table):
    if table not in TABLES:
        raise ValueError("unknown report timestamp table")
    # The writer owns the transaction. Never perform schema upgrades from a report.
    if not any(column[1] == "recorded_at" for column in db.execute(f"PRAGMA table_info({table})")):
        db.execute(f"ALTER TABLE {table} ADD COLUMN recorded_at TEXT")
    db.execute(f"CREATE INDEX IF NOT EXISTS {table}_report_clock ON {table}(recorded_at)")
