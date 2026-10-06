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

import config
from core import exchange, screener
from flow import gemini_screen, order, pm

# ── Config ────────────────────────────────────────────────────────────────────
CHECK_INTERVAL_SECONDS = 5 * 60    # position check + SGSO cadence
PM_INTERVAL_SECONDS    = 15 * 60   # minimum gap between PM runs
PM_TOLERANCE_SECONDS   = 30        # fire PM early if due within this window


# ── Helpers ───────────────────────────────────────────────────────────────────

def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def is_weekend_utc():
    """Returns True on Saturday (5) or Sunday (6) UTC."""
    return datetime.now(timezone.utc).weekday() >= 5


def sleep_until_next_tick(interval_seconds):
    """
    Sleep until the next wall-clock multiple of interval_seconds.
    e.g. with interval=300, ticks land at :00, :05, :10, :15 … regardless
    of how long the previous cycle took.
    """
    now_ts    = time.time()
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
    print(f"  ⏱️   Position check        : every {CHECK_INTERVAL_SECONDS // 60} minutes")
    print(f"  ⏱️   SGSO entries          : every {CHECK_INTERVAL_SECONDS // 60 * 2} minutes (even ticks)")
    print(f"  ⏱️   Position Manager (PM)  : every {PM_INTERVAL_SECONDS // 60} minutes")
    print(f"{'━'*55}")
    print("  Press Ctrl+C to stop.\n")

    cycle        = 0
    last_pm_time = 0.0

    while True:
        cycle += 1
        print(f"\n{'─'*55}")
        print(f"  ⏱️   CYCLE #{cycle} — {now()}")
        print(f"{'─'*55}")

        print(f"\n  🔎  Checking for active positions …")
        try:
            active = exchange.has_active_position()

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
                tick_index = int(time.time()) // CHECK_INTERVAL_SECONDS
                if tick_index % 2 == 1:
                    print(f"    ⏳  SGSO runs every 10 min — entry check on next even tick, waiting.")
                else:
                    weekend_off = not getattr(config, "WEEKEND_TRADING_ENABLED", False)
                    if weekend_off and is_weekend_utc():
                        print(f"    ⏸️  Weekend pause — skipping SGSO (PM still active if position opens).")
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
