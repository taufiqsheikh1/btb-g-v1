"""
pnl.py — Manual incremental PnL updater.

Detects the latest trade already in pnl.db and fetches everything
from that point to now. Safe to run anytime — duplicates are ignored.

Run manually from the project root:
    python3 dash/pnl.py
"""

import os as _os
import sys as _sys

# Ensure project root is on sys.path regardless of how this script is launched
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from datetime import datetime, timezone
from core.exchange import _session as _bybit_session
from dash.db import get_conn, latest_stored_ms, fetch_range, insert_records, db_summary


def run():
    conn      = get_conn()
    latest_ms = latest_stored_ms(conn)

    if not latest_ms:
        print("⚠️  DB is empty — run fetch_history.py first to seed from June 12.")
        conn.close()
        return

    from_ms = latest_ms + 1
    now_ms  = int(datetime.now(timezone.utc).timestamp() * 1000)
    from_dt = datetime.fromtimestamp(from_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print(f"\n🔄  PnL update — {from_dt} → now\n")

    total_new   = 0
    total_pages = 0

    for records, page in fetch_range(_bybit_session, from_ms, now_ms):
        total_pages += 1
        new = insert_records(conn, records)
        total_new += new
        print(f"   📄 Page {page}: {len(records)} fetched, {new} new")

    total_trades, total_pnl = db_summary(conn)
    conn.close()

    print(f"\n{'─'*50}")
    if total_pages == 0:
        print("  ℹ️  Already up to date — no new trades.")
    else:
        print(f"  ✅  {total_new} new trade(s) added")
    print(f"  📊  Total in DB : {total_trades} trades")
    print(f"  💰  Total PnL   : {'+' if total_pnl >= 0 else ''}{total_pnl:.4f} USDT")
    print(f"{'─'*50}\n")


if __name__ == "__main__":
    run()
