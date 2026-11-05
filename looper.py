"""
looper.py — Autonomous trading loop
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Every 5 minutes:
  - No position  → sweep stale orders on all coins, then run full SGSO flow
                   (screener → Gemini → order) on even ticks.
  - Position exists → run PM only if 15 minutes have passed since last PM run,
                      otherwise just wait for the next 5-minute tick.
  - Weekend pause (Sat/Sun UTC, flat, verified zero orders) → hibernate
    until Monday 00:00 UTC instead of poking Bybit. A live position keeps
    normal 5-min checks + 15-min PM all weekend.

Timing is wall-clock aligned: sleeps until the next exact tick so cycles
don't drift even if work takes variable time.

Timing is wall-clock aligned: sleeps until the next exact tick so cycles
don't drift even if work takes variable time.

Run:
    python3 looper.py
Stop:
    Ctrl+C
"""

import time
import traceback
from datetime import datetime, timedelta, timezone

import config
from core import exchange, screener
from flow import gemini_screen, order, pm
from agent import runner as agent_runner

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


def seconds_until_monday_utc():
    """Seconds from now until next Monday 00:00 UTC (weekend hibernation)."""
    now_dt     = datetime.now(timezone.utc)
    days_ahead = (7 - now_dt.weekday()) % 7 or 7
    next_mon   = (now_dt + timedelta(days=days_ahead)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return max(0.0, (next_mon - now_dt).total_seconds())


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

            if active and getattr(config, "AGENT_ENABLED", False):
                agent_runner.tick()
                last_pm_time = time.time()
            elif active:
                elapsed_since_pm = time.time() - last_pm_time
                if elapsed_since_pm >= PM_INTERVAL_SECONDS - PM_TOLERANCE_SECONDS:
                    run_pm()
                    last_pm_time = time.time()
                else:
                    remaining = PM_INTERVAL_SECONDS - elapsed_since_pm
                    print(f"    ⏸️   Position held — PM not due yet "
                          f"({remaining:.0f}s until next PM run).")
            else:
                weekend_off = not getattr(config, "WEEKEND_TRADING_ENABLED", False)
                if weekend_off and is_weekend_utc():
                    # Weekend hibernation: sweep stale orders, verify clean, sleep till Monday.
                    # Safe because with zero live orders no position can open while asleep.
                    # PM stays out of it — there is nothing to manage.
                    print(f"    😴  Weekend pause + flat — sweeping stale orders, then hibernating.")
                    exchange.cancel_all_open_orders()
                    remaining = exchange.count_open_orders()
                    if remaining == 0:
                        wait = seconds_until_monday_utc()
                        print(f"    ✅  Account clean (0 positions, 0 orders) — "
                              f"sleeping {wait / 3600:.1f}h till Monday 00:00 UTC.")
                        print(f"    (Service restart interrupts sleep immediately.)")
                        deadline = time.time() + wait
                        while time.time() < deadline:
                            time.sleep(min(3600, deadline - time.time()))
                        print(f"    🌅  Weekend over — resuming normal loop.")
                    else:
                        print(f"    ⚠️  {remaining} order(s) still live — NOT sleeping, keeping 5-min watch.")
                else:
                    tick_index = int(time.time()) // CHECK_INTERVAL_SECONDS
                    if tick_index % 2 == 1:
                        print(f"    ⏳  SGSO runs every 10 min — entry check on next even tick, waiting.")
                    else:
                        # Flat-state sweep first: any live order is stale (SGSO outcome
                        # independent — sweep runs whether a new entry follows or not).
                        # Fresh entries placed below get a full ~10-min fill window.
                        print(f"    ✅  No active positions — sweeping stale orders, then running SGSO.")
                        exchange.cancel_all_open_orders()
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
