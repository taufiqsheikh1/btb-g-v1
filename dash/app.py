"""
app.py — Flask dashboard server for BTB-G trading bot.

Run from the project root:
    python3 dash/app.py

Serves the dashboard at http://localhost:5000
"""

import os as _os
import sys as _sys

_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import logging as _logging
_logging.getLogger("werkzeug").setLevel(_logging.ERROR)

import sqlite3
import config
import threading
import json
import time
import csv
from datetime import datetime, timezone, timedelta
from pathlib import Path
from flask import Flask, jsonify, send_from_directory, request
from core.exchange import get_wallet_balance_usdt, get_positions, _session as _bybit_session
from paths import PNL_DB, TICK_LOG, HEARTBEAT, LAST_ORDER, DECISION, COOLDOWN, CYCLE_LOG, SCREENER_OUTPUT, PM_STATE
from dash.db import get_conn, latest_stored_ms, fetch_range, insert_records

_here   = _os.path.dirname(_os.path.abspath(__file__))
app     = Flask(__name__, static_folder=_os.path.join(_here, "static"), static_url_path="")
DB_PATH = Path(PNL_DB)


# ── DB helpers ────────────────────────────────────────────────────────────────

def query(sql, params=()):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Live wallet balance ───────────────────────────────────────────────────────

def fetch_wallet_balance():
    try:
        result = get_wallet_balance_usdt()
        bal = result.get("total_wallet_balance", 0.0)
        return bal if bal > 0 else None
    except Exception as e:
        print(f"[balance] Error: {e}")
    return None


# ── Looper control ────────────────────────────────────────────────────────────

_looper_thread     = None
_looper_stop_event = None
_looper_lock       = threading.Lock()


def looper_is_running():
    global _looper_thread
    return _looper_thread is not None and _looper_thread.is_alive()


def start_looper():
    global _looper_thread, _looper_stop_event
    with _looper_lock:
        if looper_is_running():
            return False, "looper is already running"
        _looper_stop_event = threading.Event()
        import looper as _looper_mod
        _looper_thread = threading.Thread(
            target=_looper_mod.run,
            kwargs={"force_now": True, "stop_event": _looper_stop_event},
            daemon=True,
        )
        _looper_thread.start()
        return True, "started"


def stop_looper():
    global _looper_thread, _looper_stop_event
    with _looper_lock:
        if not looper_is_running():
            return False, "looper is not running"
        _looper_stop_event.set()
        _looper_thread.join(timeout=10)
        _looper_thread = None
        _looper_stop_event = None
        return True, "stopped"


def run_pipeline_once():
    if looper_is_running():
        return _err("looper is running — stop it first before running once")
    try:
        import looper as _looper_mod
        status, pipeline_details = _looper_mod.run_pipeline()
        decision = {}
        try:
            with open(DECISION) as f:
                decision = json.load(f)
        except Exception:
            pass
        return {
            "ok": status in ("TRADE_PLACED", "SCREENER_EMPTY", "SELECTOR_SKIP",
                             "ORDER_FAILED"),
            "status": status,
            "details": pipeline_details,
            "verdict": decision.get("verdict"),
            "symbol": decision.get("symbol"),
            "direction": decision.get("direction"),
            "entry": decision.get("entry"),
            "rom_pct": decision.get("rom_pct"),
            "confidence": decision.get("confidence"),
            "entry_mode": decision.get("entry_mode"),
            "candidate_rank": decision.get("candidate_rank"),
            "reason": decision.get("reason"),
        }
    except Exception as e:
        return _err(str(e))


# ── Bot status (reads from file logs) ─────────────────────────────────────────

def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def _read_csv_last(path, n=10):
    rows = []
    try:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append(row)
    except Exception:
        pass
    return rows[-n:]


def _today_key():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_bot_status():
    now = time.time()
    hb_age = None
    hb_ok  = False
    try:
        hb_age = now - _os.path.getmtime(HEARTBEAT)
        hb_ok  = hb_age < 600
    except Exception:
        pass

    regime = None
    try:
        with open(SCREENER_OUTPUT) as f:
            so = json.load(f)
            regime = so.get("btc", {}).get("regime")
    except Exception:
        pass

    cooling = _os.path.exists(COOLDOWN)

    # Wallet balance
    wallet_balance = None
    try:
        wb = fetch_wallet_balance()
        if wb:
            wallet_balance = wb.get("total_wallet_balance") or wb.get("available_balance")
    except Exception:
        pass

    # Live position from Bybit (unrealized PnL, mark price, liq price, etc.)
    position_details = None
    try:
        positions = get_positions()
        if positions:
            p = positions[0]
            position_details = {
                "symbol":       p.get("symbol"),
                "side":         p.get("side"),
                "size":         float(p.get("size", 0)),
                "entry_price":  float(p.get("avgPrice", 0)),
                "mark_price":   float(p.get("markPrice", 0)),
                "unrealized_pnl": round(float(p.get("unrealisedPnl", 0)), 4),
                "liq_price":    float(p.get("liqPrice", 0)) if p.get("liqPrice") else None,
                "leverage":     float(p.get("leverage", "1")),
            }
    except Exception:
        pass

    # PM state — grid tiers
    pm_state = _read_json(PM_STATE)

    # Load ticks once for position detection + today stats + last-tick display
    ticks      = _read_csv_last(TICK_LOG, n=500)
    has_pos    = False
    pos        = None
    for t in reversed(ticks):
        hp = t.get("has_position", "")
        if hp and hp != "":
            has_pos = (hp.lower() == "true")
            break

    if has_pos:
        last_order = _read_json(LAST_ORDER)
        if last_order and last_order.get("order_id"):
            pos = {
                "symbol": last_order.get("symbol"),
                "direction": last_order.get("side"),
                "entry": last_order.get("price"),
            }

    # Today stats from tick_log
    today_stats = {"tick_count": 0, "trades": 0, "tp_hit": 0, "cycle_stops": 0, "pnl": 0.0}
    today = _today_key()
    for t in ticks:
        ts = t.get("timestamp", "")
        if ts.startswith(today):
            today_stats["tick_count"] += 1
            action = t.get("action", "")
            if action == "TRADE_PLACED":
                today_stats["trades"] += 1

    try:
        cycles = _read_csv_last(CYCLE_LOG, n=200)
        for c in cycles:
            ts = c.get("timestamp", "") or c.get("closed_at", "") or c.get("closed_time", "")
            if ts.startswith(today):
                outcome = c.get("outcome", "")
                if outcome == "TP_HIT":
                    today_stats["tp_hit"] += 1
                elif outcome == "CYCLE_STOP":
                    today_stats["cycle_stops"] += 1
                try:
                    today_stats["pnl"] += float(c.get("pnl_usd", 0) or 0)
                except Exception:
                    pass
    except Exception:
        pass

    today_stats["pnl"] = round(today_stats["pnl"], 4)

    # Tick rate — ticks in last hour
    tick_rate = 0
    one_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    one_hour_key = one_hour_ago.strftime("%Y-%m-%dT%H")
    for t in ticks:
        ts = t.get("timestamp", "")
        if ts >= one_hour_key:
            tick_rate += 1

    last_ticks = []
    for t in ticks[-20:]:
        ts = t.get("timestamp", "")
        time_str = ts[11:16] if len(ts) >= 16 else ts
        last_ticks.append({
            "time": time_str,
            "action": t.get("action", ""),
            "details": t.get("details", ""),
        })

    return {
        "looper_running":    looper_is_running(),
        "heartbeat_ok":      hb_ok,
        "heartbeat_age_seconds": round(hb_age, 1) if hb_age else None,
        "heartbeat_age_minutes": round(hb_age / 60, 1) if hb_age else None,
        "btc_regime":        regime,
        "cooldown_active":   cooling,
        "wallet_balance":    wallet_balance,
        "has_position":      pos is not None,
        "position":          pos,
        "position_details":  position_details,
        "pm_state":          pm_state if pm_state else None,
        "tick_rate":         tick_rate,
        "today":             today_stats,
        "last_ticks":        last_ticks,
    }


def _err(msg):
    return {"ok": False, "error": msg}


# ── Incremental DB update ─────────────────────────────────────────────────────

def run_incremental_fetch():
    conn      = get_conn()
    latest_ms = latest_stored_ms(conn)
    if not latest_ms:
        conn.close()
        return 0
    from_ms   = latest_ms + 1
    now_ms    = int(datetime.now(timezone.utc).timestamp() * 1000)
    total_new = 0
    for records, _ in fetch_range(_bybit_session, from_ms, now_ms):
        total_new += insert_records(conn, records)
    conn.close()
    return total_new


# ── Stats computation ─────────────────────────────────────────────────────────

def compute_stats(wallet_balance=None, from_ms=None):
    """
    Compute all dashboard stats.
    from_ms: optional unix-ms timestamp — ignore trades before this time.
             If None, uses the oldest trade in the DB.
    """

    # Always load all trades for the equity curve baseline,
    # but filter for stats if from_ms is set.
    all_trades = query("SELECT * FROM trades ORDER BY updated_ms ASC")

    # Determine starting timestamp for the "active" period
    db_start_ms = all_trades[0]["updated_ms"] if all_trades else None

    # Filtered trades for stats
    if db_start_ms is not None and from_ms and from_ms > db_start_ms:
        trades = [t for t in all_trades if t["updated_ms"] >= from_ms]
        filter_start_ms = from_ms
    else:
        trades = all_trades
        filter_start_ms = db_start_ms or 0

    # Empty states: never return {"error"} — always render the page with zeros
    empty_range = len(trades) == 0

    total  = len(trades)
    wins   = [t for t in trades if t["closed_pnl"] > 0]
    losses = [t for t in trades if t["closed_pnl"] < 0]

    win_rate      = len(wins) / total * 100 if total else 0
    avg_win       = sum(t["closed_pnl"] for t in wins)   / len(wins)   if wins   else 0
    avg_loss      = sum(t["closed_pnl"] for t in losses) / len(losses) if losses else 0
    gross_win     = sum(t["closed_pnl"] for t in wins)
    gross_loss    = abs(sum(t["closed_pnl"] for t in losses))
    profit_factor = round(gross_win / gross_loss, 3) if gross_loss else None
    total_pnl     = sum(t["closed_pnl"] for t in trades)

    # Equity curve — filtered trades, cumulative from 0
    equity  = []
    running = 0.0
    for t in trades:
        running += t["closed_pnl"]
        equity.append({"ts": t["updated_ms"], "pnl": round(running, 4)})

    # Long vs short
    longs  = [t for t in trades if t["side"] == "Buy"]
    shorts = [t for t in trades if t["side"] == "Sell"]

    # Streak
    streak, streak_type = 0, None
    for t in reversed(trades):
        outcome = "win" if t["closed_pnl"] > 0 else "loss"
        if streak_type is None:
            streak_type = outcome
            streak = 1
        elif outcome == streak_type:
            streak += 1
        else:
            break

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    ms_24h = now_ms - int(timedelta(hours=24).total_seconds() * 1000)
    start_ms = filter_start_ms

    def pnl_since(since_ms):
        return sum(t["closed_pnl"] for t in trades if t["updated_ms"] >= since_ms)

    def growth_pct(gained, base):
        if not base or base == 0:
            return None
        return round((gained / abs(base)) * 100, 2)

    if wallet_balance is not None:
        starting_balance = wallet_balance - total_pnl
        balance_24h_ago  = wallet_balance - pnl_since(ms_24h)
        g_start = growth_pct(total_pnl,         starting_balance)
        g_24h   = growth_pct(pnl_since(ms_24h), balance_24h_ago)
    else:
        starting_balance = None
        g_start = g_24h = None

    # Avg daily gain
    try:
        days_active = max((now_ms - start_ms) / (1000 * 86400), 1)
        if wallet_balance is not None and starting_balance and starting_balance != 0:
            avg_daily_gain = round(
                (total_pnl / abs(starting_balance)) / days_active * 100, 2)
        else:
            avg_daily_gain = None
    except Exception:
        avg_daily_gain = None

    # Default 10x projection
    projection  = []
    days_to_10x = None
    target_date = None
    try:
        if (avg_daily_gain is not None and avg_daily_gain > 0
                and wallet_balance is not None
                and starting_balance and starting_balance > 0):
            target_balance = starting_balance * 10
            rate       = avg_daily_gain / 100
            bal        = wallet_balance
            ms_per_day = 86400 * 1000
            day        = 0
            max_days   = 3650
            while bal < target_balance and day <= max_days:
                projection.append({"ts": now_ms + day * ms_per_day,
                                   "balance": round(bal, 4)})
                bal = bal * (1 + rate)
                day += 1
            if bal >= target_balance:
                days_to_10x = day
                target_date = datetime.fromtimestamp(
                    (now_ms + day * ms_per_day) / 1000,
                    tz=timezone.utc).strftime("%b %d, %Y")
    except Exception:
        pass

    if filter_start_ms > 0:
        history_from_str = datetime.fromtimestamp(
            filter_start_ms / 1000, tz=timezone.utc).strftime("%b %d, %Y")
    else:
        history_from_str = "—"

    return {
        "total_trades":     total,
        "total_pnl":        round(total_pnl, 4),
        "wallet_balance":   wallet_balance,
        "win_rate":         round(win_rate, 2),
        "avg_win":          round(avg_win, 4),
        "avg_loss":         round(avg_loss, 4),
        "profit_factor":    profit_factor,
        "streak":           streak,
        "streak_type":      streak_type,
        "long_trades":      len(longs),
        "short_trades":     len(shorts),
        "long_pnl":         round(sum(t["closed_pnl"] for t in longs),  4),
        "short_pnl":        round(sum(t["closed_pnl"] for t in shorts), 4),
        "growth_24h":       g_24h,
        "growth_start":     g_start,
        "avg_daily_gain":   avg_daily_gain,
        "projection":       projection,
        "days_to_10x":      days_to_10x,
        "target_date":      target_date,
        "starting_balance": round(starting_balance, 4) if starting_balance else None,
        "history_from":     history_from_str,
        "history_from_ms":  filter_start_ms,
        "db_start_ms":      db_start_ms,
        "last_updated":     datetime.now(timezone.utc).strftime("%H:%M UTC"),
        "equity_curve":     equity,
        "empty_range":      empty_range,
    }


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(_os.path.join(_here, "static"), "index.html")


@app.route("/api/stats")
def stats():
    """
    Query params:
      from_ms (int, optional) — unix milliseconds; filter trades before this out
    """
    from_ms_param = request.args.get("from_ms", type=int)
    balance = fetch_wallet_balance()
    return jsonify(compute_stats(wallet_balance=balance, from_ms=from_ms_param))


@app.route("/api/refresh", methods=["POST"])
def refresh():
    from_ms_param = request.args.get("from_ms", type=int)
    new_trades = run_incremental_fetch()
    balance    = fetch_wallet_balance()
    data       = compute_stats(wallet_balance=balance, from_ms=from_ms_param)
    data["new_trades_fetched"] = new_trades
    return jsonify(data)


# ── Control API ────────────────────────────────────────────────────────────────

@app.route("/api/bot/status")
def bot_status():
    return jsonify(get_bot_status())


@app.route("/api/looper/start", methods=["POST"])
def looper_start():
    ok, msg = start_looper()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/looper/stop", methods=["POST"])
def looper_stop():
    ok, msg = stop_looper()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/pipeline/once", methods=["POST"])
def pipeline_once():
    return jsonify(run_pipeline_once())


@app.route("/live")
def live():
    return send_from_directory(_os.path.join(_here, "static"), "live.html")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
