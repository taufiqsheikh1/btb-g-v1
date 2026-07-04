"""
ws_client.py — Background WebSocket listener for Bybit private streams.

Subscribes to wallet and position topics to maintain a shared,
thread-safe snapshot of the account state in real time.

Usage:
    from dash.ws_client import start, stop, get_state

    start()   # launches background daemon thread, auto-reconnects
    state = get_state()  # dict with latest wallet + position data

No REST API calls for balance/position — the dashboard reads this state.
"""

import json
import time
import threading
from pybit.unified_trading import WebSocket
import config

# ── Shared state ────────────────────────────────────────────────────────────────

_state_lock = threading.Lock()
_state = {
    "connected": False,
    "total_wallet_balance": None,
    "total_equity": None,
    "total_perp_upl": None,
    "total_margin_balance": None,
    "total_available_balance": None,
    "cum_realised_pnl": None,
    # position data
    "position": None,
    "last_update": 0.0,
}

TESTNET = getattr(config, "TESTNET", False)


def get_state():
    with _state_lock:
        return dict(_state)


# ── Callbacks ───────────────────────────────────────────────────────────────────

def _on_wallet(message):
    data_list = message.get("data", [])
    if not data_list:
        return
    d = data_list[0]
    with _state_lock:
        _state["total_wallet_balance"]   = _safe_float(d.get("totalWalletBalance"))
        _state["total_equity"]           = _safe_float(d.get("totalEquity"))
        _state["total_perp_upl"]         = _safe_float(d.get("totalPerpUPL"))
        _state["total_margin_balance"]   = _safe_float(d.get("totalMarginBalance"))
        _state["total_available_balance"] = _safe_float(d.get("totalAvailableBalance"))
        coin_list = d.get("coin", [])
        if coin_list:
            _state["cum_realised_pnl"] = _safe_float(coin_list[0].get("cumRealisedPnl", 0))
        _state["connected"]     = True
        _state["last_update"]   = time.time()


def _on_position(message):
    data_list = message.get("data", [])
    if not data_list:
        return
    with _state_lock:
        active = [p for p in data_list if float(p.get("size", "0")) > 0]
        if active:
            p = active[0]
            _state["position"] = {
                "symbol":         p.get("symbol"),
                "side":           p.get("side"),
                "size":           float(p.get("size", 0)),
                "entry_price":    float(p.get("entryPrice", 0)),
                "mark_price":     float(p.get("markPrice", 0)),
                "unrealised_pnl": float(p.get("unrealisedPnl", 0)),
                "leverage":       float(p.get("leverage", 1)),
                "liq_price":      _safe_float(p.get("liqPrice")),
            }
            _state["total_perp_upl"] = _safe_float(
                sum(float(x.get("unrealisedPnl", 0)) for x in active)
            )
        else:
            _state["position"]       = None
            _state["total_perp_upl"] = 0.0
        _state["connected"]   = True
        _state["last_update"] = time.time()


def _safe_float(val):
    if val is None or val == "":
        return 0.0
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


# ── Background runner ───────────────────────────────────────────────────────────

_ws_thread = None
_stop_event = threading.Event()


def _run():
    while not _stop_event.is_set():
        try:
            ws = WebSocket(
                testnet=TESTNET,
                channel_type="private",
                api_key=getattr(config, "BYBIT_API_KEY", ""),
                api_secret=getattr(config, "BYBIT_API_SECRET", ""),
            )
            print("[ws] Connected to Bybit private stream")

            ws.wallet_stream(callback=_on_wallet)
            ws.position_stream(callback=_on_position)
            # Position stream must be first to receive the initial state
            # but wallet_stream attaches the callback — order in pybit doesn't
            # matter since they share the same connection.

            while not _stop_event.is_set():
                time.sleep(1)
                if not ws.is_connected:
                    break

        except Exception as e:
            print(f"[ws] Disconnected: {e}")

        with _state_lock:
            _state["connected"] = False

        if not _stop_event.is_set():
            wait = 5
            print(f"[ws] Reconnecting in {wait}s ...")
            for _ in range(wait):
                if _stop_event.is_set():
                    return
                time.sleep(1)


def start():
    global _ws_thread
    api_key = getattr(config, "BYBIT_API_KEY", "")
    if not api_key:
        print("[ws] No API credentials — skipping WebSocket")
        return
    if _ws_thread and _ws_thread.is_alive():
        return
    _stop_event.clear()
    _ws_thread = threading.Thread(target=_run, daemon=True, name="bybit-ws")
    _ws_thread.start()
    print("[ws] WebSocket thread started")


def stop():
    _stop_event.set()
    global _ws_thread
    if _ws_thread and _ws_thread.is_alive():
        _ws_thread.join(timeout=5)
        _ws_thread = None
    print("[ws] WebSocket stopped")
