"""
looper.py — Autonomous trading loop

Every 5 minutes (wall-clock aligned):
  - No position  → run full pipeline: screener → selector → order
  - Position open → run PM if 15 minutes have elapsed since last PM run

Timing is wall-clock aligned (:00, :05, :10 …) so cycles never drift
regardless of how long each stage takes.

Run:
    python3 looper.py
Stop:
    Ctrl+C
"""

import time
import traceback
from datetime import datetime, timezone

from core import exchange, screener
from flow import selector, order, pm

# ── Timing ────────────────────────────────────────────────────────────────────
CHECK_INTERVAL_S = 5 * 60    # How often to check position / run pipeline
PM_INTERVAL_S    = 15 * 60   # Minimum gap between PM runs
PM_TOLERANCE_S   = 30        # Fire PM early if due within this window


def now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def sleep_until_next_tick(interval_s):
    """Sleep until the next wall-clock multiple of interval_s."""
    now   = time.time()
    delta = interval_s - (now % interval_s)
    if delta < 5:
        delta += interval_s
    wake  = now + delta
    print(f"  ⏳  Next tick in {int(delta)}s  ({datetime.fromtimestamp(wake, tz=timezone.utc).strftime('%H:%M:%S UTC')})")
    time.sleep(delta)


# ── Pipeline ──────────────────────────────────────────────────────────────────

def run_pipeline():
    """
    Full entry pipeline: screener → selector → order.
    Returns True if an order was placed, False otherwise.
    """
    print(f"\n{'━'*52}")
    print(f"  🚀  NO POSITION — Running entry pipeline")
    print(f"{'━'*52}\n")

    # 1. Screener
    print("[1/3] 🔍  Screener …")
    try:
        result = screener.run()
        if not result:
            print("  ⛔  Screener: no candidates. Skipping cycle.")
            return False
        coins = result.get("coins", [])
        print(f"  ✅  Screener done — {len(coins)} candidate(s).")
    except Exception as e:
        print(f"  ❌  Screener error: {e}")
        traceback.print_exc()
        return False

    # 2. Selector
    print("\n[2/3] 📐  Selector …")
    try:
        decision = selector.run()
        if not decision:
            print("  ⛔  Selector: no trade (SKIP or gate failed). Waiting.")
            return False
        print(f"  ✅  Decision: {decision['symbol']} {decision['direction']} "
              f"| RoM {decision.get('rom_pct')}% | conf {decision.get('confidence')}/100")
    except Exception as e:
        print(f"  ❌  Selector error: {e}")
        traceback.print_exc()
        return False

    # 3. Order
    print("\n[3/3] 📤  Placing order …")
    try:
        result = order.run(auto=True)
        if not result:
            print("  ⛔  Order not placed.")
            return False
        print(f"  ✅  Order placed — {result.get('symbol')} ID:{result.get('order_id')}")
        return True
    except Exception as e:
        print(f"  ❌  Order error: {e}")
        traceback.print_exc()
        return False


# ── Main loop ─────────────────────────────────────────────────────────────────

def run():
    print(f"\n{'═'*52}")
    print(f"  🤖  BTB-G Algo Looper started")
    print(f"  {now_str()}")
    print(f"{'═'*52}")
    print(f"  Pipeline cadence : every {CHECK_INTERVAL_S // 60} minutes")
    print(f"  PM cadence       : every {PM_INTERVAL_S // 60} minutes (position open)")
    print(f"  Stop             : Ctrl+C")
    print(f"{'═'*52}\n")

    last_pm_run = 0.0

    while True:
        tick_start = time.time()
        print(f"\n{'─'*52}")
        print(f"  🕐  Tick — {now_str()}")
        print(f"{'─'*52}")

        try:
            has_position = exchange.has_active_position()

            if has_position:
                pm_elapsed = tick_start - last_pm_run
                pm_due     = pm_elapsed >= (PM_INTERVAL_S - PM_TOLERANCE_S)
                print(f"  📊  Position open | PM elapsed: {int(pm_elapsed)}s "
                      f"(due at {PM_INTERVAL_S}s) → {'RUN' if pm_due else 'WAIT'}")

                if pm_due:
                    pm.execute_strategy()
                    last_pm_run = time.time()
                else:
                    remaining = PM_INTERVAL_S - int(pm_elapsed)
                    print(f"  ⏸️   PM not due yet — {remaining}s remaining.")
            else:
                print(f"  🟢  No active position.")
                run_pipeline()

        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"\n  ⚠️  Unhandled error in tick: {e}")
            traceback.print_exc()
            print("  Continuing to next tick …")

        sleep_until_next_tick(CHECK_INTERVAL_S)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print(f"\n\n  🛑  Looper stopped by user.  {now_str()}\n")
