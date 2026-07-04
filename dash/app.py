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
from dash.db import get_conn, latest_stored_ms, fetch_range, insert_records, insert_snapshot, fetch_snapshots
from dash import ws_client as _ws

_here   = _os.path.dirname(_os.path.abspath(__file__))
app     = Flask(__name__, static_folder=_os.path.join(_here, "static"), static_url_path="")
DB_PATH = Path(PNL_DB)

# ── Watch state tracking ───────────────────────────────────────────────────────

_last_ping      = 0.0         # unix timestamp of last frontend /api/watch/ping
_last_fetch_ts  = 0.0         # unix timestamp of last incremental Bybit trade fetch
WATCH_TIMEOUT_S = 120         # stop WS if no ping for this many seconds
FETCH_COOLDOWN_S = 3600       # skip trade fetch if done within this many seconds


def _watchdog():
    """Background thread: stop WS if frontend hasn't pinged in WATCH_TIMEOUT_S."""
    while True:
        time.sleep(30)
        if time.time() - _last_ping > WATCH_TIMEOUT_S:
            _ws.stop()


_watchdog_thread = None


def _start_watchdog():
    global _watchdog_thread
    if _watchdog_thread and _watchdog_thread.is_alive():
        return
    _watchdog_thread = threading.Thread(target=_watchdog, daemon=True, name="watchdog")
    _watchdog_thread.start()


# ── Live wallet balance (WS first, REST fallback) ──────────────────────────────

def fetch_wallet_balance():
    ws_state = _ws.get_state()
    if ws_state.get("connected") and ws_state.get("total_wallet_balance") is not None:
        return {
            "total_wallet_balance": ws_state["total_wallet_balance"],
            "available_balance":    ws_state.get("total_available_balance", ws_state["total_wallet_balance"]),
            "total_equity":         ws_state.get("total_equity"),
            "total_perp_upl":       ws_state.get("total_perp_upl", 0.0),
            "cum_realised_pnl":     ws_state.get("cum_realised_pnl", 0.0),
        }
    try:
        result = get_wallet_balance_usdt()
        bal = result.get("total_wallet_balance", 0.0)
        if bal > 0:
            return result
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


def _read_csv(path):
    rows = []
    try:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append(row)
    except Exception:
        pass
    return rows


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

    # Live position from WS (real-time) or REST (fallback)
    position_details = None
    ws_state = _ws.get_state()
    if ws_state.get("connected") and ws_state.get("position"):
        p = ws_state["position"]
        position_details = {
            "symbol":       p.get("symbol"),
            "side":         p.get("side"),
            "size":         p.get("size", 0),
            "entry_price":  p.get("entry_price", 0),
            "mark_price":   p.get("mark_price", 0),
            "unrealized_pnl": round(p.get("unrealised_pnl", 0), 4),
            "liq_price":    p.get("liq_price"),
            "leverage":     p.get("leverage", 1),
        }
    else:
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

def run_incremental_fetch(force=False):
    global _last_fetch_ts
    now_ms    = int(datetime.now(timezone.utc).timestamp() * 1000)
    if not force and (time.time() - _last_fetch_ts) < FETCH_COOLDOWN_S:
        return 0
    conn      = get_conn()
    latest_ms = latest_stored_ms(conn)
    seven_days_ms = 7 * 86400 * 1000
    if latest_ms:
        from_ms = max(latest_ms + 1, now_ms - seven_days_ms)
    else:
        from_ms = now_ms - seven_days_ms
    total_new = 0
    for records, _ in fetch_range(_bybit_session, from_ms, now_ms):
        total_new += insert_records(conn, records)
    if total_new > 0:
        _last_fetch_ts = time.time()
    conn.close()
    return total_new


# ── Stats computation ─────────────────────────────────────────────────────────

def compute_stats(wallet_balance=None, from_ms=None):
    """
    Compute all dashboard stats.
    from_ms: optional unix-ms timestamp — ignore trades before this time.
              If None, uses the oldest trade in the DB.

    wallet_balance: dict from fetch_wallet_balance() or None.
    Returns a complete stats dict for the frontend.
    """

    conn = get_conn()

    # ── Trade data from pnl.db (for reference, not for chart) ──────────────────
    all_trades = []
    try:
        rows = conn.execute("SELECT * FROM trades ORDER BY updated_ms ASC").fetchall()
        cols = [desc[0] for desc in conn.execute("SELECT * FROM trades LIMIT 0").description]
        all_trades = [dict(zip(cols, r)) for r in rows]
    except Exception:
        pass

    db_start_ms = all_trades[0]["updated_ms"] if all_trades else None

    if db_start_ms is not None and from_ms and from_ms > db_start_ms:
        trades = [t for t in all_trades if t["updated_ms"] >= from_ms]
        filter_start_ms = from_ms
    else:
        trades = all_trades
        filter_start_ms = db_start_ms or 0

    trades_total  = len(trades)
    trades_pnl    = round(sum(t["closed_pnl"] for t in trades), 4)
    trades_fees   = round(sum((t.get("open_fee", 0) or 0) + (t.get("close_fee", 0) or 0) for t in trades), 4)

    wb_data = wallet_balance or {}
    live_balance      = wb_data.get("total_wallet_balance")
    live_equity       = wb_data.get("total_equity")
    live_perp_upl     = wb_data.get("total_perp_upl", 0.0)
    cum_realised_pnl  = wb_data.get("cum_realised_pnl", 0.0)

    all_trades_pnl = sum(t.get("closed_pnl", 0) for t in all_trades)

    # ── Wallet curve: back-calculate balances from live wallet ──────────────
    # The DB has the bot's full trade history.  The live wallet balance (from
    # the WS stream) is the anchor.  Each point = starting_balance + cumulative
    # trade PnL, where starting_balance = live_balance - total_trade_pnl.
    snapshots = fetch_snapshots(conn)
    wallet_curve = []
    if live_balance is not None and all_trades:
        start_bal = round(live_balance - all_trades_pnl, 4)
        running = start_bal
        for t in all_trades:
            running = round(running + t.get("closed_pnl", 0), 4)
            wallet_curve.append({"ts": t["updated_ms"], "balance": running})
        # Append live wallet as final anchor (for reaching today)
        wallet_curve.append({"ts": int(time.time() * 1000), "balance": live_balance})
    else:
        running = 0.0
        for t in all_trades:
            running = round(running + t.get("closed_pnl", 0), 4)
            wallet_curve.append({"ts": t["updated_ms"], "balance": running})

    # Starting balance: from curve, or first snapshot, or fallback
    starting_balance = None
    if wallet_curve:
        starting_balance = wallet_curve[0]["balance"]
    elif snapshots:
        starting_balance = snapshots[0]["wallet_balance"]

    # Drift: gap between canonical cumRealisedPnl and trade-only pnl
    drift = round(cum_realised_pnl - all_trades_pnl, 4) if cum_realised_pnl else None

    # ── Cycle stats (from cycle_log.csv) ───────────────────────────────────────
    cycles_raw = _read_csv(CYCLE_LOG)
    today_key  = _today_key()
    cycle_stats = {
        "total_cycles": 0, "today_cycles": 0,
        "total_yield": 0.0, "avg_yield_per_cycle": 0.0,
        "gridient_cycles": 0, "gridient_pct": 0.0,
        "cycle_stops": 0, "last_stop_date": None,
        "tp_hit": 0, "avg_reversal_risk": 0.0,
    }
    if cycles_raw:
        cycles_today = [c for c in cycles_raw if (c.get("timestamp", "") or "").startswith(today_key)]
        all_cycles   = cycles_raw
        stops        = [c for c in all_cycles if c.get("outcome") == "CYCLE_STOP"]
        tp_hits      = [c for c in all_cycles if c.get("outcome") == "TP_HIT"]
        gridient     = [c for c in all_cycles if str(c.get("risk_adjusted", "")).lower() == "true"]
        pnls         = [float(c.get("pnl_usd", 0) or 0) for c in all_cycles]
        risks        = [float(c.get("reversal_risk", 0) or 0) for c in all_cycles if c.get("reversal_risk")]

        cycle_stats["total_cycles"]      = len(all_cycles)
        cycle_stats["today_cycles"]      = len(cycles_today)
        cycle_stats["total_yield"]       = round(sum(pnls), 4)
        cycle_stats["avg_yield_per_cycle"] = round(sum(pnls) / len(all_cycles), 4) if all_cycles else 0.0
        cycle_stats["gridient_cycles"]   = len(gridient)
        cycle_stats["gridient_pct"]      = round(len(gridient) / len(all_cycles) * 100, 1) if all_cycles else 0.0
        cycle_stats["cycle_stops"]       = len(stops)
        cycle_stats["tp_hit"]            = len(tp_hits)
        cycle_stats["avg_reversal_risk"] = round(sum(risks) / len(risks), 2) if risks else 0.0

        if stops:
            last_stop_ts = stops[-1].get("timestamp", "")
            try:
                dt = datetime.fromisoformat(last_stop_ts.replace("Z", "+00:00"))
                cycle_stats["last_stop_date"] = dt.strftime("%b %d")
            except Exception:
                cycle_stats["last_stop_date"] = last_stop_ts[:10] if len(last_stop_ts) >= 10 else "?"

    conn.close()

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    ms_24h = now_ms - int(timedelta(hours=24).total_seconds() * 1000)

    # ── Growth rates from wallet snapshots (or fallback) ────────────────────────
    growth_24h_pct = None
    growth_start_pct = None
    avg_daily_gain = None

    if snapshots and len(snapshots) >= 2:
        first = snapshots[0]
        snaps_24h = [s for s in snapshots if s["timestamp_ms"] >= ms_24h]
        if snaps_24h and first["wallet_balance"] > 0:
            bal_24h_ago = snaps_24h[0]["wallet_balance"]
            growth_24h_pct = round((live_balance - bal_24h_ago) / bal_24h_ago * 100, 2) if live_balance and bal_24h_ago > 0 else None
            growth_start_pct = round((live_balance - first["wallet_balance"]) / first["wallet_balance"] * 100, 2) if live_balance and first["wallet_balance"] > 0 else None
            days_active = max((now_ms - first["timestamp_ms"]) / (1000 * 86400), 1)
            avg_daily_gain = round(((live_balance / first["wallet_balance"]) ** (1 / days_active) - 1) * 100, 2) if live_balance and first["wallet_balance"] > 0 else None
    elif starting_balance and live_balance and starting_balance > 0:
        total_gain_pct = (live_balance - starting_balance) / starting_balance * 100
        growth_start_pct = round(total_gain_pct, 2)
        if filter_start_ms > 0:
            days_active = max((now_ms - filter_start_ms) / (1000 * 86400), 1)
            avg_daily_gain = round(((live_balance / starting_balance) ** (1 / days_active) - 1) * 100, 2)

    # ── Projection (anchored to live wallet balance) ────────────────────────────
    projection  = []
    days_to_10x = None
    target_date = None
    target_balance = (starting_balance * 10) if starting_balance else (live_balance * 10 if live_balance else None)
    try:
        if (avg_daily_gain is not None and avg_daily_gain > 0
                and live_balance and live_balance > 0
                and target_balance and target_balance > live_balance):
            rate       = avg_daily_gain / 100
            bal        = live_balance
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
        # ── Wallet / equity (live) ──────────────────────────────────────────
        "wallet_balance":   live_balance,
        "total_equity":     live_equity,
        "perp_upl":         live_perp_upl,
        "cum_realised_pnl": cum_realised_pnl,
        # hero_pnl: filter-aware — shows filtered PnL when date set, lifetime otherwise
        "hero_pnl":         trades_pnl if filter_start_ms > 0 else cum_realised_pnl,

        # ── Wallet curve (chart) ────────────────────────────────────────────
        "wallet_curve":     wallet_curve,

        # ── Trade-level reference ───────────────────────────────────────────
        "trades_total":     trades_total,
        "trades_pnl":       trades_pnl,
        "trades_fees":      trades_fees,
        "drift":            drift,

        # ── Cycle yield (from cycle_log.csv) ────────────────────────────────
        "cycle_stats":      cycle_stats,

        # ── Growth & projection ─────────────────────────────────────────────
        "starting_balance":  round(starting_balance, 4) if starting_balance else None,
        "growth_24h":        growth_24h_pct,
        "growth_start":      growth_start_pct,
        "avg_daily_gain":    avg_daily_gain,
        "projection":        projection,
        "days_to_10x":       days_to_10x,
        "target_date":       target_date,
        "target_balance":    round(target_balance, 4) if target_balance else None,

        # ── Meta ─────────────────────────────────────────────────────────────
        "history_from":      history_from_str,
        "history_from_ms":   filter_start_ms,
        "db_start_ms":       db_start_ms,
        "last_updated":      datetime.now(timezone.utc).strftime("%H:%M UTC"),
        "empty_range":       trades_total == 0,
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
    if balance and balance.get("total_wallet_balance", 0) > 0:
        _snapshot_wallet(balance, cooldown_s=1800)
    return jsonify(compute_stats(wallet_balance=balance, from_ms=from_ms_param))


@app.route("/api/refresh", methods=["POST"])
def refresh():
    from_ms_param = request.args.get("from_ms", type=int)
    force = request.args.get("force", "0") == "1"
    new_trades = run_incremental_fetch(force=force)
    balance    = fetch_wallet_balance()
    if balance and balance.get("total_wallet_balance", 0) > 0:
        _snapshot_wallet(balance)
    data       = compute_stats(wallet_balance=balance, from_ms=from_ms_param)
    data["new_trades_fetched"] = new_trades
    return jsonify(data)


@app.route("/api/watch/ping", methods=["POST"])
def watch_ping():
    global _last_ping
    _last_ping = time.time()
    _ws.start()
    return jsonify({"ok": True})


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


def _snapshot_wallet(balance, cooldown_s=0):
    """Store a wallet balance snapshot. Skips if within cooldown_s seconds of last snap."""
    now_ms = int(time.time() * 1000)
    if cooldown_s > 0:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT MAX(timestamp_ms) FROM wallet_snapshots"
            ).fetchone()
            if row and row[0] and (now_ms - row[0]) < cooldown_s * 1000:
                conn.close()
                return
        except Exception:
            pass
        conn.close()
    conn = get_conn()
    insert_snapshot(conn, {
        "timestamp_ms":    now_ms,
        "wallet_balance":  balance.get("total_wallet_balance", 0),
        "total_equity":    balance.get("total_equity", 0),
        "unrealised_pnl":  balance.get("total_perp_upl", 0),
        "cum_realised_pnl": balance.get("cum_realised_pnl", 0),
    })
    conn.close()


if __name__ == "__main__":
    _start_watchdog()
    app.run(host="0.0.0.0", port=5000, debug=False)
