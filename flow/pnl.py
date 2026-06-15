"""
pnl.py — Fetch and display Closed PnL history from Bybit.
Retrieves the last 50 closed positions for linear (USDT) contracts.
Saves results to logs/pnl_history.json.

Run standalone:
    python3 -m flow.pnl
"""

import json
import config
from pybit.unified_trading import HTTP
from datetime import datetime, timezone
from paths import PNL_HISTORY


def run():
    # Load credentials safely
    bybit_api_key    = getattr(config, "BYBIT_API_KEY",    getattr(config, "API_KEY",    None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))

    if not bybit_api_key or not bybit_api_secret:
        print("❌ Bybit credentials missing in config.py.")
        return

    # Respect TESTNET flag — matches order.py and pm.py behaviour
    session = HTTP(
        testnet=getattr(config, "TESTNET", False),
        api_key=bybit_api_key,
        api_secret=bybit_api_secret,
    )

    print("\n📊 Fetching Closed PnL History (Linear/USDT) ...\n")

    try:
        response = session.get_closed_pnl(category="linear", limit=50)

        if response.get("retCode") != 0:
            print(f"❌ Bybit Error {response.get('retCode')}: {response.get('retMsg')}")
            return

        records = response.get("result", {}).get("list", [])

        if not records:
            print("  ℹ️ No closed PnL records found on this account.")
            return

        # ── Build structured rows ─────────────────────────────────────────────
        rows = []
        total_pnl = 0.0

        for r in records:
            updated_ms  = int(r.get("updatedTime", 0))
            updated_sec = updated_ms / 1000
            dt_utc      = datetime.fromtimestamp(updated_sec, tz=timezone.utc)
            dt_local    = datetime.fromtimestamp(updated_sec)  # local wall clock for display

            pnl = float(r.get("closedPnl", 0))
            total_pnl += pnl

            rows.append({
                "timestamp_utc": dt_utc.isoformat(),
                "symbol":        r.get("symbol", "N/A"),
                "side":          r.get("side",   "N/A"),
                "qty":           r.get("qty",    "0"),
                "avg_entry":     float(r.get("avgEntryPrice", 0)),
                "closed_pnl":    round(pnl, 6),
                # display-only string kept for the console table
                "_dt_local":     dt_local.strftime("%Y-%m-%d %H:%M:%S"),
            })

        # ── Console table ─────────────────────────────────────────────────────
        print(f"{'─'*85}")
        print(f"  {'Time (Local)':<20} | {'Symbol':<12} | {'Side':<5} | {'Qty':<8} | {'Avg Entry':<10} | {'Closed PnL':>10}")
        print(f"{'─'*85}")

        for row in rows:
            pnl_str = f"+{row['closed_pnl']:.4f}" if row["closed_pnl"] > 0 else f"{row['closed_pnl']:.4f}"
            print(
                f"  {row['_dt_local']:<20} | {row['symbol']:<12} | {row['side']:<5} | "
                f"{row['qty']:<8} | {row['avg_entry']:<10.4f} | {pnl_str:>10}"
            )

        print(f"{'─'*85}")
        total_label = f"TOTAL REALIZED PnL (Last {len(rows)} closures):"
        total_str   = f"+{total_pnl:.4f}" if total_pnl > 0 else f"{total_pnl:.4f}"
        print(f"  {total_label:<66} | {total_str:>10} USDT")
        print(f"{'─'*85}\n")

        # ── Save to logs/pnl_history.json ────────────────────────────────────
        # Strip the display-only key before persisting
        clean_rows = [{k: v for k, v in row.items() if k != "_dt_local"} for row in rows]

        output = {
            "fetched_at":  datetime.now(timezone.utc).isoformat(),
            "testnet":     getattr(config, "TESTNET", False),
            "count":       len(clean_rows),
            "total_pnl":   round(total_pnl, 6),
            "records":     clean_rows,
        }

        with open(PNL_HISTORY, "w") as f:
            json.dump(output, f, indent=2)

        print(f"💾  PnL history saved to pnl_history.json\n")
        return output

    except Exception as e:
        print(f"❌ Failed to fetch PnL history: {e}")


if __name__ == "__main__":
    run()
