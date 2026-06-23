"""
db.py — Shared SQLite helpers for the dash module.
All reads and writes to pnl.db go through here.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from paths import PNL_DB

DB_PATH = Path(PNL_DB)


def get_conn():
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            order_id      TEXT PRIMARY KEY,
            symbol        TEXT,
            side          TEXT,
            qty           REAL,
            avg_entry     REAL,
            avg_exit      REAL,
            closed_pnl    REAL,
            closed_size   REAL,
            leverage      REAL,
            created_ms    INTEGER,
            updated_ms    INTEGER,
            timestamp_utc TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_updated_ms ON trades(updated_ms)
    """)
    conn.commit()
    return conn


def latest_stored_ms(conn):
    """Return updated_ms of the most recent trade in DB, or None if empty."""
    row = conn.execute("SELECT MAX(updated_ms) FROM trades").fetchone()
    return row[0] if row and row[0] else None


def insert_records(conn, records):
    """
    Insert a list of raw Bybit closed-PnL records into trades.
    Silently skips duplicates (INSERT OR IGNORE keyed on order_id).
    Returns count of newly inserted rows.
    """
    inserted = 0
    for r in records:
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO trades
                    (order_id, symbol, side, qty, avg_entry, avg_exit,
                     closed_pnl, closed_size, leverage, created_ms,
                     updated_ms, timestamp_utc)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    r.get("orderId", ""),
                    r.get("symbol", ""),
                    r.get("side", ""),
                    float(r.get("qty", 0)),
                    float(r.get("avgEntryPrice", 0)),
                    float(r.get("avgExitPrice", 0)),
                    float(r.get("closedPnl", 0)),
                    float(r.get("closedSize", 0)),
                    float(r.get("leverage", 0)),
                    int(r.get("createdTime", 0)),
                    int(r.get("updatedTime", 0)),
                    datetime.fromtimestamp(
                        int(r.get("updatedTime", 0)) / 1000, tz=timezone.utc
                    ).isoformat(),
                ),
            )
            if conn.execute("SELECT changes()").fetchone()[0]:
                inserted += 1
        except Exception as e:
            print(f"   ⚠️  Skipping record {r.get('orderId', '?')}: {e}")
    conn.commit()
    return inserted


def fetch_range(session, start_ms, end_ms, page_limit=100):
    """
    Page through Bybit get_closed_pnl from start_ms to end_ms.
    Yields one list of raw records per page.
    """
    cursor = None
    page   = 0

    while True:
        page += 1
        kwargs = dict(
            category  = "linear",
            limit     = page_limit,
            startTime = start_ms,
            endTime   = end_ms,
        )
        if cursor:
            kwargs["cursor"] = cursor

        try:
            resp = session.get_closed_pnl(**kwargs)
        except Exception as e:
            print(f"   ❌ API error on page {page}: {e}")
            break

        if resp.get("retCode") != 0:
            print(f"   ❌ Bybit error {resp.get('retCode')}: {resp.get('retMsg')}")
            break

        result  = resp.get("result", {})
        records = result.get("list", [])
        cursor  = result.get("nextPageCursor", "")

        if not records:
            break

        yield records, page

        if not cursor:
            break


def db_summary(conn):
    """Return (total_trades, total_pnl) from the DB."""
    total_trades = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    total_pnl    = conn.execute("SELECT SUM(closed_pnl) FROM trades").fetchone()[0] or 0.0
    return total_trades, total_pnl