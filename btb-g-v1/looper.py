"""
looper.py — 15-minute autonomous trading loop
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Every 15 minutes:
  1. Check Bybit for any active linear position.
  2a. Position EXISTS  → run pm.py (position manager).
  2b. No position      → run SGSO flow (screener → gemini_screen → order, fully auto).

Run:
    python3 looper.py
Stop:
    Ctrl+C
"""

import time
import traceback
from datetime import datetime, timezone

from pybit.unified_trading import HTTP
import config

# ── Imports for SGSO modules ──────────────────────────────────────────────────
import screener
import gemini_screen
import order
import pm

# ── Config ────────────────────────────────────────────────────────────────────
LOOP_INTERVAL_SECONDS = 15 * 60   # 15 minutes


# ── Helpers ───────────────────────────────────────────────────────────────────

def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def make_session():
    bybit_api_key    = getattr(config, "BYBIT_API_KEY",    getattr(config, "API_KEY",    None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))
    if not bybit_api_key or not bybit_api_secret:
        raise RuntimeError("Bybit API keys missing in config.py")
    return HTTP(testnet=False, api_key=bybit_api_key, api_secret=bybit_api_secret)


def has_active_position(session):
    """
    Returns True if there is at least one open linear position with a non-zero size.
    Checks all USDT-settled linear perpetual positions.
    Raises exception on API failure so the loop caller can handle it defensively.
    """
    response = session.get_positions(category="linear", settleCoin="USDT")
    if response.get("retCode", 0) != 0:
        raise ValueError(f"Bybit error {response.get('retCode')}: {response.get('retMsg')}")
    positions = response.get("result", {}).get("list", [])
    for pos in positions:
        size = float(pos.get("size", 0))
        if size > 0:
            symbol = pos.get("symbol", "?")
            side   = pos.get("side", "?")
            print(f"    📌  Active position detected: {symbol} {side} | size={size}")
            return True
    return False


# ── Branch functions ──────────────────────────────────────────────────────────

def run_pm():
    """Run pm.py (position manager) once."""
    print(f"\n{'═'*55}")
    print(f"  📊  POSITION DETECTED — Launching Position Manager …")
    print(f"{'═'*55}")
    try:
        pm.execute_strategy()
        print(f"\n  ✅  pm.py completed successfully.")
    except Exception as e:
        print(f"\n  ❌  pm.py raised an error: {e}")
        traceback.print_exc()


def run_sgso():
    """
    Run the full SGSO automated flow:
      screener → gemini_screen → order (auto=True, no confirmation prompt).
    Aborts the chain early if any step fails.
    """
    print(f"\n{'═'*55}")
    print(f"  🚀  NO POSITION — Starting SGSO auto-flow …")
    print(f"{'═'*55}")

    # ── Step 1: Screener ──────────────────────────────────────────────────────
    print(f"\n[1/3] 🔍  Running screener.py …")
    try:
        screener_result = screener.run()
        if not screener_result:
            print("  ⛔  Screener returned no result. Skipping this cycle.")
            return
        print("  ✅  Screener completed.")
    except Exception as e:
        print(f"  ❌  screener.py error: {e}")
        traceback.print_exc()
        return

    # ── Step 2: Gemini Screen ─────────────────────────────────────────────────
    print(f"\n[2/3] 🤖  Running gemini_screen.py …")
    try:
        decision = gemini_screen.run()
        if not decision:
            print("  ⛔  Gemini returned no decision. Skipping this cycle.")
            return
        print(f"  ✅  Gemini decision: {decision.get('symbol')} {decision.get('direction')} "
              f"| Entry={decision.get('entry')} TP={decision.get('tp')} Lev={decision.get('leverage')}x")
    except Exception as e:
        print(f"  ❌  gemini_screen.py error: {e}")
        traceback.print_exc()
        return

    # ── Step 3: Order (auto mode — no confirmation) ───────────────────────────
    print(f"\n[3/3] 📤  Running order.py (auto mode) …")
    try:
        result = order.run(auto=True)
        if result:
            print(f"  ✅  Order placed successfully: {result.get('order_id')}")
        else:
            print("  ⚠️  order.py completed but returned no result (SKIP or error).")
    except Exception as e:
        print(f"  ❌  order.py error: {e}")
        traceback.print_exc()


# ── Main loop ─────────────────────────────────────────────────────────────────

def main():
    print(f"\n{'━'*55}")
    print(f"  🔄  LOOPER STARTED — cycle every {LOOP_INTERVAL_SECONDS // 60} minutes")
    print(f"  🕐  {now()}")
    print(f"{'━'*55}")
    print("  Press Ctrl+C to stop.\n")

    cycle = 0
    while True:
        cycle += 1
        print(f"\n{'─'*55}")
        print(f"  ⏱️   CYCLE #{cycle} — {now()}")
        print(f"{'─'*55}")

        # Build a fresh session each cycle (avoids stale connections)
        try:
            session = make_session()
        except RuntimeError as e:
            print(f"  ❌  Session error: {e}")
            print(f"  ⏳  Retrying next cycle in {LOOP_INTERVAL_SECONDS // 60} minutes …\n")
            time.sleep(LOOP_INTERVAL_SECONDS)
            continue

        # ── Position check ────────────────────────────────────────────────────
        print(f"\n  🔎  Checking for active positions …")
        try:
            active = has_active_position(session)
            if active:
                run_pm()
            else:
                print(f"    ✅  No active positions found.")
                run_sgso()
        except Exception as e:
            print(f"  ❌  Position audit check failed: {e}")
            traceback.print_exc()
            print(f"  ⏳  Skipping cycle to protect existing positions. Retrying next cycle.")

        # ── Wait for next cycle ───────────────────────────────────────────────
        print(f"\n{'─'*55}")
        print(f"  ⏳  Cycle #{cycle} done. Next check in {LOOP_INTERVAL_SECONDS // 60} minutes …")
        print(f"  🕐  {now()}")
        print(f"{'─'*55}\n")
        time.sleep(LOOP_INTERVAL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n\n  🛑  Looper stopped by user (Ctrl+C). Goodbye.\n")
