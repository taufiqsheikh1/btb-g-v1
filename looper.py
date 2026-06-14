"""
looper.py — Autonomous trading loop
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Every 5 minutes:
  - No position  → run full SGSO flow (screener → Gemini → order).
  - Position exists → run PM only if 15 minutes have passed since last PM run,
                      otherwise just wait for the next 5-minute tick.

Timing is wall-clock aligned: sleeps until the next exact tick so cycles
don't drift even if work takes variable time.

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

from core import screener
from flow import gemini_screen, order, pm

# ── Config ────────────────────────────────────────────────────────────────────
CHECK_INTERVAL_SECONDS = 5 * 60    # position check + SGSO cadence
PM_INTERVAL_SECONDS    = 15 * 60   # minimum gap between PM runs
PM_TOLERANCE_SECONDS   = 30        # fire PM early if due within this window


# ── Helpers ───────────────────────────────────────────────────────────────────

def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def make_session():
    bybit_api_key    = getattr(config, "BYBIT_API_KEY",    getattr(config, "API_KEY",    None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))
    if not bybit_api_key or not bybit_api_secret:
        raise RuntimeError("Bybit API keys missing in config.py")
    return HTTP(testnet=getattr(config, "TESTNET", False), api_key=bybit_api_key, api_secret=bybit_api_secret)


def has_active_position(session):
    """
    Returns True if there is at least one open linear position with a non-zero size.
    Raises on API failure so the caller can handle it defensively.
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
            print(f"    📌  Active position: {symbol} {side} | size={size}")
            return True
    return False


def sleep_until_next_tick(interval_seconds):
    """
    Sleep until the next wall-clock multiple of interval_seconds.
    e.g. with interval=300, ticks land at :00, :05, :10, :15 … regardless
    of how long the previous cycle took.
    """
    now_ts   = time.time()
    next_tick = (now_ts // interval_seconds + 1) * interval_seconds
    sleep_for = next_tick - now_ts
    next_dt   = datetime.fromtimestamp(next_tick, tz=timezone.utc).strftime("%H:%M:%S UTC")
    print(f"  ⏳  Sleeping {sleep_for:.0f}s → next tick at {next_dt}")
    time.sleep(sleep_for)


# ── Branch functions ──────────────────────────────────────────────────────────

def run_pm():
    print(f"\n{'═'*55}")
    print(f"  📊  POSITION DETECTED — Launching Position Manager …")
    print(f"{'═'*55}")
    try:
        pm.execute_strategy()
        print(f"\n  ✅  PM completed successfully.")
    except Exception as e:
        print(f"\n  ❌  PM error: {e}")
        traceback.print_exc()


def run_sgso():
    print(f"\n{'═'*55}")
    print(f"  🚀  NO POSITION — Starting SGSO auto-flow …")
    print(f"{'═'*55}")

    # Step 1: Screener
    print(f"\n[1/3] 🔍  Running screener …")
    try:
        screener_result = screener.run()
        if not screener_result:
            print("  ⛔  Screener returned no candidates. Skipping cycle.")
            return
        print("  ✅  Screener completed.")
    except Exception as e:
        print(f"  ❌  Screener error: {e}")
        traceback.print_exc()
        return

    # Step 2: Gemini
    print(f"\n[2/3] 🤖  Running Gemini screen …")
    try:
        decision = gemini_screen.run()
        if not decision:
            print("  ⛔  Gemini returned no decision. Skipping cycle.")
            return
        print(f"  ✅  Decision: {decision.get('symbol')} {decision.get('direction')} "
              f"| Entry={decision.get('entry')} TP={decision.get('tp')} Lev={decision.get('leverage')}x")
    except Exception as e:
        print(f"  ❌  Gemini error: {e}")
        traceback.print_exc()
        return

    # Step 3: Order
    print(f"\n[3/3] 📤  Placing order …")
    try:
        result = order.run(auto=True)
        if result:
            print(f"  ✅  Order placed: {result.get('order_id')}")
        else:
            print("  ⚠️  Order module returned no result (SKIP or error).")
    except Exception as e:
        print(f"  ❌  Order error: {e}")
        traceback.print_exc()


# ── Main loop ─────────────────────────────────────────────────────────────────

def main():
    print(f"\n{'━'*55}")
    print(f"  🔄  LOOPER STARTED")
    print(f"  📅  {now()}")
    print(f"  ⏱️   Position check + SGSO  : every {CHECK_INTERVAL_SECONDS // 60} minutes")
    print(f"  ⏱️   Position Manager (PM)  : every {PM_INTERVAL_SECONDS // 60} minutes")
    print(f"{'━'*55}")
    print("  Press Ctrl+C to stop.\n")

    cycle        = 0
    last_pm_time = 0.0   # epoch seconds of last PM run

    while True:
        cycle += 1
        print(f"\n{'─'*55}")
        print(f"  ⏱️   CYCLE #{cycle} — {now()}")
        print(f"{'─'*55}")

        try:
            session = make_session()
        except RuntimeError as e:
            print(f"  ❌  Session error: {e}")
            sleep_until_next_tick(CHECK_INTERVAL_SECONDS)
            continue

        print(f"\n  🔎  Checking for active positions …")
        try:
            active = has_active_position(session)

            if active:
                elapsed_since_pm = time.time() - last_pm_time
                if elapsed_since_pm >= PM_INTERVAL_SECONDS - PM_TOLERANCE_SECONDS:
                    run_pm()
                    last_pm_time = time.time()
                else:
                    remaining = PM_INTERVAL_SECONDS - elapsed_since_pm
                    print(f"    ⏸️   Position held — PM not due yet "
                          f"({remaining:.0f}s until next PM run).")
            else:
                print(f"    ✅  No active positions — running SGSO.")
                run_sgso()

        except Exception as e:
            print(f"  ❌  Position check failed: {e}")
            traceback.print_exc()
            print(f"  ⚠️   Skipping cycle to protect existing positions.")

        print(f"\n{'─'*55}")
        print(f"  🕐  Cycle #{cycle} done — {now()}")
        print(f"{'─'*55}")
        sleep_until_next_tick(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n\n  🛑  Looper stopped by user (Ctrl+C). Goodbye.\n")
