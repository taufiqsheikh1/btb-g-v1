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

import sys
import time
import traceback
import os
import csv
from datetime import datetime, timezone

from core import exchange, screener, risk_score
from flow import selector, order, pm
from paths import COOLDOWN, TICK_LOG, HEARTBEAT

# ── Timing ────────────────────────────────────────────────────────────────────
CHECK_INTERVAL_S = 5 * 60    # How often to check position / run pipeline
PM_INTERVAL_S    = 15 * 60   # Minimum gap between PM runs
PM_TOLERANCE_S   = 30        # Fire PM early if due within this window
RISK_JUMP_THRESHOLD = 0.30   # Trigger early PM if reversal risk jumps this much


def now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def sleep_until_next_tick(interval_s, stop_event=None):
    """Sleep until the next wall-clock multiple of interval_s."""
    now   = time.time()
    delta = interval_s - (now % interval_s)
    if delta < 5:
        delta += interval_s
    wake  = now + delta
    print(f"  ⏳  Next tick in {int(delta)}s  ({datetime.fromtimestamp(wake, tz=timezone.utc).strftime('%H:%M:%S UTC')})")
    while delta > 0:
        if stop_event and stop_event.is_set():
            return
        chunk = min(delta, 5)
        time.sleep(chunk)
        delta -= chunk


def _check_cooldown():
    """Return (is_cooling_down, reason) by checking the cooldown.json file."""
    try:
        import json
        if not os.path.exists(COOLDOWN):
            return False, ""
        with open(COOLDOWN) as f:
            state = json.load(f)
        until = state.get("cooldown_until", 0)
        if time.time() < until:
            remaining = int(until - time.time())
            return True, f"Cooldown from {state.get('reason','?')} — {remaining}s remaining"
        # Cooldown expired — clean up
        os.remove(COOLDOWN)
        return False, ""
    except Exception:
        return False, ""


def _update_heartbeat():
    """Write current UTC timestamp to heartbeat file."""
    try:
        with open(HEARTBEAT, "w") as f:
            f.write(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") + "\n")
    except Exception:
        pass


def _log_tick(has_position, action, details=""):
    """Append one row to tick_log.csv."""
    new = not os.path.exists(TICK_LOG) or os.path.getsize(TICK_LOG) == 0
    try:
        with open(TICK_LOG, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["timestamp", "has_position", "action", "details"])
            w.writerow([datetime.now(timezone.utc).isoformat(),
                        str(has_position), action, details])
    except Exception:
        pass


# ── Pipeline ──────────────────────────────────────────────────────────────────

def run_pipeline():
    """
    Full entry pipeline: screener → selector → order.
    Returns a (status, details) tuple:
        TRADE_PLACED | SCREENER_EMPTY | SCREENER_ERROR |
        SELECTOR_SKIP | SELECTOR_ERROR |
        ORDER_FAILED | ORDER_ERROR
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
            return "SCREENER_EMPTY", ""
        coins = result
        print(f"  ✅  Screener done — {len(coins)} candidate(s).")
    except Exception as e:
        print(f"  ❌  Screener error: {e}")
        traceback.print_exc()
        return "SCREENER_ERROR", str(e)

    # 2. Selector
    print("\n[2/3] 📐  Selector …")
    try:
        decision = selector.run()
        if not decision:
            print("  ⛔  Selector: no trade (SKIP or gate failed). Waiting.")
            return "SELECTOR_SKIP", ""
        print(f"  ✅  Decision: {decision['symbol']} {decision['direction']} "
              f"| RoM {decision.get('rom_pct')}% | conf {decision.get('confidence')}/100")
    except Exception as e:
        print(f"  ❌  Selector error: {e}")
        traceback.print_exc()
        return "SELECTOR_ERROR", str(e)

    # 3. Order
    print("\n[3/3] 📤  Placing order …")
    try:
        result = order.run(auto=True)
        if not result:
            print("  ⛔  Order not placed.")
            return "ORDER_FAILED", ""
        symbol    = result.get("symbol", "")
        direction = result.get("direction", "")
        entry     = result.get("entry", "")
        tp        = result.get("tp", "")
        lev       = result.get("leverage", "")
        print(f"  ✅  Order placed — {symbol} ID:{result.get('order_id')}")
        return "TRADE_PLACED", f"{symbol} {direction} @{entry} TP@{tp} {lev}x"
    except Exception as e:
        print(f"  ❌  Order error: {e}")
        traceback.print_exc()
        return "ORDER_ERROR", str(e)


# ── Main loop ─────────────────────────────────────────────────────────────────

def run(force_now=False, stop_event=None):
    print(f"\n{'═'*52}")
    print(f"  🤖  BTB-G Algo Looper started")
    print(f"  {now_str()}")
    print(f"{'═'*52}")
    print(f"  Pipeline cadence : every {CHECK_INTERVAL_S // 60} minutes")
    print(f"  PM cadence       : every {PM_INTERVAL_S // 60} minutes (position open)")
    print(f"  Stop             : Ctrl+C")
    print(f"{'═'*52}\n")

    last_pm_run = 0.0
    last_reversal_risk = 0.0

    if force_now:
        print(f"  ⚡  --now: running first tick immediately (dev mode)")
    else:
        _start_delta = CHECK_INTERVAL_S - (time.time() % CHECK_INTERVAL_S)
        if _start_delta >= 5:
            print(f"  ⏳  Waiting {int(_start_delta)}s for next wall-clock tick …")
            time.sleep(_start_delta)

    while True:
        if stop_event and stop_event.is_set():
            print(f"  🛑  Looper stopped by dashboard.  {now_str()}")
            break
        tick_start = time.time()
        _update_heartbeat()
        print(f"\n{'─'*52}")
        print(f"  🕐  Tick — {now_str()}")
        print(f"{'─'*52}")

        try:
            has_position = exchange.has_active_position()

            if has_position:
                pm_elapsed = tick_start - last_pm_run
                pm_due     = pm_elapsed >= (PM_INTERVAL_S - PM_TOLERANCE_S)

                # ── Reversal risk check (every tick while position open) ──────
                reversal_risk, risk_signals, pos_summary = risk_score.fetch_and_compute_risk()
                if reversal_risk is not None:
                    risk_jumped = (reversal_risk - last_reversal_risk) >= RISK_JUMP_THRESHOLD
                    print(f"  📊  Position open | reversal risk: {reversal_risk:.2f} "
                          f"(prev: {last_reversal_risk:.2f})"
                          + (" ⚠️  JUMPED" if risk_jumped else ""))
                    last_reversal_risk = reversal_risk
                else:
                    risk_jumped = False
                    print(f"  📊  Position open | reversal risk: N/A")

                trigger_early = risk_jumped and not pm_due
                if trigger_early:
                    print(f"  ⚠️  Reversal risk jumped — triggering PM early")
                elif pm_due:
                    print(f"  → PM due (elapsed {int(pm_elapsed)}s ≥ {PM_INTERVAL_S}s)")

                if pm_due or trigger_early:
                    pm.execute_strategy(
                        reversal_risk=reversal_risk or 0.0,
                        risk_signals=risk_signals,
                    )
                    last_pm_run = time.time()
                    _log_tick(True, "PM_EARLY" if trigger_early else "PM_RAN",
                              f"reversal_risk={reversal_risk}")
                else:
                    remaining = PM_INTERVAL_S - int(pm_elapsed)
                    print(f"  ⏸️   PM not due yet — {remaining}s remaining.")
                    _log_tick(True, "PM_SKIPPED",
                              f"{remaining}s remaining, risk={reversal_risk}")
            else:
                print(f"  🟢  No active position.")
                last_reversal_risk = 0.0  # Reset when position closes

                cooling, reason = _check_cooldown()
                if cooling:
                    print(f"  🧊  {reason}")
                    _log_tick(False, "COOLDOWN", reason)
                else:
                    status, details = run_pipeline()
                    _log_tick(False, status, details)

        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"\n  ⚠️  Unhandled error in tick: {e}")
            traceback.print_exc()
            print("  Continuing to next tick …")
            _log_tick(False, "ERROR", str(e))

        sleep_until_next_tick(CHECK_INTERVAL_S, stop_event)


if __name__ == "__main__":
    force_now = "--now" in sys.argv or "-n" in sys.argv
    try:
        run(force_now=force_now)
    except KeyboardInterrupt:
        print(f"\n\n  🛑  Looper stopped by user.  {now_str()}\n")
