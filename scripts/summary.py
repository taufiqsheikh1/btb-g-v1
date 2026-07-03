"""
scripts/summary.py — Monitoring summary

Reads log files (tick_log.csv, cycle_log.csv, pm_history.csv, heartbeat)
and prints a concise status report: ticks run, trades placed, clean TP vs
Gridient, cycle outcomes, PnL, and uptime.

Usage:
    python3 scripts/summary.py
    python3 scripts/summary.py --today      (filter to today only)
    python3 scripts/summary.py --today --detail  (include per-cycle breakdown)
"""

import csv
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "logs")

TICK_LOG    = os.path.join(LOGS, "tick_log.csv")
CYCLE_LOG   = os.path.join(LOGS, "cycle_log.csv")
PM_HISTORY  = os.path.join(LOGS, "pm_history.csv")
HEARTBEAT   = os.path.join(LOGS, "heartbeat")


def _read_csv(path):
    rows = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                rows.append(row)
    except Exception:
        pass
    return rows


def _today_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _date_range(days_back=1, hours_back=24):
    """Return (start_iso_str, end_iso_str) for filtering."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=days_back, hours=hours_back % 24)
    return start.isoformat(), now.isoformat()


def _check_heartbeat():
    if not os.path.exists(HEARTBEAT):
        return "No heartbeat file — bot may not have run yet."
    try:
        mtime = os.path.getmtime(HEARTBEAT)
        age_s = time.time() - mtime
        with open(HEARTBEAT) as f:
            ts = f.read().strip()
        if age_s < 360:  # 6 minutes — one full tick interval + grace
            return f"OK ({int(age_s)}s ago, last tick {ts})"
        elif age_s < 1800:
            return f"⚠️  STALE ({int(age_s/60)}m ago) — bot may be frozen or killed"
        else:
            return f"⛔  DEAD ({int(age_s/60)}m ago) — bot has not ticked in {int(age_s/3600)}h+"
    except Exception as e:
        return f"Error reading heartbeat: {e}"


def _strip_prefix(ts):
    """Strip timezone suffix from timestamp for comparison."""
    return ts.split("+")[0].split("Z")[0].replace("T", " ")[:19]


def _is_today(iso_ts):
    if not iso_ts:
        return False
    return iso_ts[:10] == _today_iso()


def run(today_only=False, detail=False):
    ticks       = _read_csv(TICK_LOG)
    cycles      = _read_csv(CYCLE_LOG)
    pm_actions  = _read_csv(PM_HISTORY)

    filter_date = _today_iso() if today_only else None

    # ── Filters ──────────────────────────────────────────────────────────
    def _in_range(row):
        if not filter_date:
            return True
        ts = row.get("timestamp", "")
        return ts[:10] == filter_date

    ticks  = [t for t in ticks if _in_range(t)]
    cycles = [c for c in cycles if _in_range(c)]
    pm_actions = [p for p in pm_actions if _in_range(p)]

    # ── Tick counts ──────────────────────────────────────────────────────
    tick_actions = defaultdict(int)
    entry_count = 0
    pm_count = 0
    for t in ticks:
        action = t.get("action", "UNKNOWN")
        tick_actions[action] += 1
        hp = t.get("has_position", "False")
        if hp in ("True", "true"):
            pm_count += 1
        else:
            entry_count += 1

    total_ticks = len(ticks)

    # ── Cycle outcomes ───────────────────────────────────────────────────
    cycle_outcomes = defaultdict(int)
    total_pnl_usd = 0.0
    cycle_symbols = defaultdict(lambda: {"outcome": "?", "pnl": 0.0, "gridient": False})

    for c in cycles:
        outcome = c.get("outcome", "?")
        cycle_outcomes[outcome] += 1
        try:
            pnl = float(c.get("pnl_usd", 0))
        except (ValueError, TypeError):
            pnl = 0.0
        total_pnl_usd += pnl
        symbol = c.get("symbol", "?")
        cycle_symbols[symbol]["outcome"] = outcome
        cycle_symbols[symbol]["pnl"] = pnl

    total_cycles = len(cycles)

    # ── Gridient activations ─────────────────────────────────────────────
    # A cycle had Gridient if pm_history has DCA_TIER_* rows between the
    # cycle start and cycle end (approximated as: any DCA_TIER in pm_history)
    gridient_cycles = set()
    for p in pm_actions:
        action = p.get("action", "")
        if action.startswith("DCA_TIER_"):
            # Try to match to a cycle by timestamp proximity
            pm_ts = _strip_prefix(p.get("timestamp", ""))
            for c in cycles:
                c_ts = _strip_prefix(c.get("timestamp", ""))
                if pm_ts[:16] == c_ts[:16]:  # same minute = same cycle
                    gridient_cycles.add(c.get("symbol", "") + c_ts)
                    break

    # ── Gridient PM runs ─────────────────────────────────────────────────
    pm_runs   = tick_actions.get("PM_RAN", 0) + tick_actions.get("PM_EARLY", 0)
    pm_skipped = tick_actions.get("PM_SKIPPED", 0)

    # ── Print ────────────────────────────────────────────────────────────
    label = f" ({filter_date})" if filter_date else " (all time)"
    print(f"\n{'═'*48}")
    print(f"  🤖  BTB-G Monitoring Summary{label}")
    print(f"{'═'*48}")

    if total_ticks == 0:
        print("  No tick data yet. Run the looper to populate logs.\n")
        return

    # Tick activity
    print(f"\n  📊  Tick Activity")
    print(f"  {'─'*42}")
    print(f"  Total ticks logged   : {total_ticks:>5}")
    print(f"    Entry pipeline     : {entry_count:>5}")
    print(f"    Position open (PM) : {pm_count:>5}")

    # Entry pipeline breakdown
    print(f"\n  🎯  Entry Pipeline")
    print(f"  {'─'*42}")
    for act in ["TRADE_PLACED", "SCREENER_EMPTY", "SELECTOR_SKIP",
                 "ORDER_FAILED", "SCREENER_ERROR", "SELECTOR_ERROR",
                 "ORDER_ERROR", "COOLDOWN"]:
        cnt = tick_actions.get(act, 0)
        if cnt:
            print(f"  {act:<22} : {cnt:>5}")

    # PM breakdown
    print(f"\n  🔄  Position Management")
    print(f"  {'─'*42}")
    print(f"  PM runs (normal)     : {tick_actions.get('PM_RAN', 0):>5}")
    print(f"  PM runs (risk jump)  : {tick_actions.get('PM_EARLY', 0):>5}")
    print(f"  PM skipped           : {tick_actions.get('PM_SKIPPED', 0):>5}")

    # Errors
    errors = tick_actions.get("ERROR", 0)
    if errors:
        print(f"\n  ⚠️   Errors")
        print(f"  {'─'*42}")
        print(f"  Unhandled errors     : {errors:>5}")

    # Cycle outcomes
    print(f"\n  💰  Cycle Outcomes")
    print(f"  {'─'*42}")
    print(f"  Total cycles         : {total_cycles:>5}")
    tp_hits = cycle_outcomes.get("TP_HIT", 0)
    stops   = cycle_outcomes.get("CYCLE_STOP", 0)
    losses  = cycle_outcomes.get("CLOSED_LOSS", 0)
    clean_rate = f"{(tp_hits / total_cycles * 100):.0f}%" if total_cycles > 0 else "N/A"
    print(f"  TP_HIT               : {tp_hits:>5}  ({clean_rate})")
    if losses:
        print(f"  CLOSED_LOSS          : {losses:>5}")
    if stops:
        print(f"  CYCLE_STOP           : {stops:>5}")
    if gridient_cycles:
        print(f"  Gridient involved    : {len(gridient_cycles):>5}")
    print(f"  Total PnL            : ${total_pnl_usd:>+.4f}")

    # Per-cycle detail
    if detail and cycles:
        print(f"\n  📋  Per-Cycle Detail")
        print(f"  {'─'*42}")
        print(f"  {'Time':<20} {'Symbol':<12} {'Outcome':<14} {'PnL':>8}")
        print(f"  {'─'*42}")
        for c in cycles:
            ts = _strip_prefix(c.get("timestamp", "?"))[:16]
            sym = c.get("symbol", "?")
            out = c.get("outcome", "?")
            try:
                pnl = float(c.get("pnl_usd", 0))
            except (ValueError, TypeError):
                pnl = 0.0
            print(f"  {ts:<20} {sym:<12} {out:<14} ${pnl:>+7.4f}")

    # Heartbeat
    print(f"\n  💓  Heartbeat")
    print(f"  {'─'*42}")
    print(f"  {_check_heartbeat()}")

    print()


if __name__ == "__main__":
    today_only = "--today" in sys.argv
    detail    = "--detail" in sys.argv
    run(today_only=today_only, detail=detail)
