"""
exchange_sim.py — Drop-in replacement for core/exchange.py for backtesting.

Provides the SAME function signatures as core/exchange.py but reads from
a data Provider and a SimAccount instead of calling Bybit APIs.

The backtest engine sets the module-level _account and _provider globals
before the simulation starts.  Every call then operates on those.
"""

import math
from backtest import config as cfg

_account = None
_provider = None
_ticker_cache = {}
_kline_cache = {}  # (symbol, interval) → list of kline dicts sorted by time

TP_ORDER_TYPE = cfg.TP_ORDER_TYPE


def init(account, provider):
    global _account, _provider, _ticker_cache, _kline_cache
    _account = account
    _provider = provider
    _ticker_cache = {}
    _kline_cache = {}


def set_kline_cache(symbol, interval, candles):
    """Register preloaded candles in memory (faster than SQLite)."""
    _kline_cache[(symbol.upper(), interval)] = candles


def _acct():
    if _account is None:
        raise RuntimeError("exchange_sim not initialized. Call init(account, provider) first.")
    return _account


# ── public market data ────────────────────────────────────────────────────────

def get_klines(symbol, interval, limit=50, retries=None):
    cache_key = (symbol.upper(), interval)
    if cache_key in _kline_cache:
        candles = _kline_cache[cache_key]
        return candles[-limit:] if limit and len(candles) > limit else candles
    return _provider.get_klines(symbol, interval, limit=limit)


def get_ticker(symbol, retries=None):
    """Return dict like Bybit's get_ticker from the last known mark."""
    p = _acct().position
    if p and p.get("mark_price"):
        mark = p["mark_price"]
    else:
        candles = _provider.get_klines(symbol, "5", limit=1)
        mark = candles[-1]["close"] if candles else 0.0

    return {
        "symbol": symbol,
        "lastPrice": str(mark),
        "indexPrice": str(mark),
        "markPrice": str(mark),
        "bid1Price": str(mark),
        "ask1Price": str(mark),
        "highPrice24h": str(mark),
        "lowPrice24h": str(mark),
        "turnover24h": "0",
        "volume24h": "0",
        "openInterest": "0",
    }


def get_orderbook(symbol, limit=20, retries=None):
    raise NotImplementedError("Orderbook not available in backtest mode.")


def get_recent_trades(symbol, limit=30, retries=None):
    return []


def get_all_tickers(retries=None):
    return []


# ── authenticated reads ───────────────────────────────────────────────────────

def get_instrument_info(symbol):
    return _acct().get_instrument_info(symbol)


def get_wallet_balance_usdt():
    return _acct().get_wallet_balance_usdt()


def get_positions():
    return _acct().get_positions()


def has_active_position():
    return _acct().has_active_position()


def get_open_orders(symbol):
    return _acct().get_open_orders(symbol)


# ── raw write helpers ─────────────────────────────────────────────────────────

def set_leverage(symbol, leverage):
    _acct().set_leverage(symbol, leverage)


def cancel_order(symbol, order_id):
    _acct().cancel_order(symbol, order_id)


def cancel_all_orders(symbol):
    _acct().cancel_all_orders(symbol)


def cancel_other_coin_orders(symbol):
    _acct().cancel_other_coin_orders(symbol)


def detect_position_mode(symbol, direction):
    return _acct().detect_position_mode(symbol, direction)


# ── sizing helpers ────────────────────────────────────────────────────────────

def _round_step(value, step):
    factor = 1 / step
    return math.floor(value * factor) / factor


def _format_qty(qty, qty_step):
    if qty_step >= 1:
        return str(int(qty))
    decimals = len(str(qty_step).rstrip("0").split(".")[-1])
    return f"{qty:.{decimals}f}"


def _round_price(p, tick_size):
    return round(math.floor(p / tick_size) * tick_size, len(str(tick_size).split(".")[-1]))


def _round_qty(q, qty_step):
    factor = 1 / qty_step
    return round(math.floor(q * factor) / factor, len(str(qty_step).split(".")[-1]))


def calc_qty(entry_price, leverage, order_size_usd, min_qty, qty_step):
    position_size = order_size_usd * leverage
    if position_size < 5.0:
        position_size = 5.1
    raw_qty = position_size / entry_price
    qty = _round_step(raw_qty, qty_step)
    if qty < min_qty:
        qty = min_qty
    return qty


# ── business-level placement ──────────────────────────────────────────────────

def place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx):
    return _acct().place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx)


def place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step):
    return _acct().place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step)


def place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step):
    return _acct().place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step)


def place_market_close(symbol, close_side, position_idx, size):
    return _acct().place_market_close(symbol, close_side, position_idx, size)


def get_closed_pnl(start_ms=None, end_ms=None):
    return []
