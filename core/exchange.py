"""
exchange.py — Single source of truth for ALL Bybit API interaction.

Covers:
  - Public market data  (no auth required)
  - Authenticated reads (positions, orders, wallet, instrument info)
  - Authenticated writes (place order, cancel order, set leverage)
  - Business-level placement helpers (entry order, DCA tier, TP close, emergency exit)

A single pybit session is created at module load time from config.py.
No other module imports pybit or creates sessions.
"""

import math
import random
import time
import requests
from pybit.unified_trading import HTTP
import config
from core.throttle import acquire as _throttle_acquire

# ── Session (created once at import time) ─────────────────────────────────────

_session = HTTP(
    testnet=getattr(config, "TESTNET", False),
    api_key=getattr(config, "BYBIT_API_KEY", getattr(config, "API_KEY", "")),
    api_secret=getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", "")),
)

BASE_URL = "https://api.bybit.com"

# ── TP order type (Limit or Market) ──────────────────────────────────────────

_raw_tp = getattr(config, "TP_ORDER_TYPE", "Limit").strip().capitalize()
TP_ORDER_TYPE = _raw_tp if _raw_tp in ("Limit", "Market") else "Limit"
if _raw_tp not in ("Limit", "Market"):
    print(f"⚠️  Invalid TP_ORDER_TYPE '{getattr(config, 'TP_ORDER_TYPE', '')}' in config — defaulting to 'Limit'.")


# ═══════════════════════════════════════════════════════════════════════════════
# PUBLIC MARKET DATA  (unauthenticated, uses requests)
# ═══════════════════════════════════════════════════════════════════════════════

_RATE_LIMIT_RETRIES = 5
_NORMAL_RETRIES = 3
_BACKOFF_MAX = 30.0


def _public_get(path, params, retries=None, label=""):
    if retries is None:
        retries = _NORMAL_RETRIES
    for attempt in range(retries):
        try:
            _throttle_acquire(1)
            r = requests.get(f"{BASE_URL}{path}", params=params, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data
        except ValueError as e:
            err_str = str(e)
            is_ratelimit = "10006" in err_str
            if is_ratelimit:
                reset_ts = r.headers.get("X-Bapi-Limit-Reset-Timestamp")
                if reset_ts:
                    reset_s = int(reset_ts) / 1000.0
                    wait = max(0.1, reset_s - time.time() + 0.1)
                    print(f"  ⚠️  Rate limited — waiting {wait:.1f}s (reset at {reset_ts})")
                    time.sleep(wait)
                else:
                    backoff = min(2 ** attempt + random.uniform(0, 1), _BACKOFF_MAX)
                    print(f"  ⚠️  Rate limited — backing off {backoff:.1f}s")
                    time.sleep(backoff)
                if attempt >= retries - 1:
                    raise RuntimeError(f"Rate limited after {retries} attempts: {label} {e}")
                continue
            print(f"  ⚠️  {label} attempt {attempt + 1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
        except Exception as e:
            print(f"  ⚠️  {label} attempt {attempt + 1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"{label} failed after {retries} attempts.")


def get_klines(symbol, interval, limit=50, retries=None):
    label = f"get_klines {symbol}/{interval}"
    data = _public_get("/v5/market/kline", {
        "category": "linear", "symbol": symbol,
        "interval": interval, "limit": limit,
    }, retries=retries, label=label)
    raw = data["result"]["list"]
    candles = []
    for row in reversed(raw):
        candles.append({
            "time": int(row[0]), "open": float(row[1]),
            "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[5]),
        })
    return candles


def get_orderbook(symbol, limit=20, retries=None):
    label = f"get_orderbook {symbol}"
    data = _public_get("/v5/market/orderbook", {
        "category": "linear", "symbol": symbol, "limit": limit,
    }, retries=retries, label=label)
    return data["result"]


def get_ticker(symbol, retries=None):
    label = f"get_ticker {symbol}"
    data = _public_get("/v5/market/tickers", {
        "category": "linear", "symbol": symbol,
    }, retries=retries, label=label)
    return data["result"]["list"][0]


def get_recent_trades(symbol, limit=30, retries=None):
    label = f"get_recent_trades {symbol}"
    data = _public_get("/v5/market/recent-trade", {
        "category": "linear", "symbol": symbol, "limit": limit,
    }, retries=retries, label=label)
    return data["result"]["list"]


def get_all_tickers(retries=None):
    label = "get_all_tickers"
    data = _public_get("/v5/market/tickers",
                        {"category": "linear"},
                        retries=retries, label=label)
    return data["result"]["list"]


# ═══════════════════════════════════════════════════════════════════════════════
# AUTHENTICATED READS
# ═══════════════════════════════════════════════════════════════════════════════

def get_instrument_info(symbol):
    """Returns min_qty, qty_step, tick_size, and max_leverage for a linear symbol."""
    _throttle_acquire(1)
    r = _session.get_instruments_info(category="linear", symbol=symbol)
    info = r["result"]["list"][0]
    lot = info["lotSizeFilter"]
    price_filter = info["priceFilter"]
    leverage_filter = info.get("leverageFilter", {})
    return {
        "min_qty":      float(lot["minOrderQty"]),
        "qty_step":     float(lot["qtyStep"]),
        "tick_size":    float(price_filter["tickSize"]),
        "max_leverage": float(leverage_filter.get("maxLeverage", 100)),
    }


def get_wallet_balance_usdt():
    """Fetches real-time available and total wallet balance from Unified Trading Account."""
    def safe_float(val, default=0.0):
        if val is None:
            return default
        val_str = str(val).strip()
        if not val_str or val_str == "":
            return default
        try:
            return float(val_str)
        except ValueError:
            return default

    try:
        _throttle_acquire(1)
        r = _session.get_wallet_balance(accountType="UNIFIED", coin="USDT")
        result_list = r.get("result", {}).get("list", [])
        if not result_list:
            return {"total_wallet_balance": 0.0, "available_balance": 0.0,
                    "total_equity": 0.0, "total_perp_upl": 0.0, "cum_realised_pnl": 0.0}

        account_data = result_list[0]
        coin_list = account_data.get("coin", [])

        total_balance = safe_float(account_data.get("totalWalletBalance"))
        avail_balance = safe_float(account_data.get("totalAvailableBalance", total_balance))
        total_equity  = safe_float(account_data.get("totalEquity", total_balance))
        total_perp_upl = safe_float(account_data.get("totalPerpUPL", 0.0))

        cum_realised_pnl = 0.0
        if coin_list:
            coin_data = coin_list[0]
            coin_wallet = safe_float(coin_data.get("walletBalance"), total_balance)
            coin_avail  = safe_float(coin_data.get("availableToWithdraw"), coin_wallet)
            cum_realised_pnl = safe_float(coin_data.get("cumRealisedPnl", 0.0))
            if coin_wallet > 0.0:
                total_balance = coin_wallet
            if coin_avail > 0.0:
                avail_balance = coin_avail

        return {
            "total_wallet_balance": round(total_balance, 2),
            "available_balance":    round(avail_balance, 2),
            "total_equity":         round(total_equity, 2),
            "total_perp_upl":       round(total_perp_upl, 4),
            "cum_realised_pnl":     round(cum_realised_pnl, 4),
        }
    except Exception as e:
        print(f"⚠️ Failed to parse Unified wallet balance: {e}")
        return {"total_wallet_balance": 0.0, "available_balance": 0.0,
                "total_equity": 0.0, "total_perp_upl": 0.0, "cum_realised_pnl": 0.0}


def get_positions():
    """Returns all open linear positions with a non-zero size."""
    _throttle_acquire(1)
    r = _session.get_positions(category="linear", settleCoin="USDT")
    if r.get("retCode", 0) != 0:
        raise ValueError(f"Bybit error {r.get('retCode')}: {r.get('retMsg')}")
    return [p for p in r["result"]["list"] if float(p.get("size", 0)) > 0]


def has_active_position():
    """Returns True if at least one open linear position exists."""
    positions = get_positions()
    for pos in positions:
        symbol = pos.get("symbol", "?")
        side   = pos.get("side", "?")
        size   = float(pos.get("size", 0))
        print(f"    📌  Active position: {symbol} {side} | size={size}")
    return len(positions) > 0


def get_closed_pnl(limit=50):
    """Returns closed PnL records for linear contracts."""
    _throttle_acquire(1)
    r = _session.get_closed_pnl(category="linear", limit=limit)
    if r.get("retCode") != 0:
        raise ValueError(f"Bybit error {r.get('retCode')}: {r.get('retMsg')}")
    return r.get("result", {}).get("list", [])


def get_open_orders(symbol):
    """Returns (dca_orders, tp_orders) for the given symbol."""
    _throttle_acquire(1)
    r = _session.get_open_orders(category="linear", symbol=symbol, limit=50)
    if r.get("retCode", 0) != 0:
        raise ValueError(f"Bybit error {r.get('retCode')}: {r.get('retMsg')}")
    all_orders = r["result"]["list"]

    dca_orders = []
    tp_orders  = []
    for o in all_orders:
        is_reduce = o.get("reduceOnly") == True or str(o.get("reduceOnly", "")).lower() == "true"
        if is_reduce:
            tp_orders.append(o)
        else:
            dca_orders.append(o)
    return dca_orders, tp_orders


def detect_position_mode(symbol, direction):
    """
    Returns positionIdx based on whether the account is in Hedge or One-Way mode.
    One-Way → 0. Hedge → 1 for LONG, 2 for SHORT.
    """
    try:
        _throttle_acquire(1)
        r = _session.get_positions(category="linear", symbol=symbol)
        pos_list = r.get("result", {}).get("list", [])
        if len(pos_list) > 1:
            idx = 1 if direction == "LONG" else 2
            print(f"    ℹ️  Hedge Mode detected. Using positionIdx={idx}")
            return idx
        else:
            print(f"    ℹ️  One-Way Mode detected. Using positionIdx=0")
            return 0
    except Exception as e:
        idx = 1 if direction == "LONG" else 2
        print(f"    ⚠️  Failed to query position mode: {e}. Defaulting to Hedge Mode idx={idx}")
        return idx


# ═══════════════════════════════════════════════════════════════════════════════
# AUTHENTICATED WRITES — raw helpers
# ═══════════════════════════════════════════════════════════════════════════════

def set_leverage(symbol, leverage):
    """Syncs leverage on Bybit for a symbol. Handles 'already set' gracefully."""
    print(f"⚙️   Syncing exchange leverage to {leverage}x for {symbol} ...")
    try:
        _throttle_acquire(1)
        _session.set_leverage(
            category="linear",
            symbol=symbol,
            buyLeverage=str(leverage),
            sellLeverage=str(leverage),
        )
        print("    ✅ Exchange leverage synchronized successfully.")
    except Exception as e:
        if "110043" in str(e) or "leverage not modified" in str(e).lower():
            print("    ℹ️  Exchange leverage is already configured correctly.")
        else:
            print(f"    ⚠️  Leverage sync warning: {e}")


def cancel_order(symbol, order_id):
    """Cancels a single order by ID."""
    _throttle_acquire(1)
    _session.cancel_order(category="linear", symbol=symbol, orderId=order_id)


def cancel_all_orders(symbol):
    """Cancels all open orders for a symbol."""
    _throttle_acquire(1)
    _session.cancel_all_orders(category="linear", symbol=symbol)


def cancel_other_coin_orders(symbol):
    """
    Cancels all open orders on coins OTHER than symbol.
    Orders on the same symbol are left untouched.
    """
    print(f"\n🔍  Checking for open orders on other coins …")
    try:
        _throttle_acquire(1)
        response  = _session.get_open_orders(category="linear", settleCoin="USDT")
        all_orders = response.get("result", {}).get("list", [])
    except Exception as e:
        print(f"    ⚠️  Could not fetch open orders: {e}")
        return

    other_orders = [o for o in all_orders if o.get("symbol") != symbol]
    same_orders  = [o for o in all_orders if o.get("symbol") == symbol]

    if same_orders:
        print(f"    ℹ️  {len(same_orders)} existing order(s) found on {symbol} — keeping them.")
    if not other_orders:
        print(f"    ✅  No open orders found on other coins. Proceeding.")
        return

    other_symbols = sorted(set(o["symbol"] for o in other_orders))
    print(f"    ⚠️  Found open orders on other coin(s): {', '.join(other_symbols)}")
    print(f"    🧹  Cancelling {len(other_orders)} order(s) on other coins …")

    cancelled, failed = 0, 0
    for order in other_orders:
        try:
            _throttle_acquire(1)
            _session.cancel_order(category="linear", symbol=order["symbol"], orderId=order["orderId"])
            print(f"       ✅  Cancelled order {order['orderId']} on {order['symbol']}")
            cancelled += 1
        except Exception as e:
            print(f"       ❌  Failed to cancel order {order['orderId']} on {order['symbol']}: {e}")
            failed += 1

    print(f"    🏁  Cleanup complete — {cancelled} cancelled, {failed} failed.")


# ═══════════════════════════════════════════════════════════════════════════════
# SIZING HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def _round_step(value, step):
    """Round value DOWN to nearest step."""
    factor = 1 / step
    return math.floor(value * factor) / factor


def _format_qty(qty, qty_step):
    """Format qty string with correct decimal places."""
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
    """Calculates order quantity from margin, leverage, and price."""
    position_size = order_size_usd * leverage
    if position_size < 5.0:
        print(f"    ⚠️  Position value (${round(position_size, 2)}) is below Bybit's 5 USDT minimum.")
        print("    ⚡  Auto-scaling position value to 5.1 USDT.")
        position_size = 5.1
    raw_qty = position_size / entry_price
    qty = _round_step(raw_qty, qty_step)
    if qty < min_qty:
        qty = min_qty
    return qty


# ═══════════════════════════════════════════════════════════════════════════════
# BUSINESS-LEVEL PLACEMENT FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx):
    """
    Places the initial entry limit order with an attached partial TP.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    side     = "Buy" if direction == "LONG" else "Sell"
    qty_str  = _format_qty(qty, qty_step)

    tp_params = {}
    if tp and tp > 0:
        if TP_ORDER_TYPE == "Market":
            tp_params = {
                "takeProfit":   str(tp),
                "tpTriggerBy":  "MarkPrice",
                "tpslMode":     "Partial",
                "tpOrderType":  "Market",
            }
        else:  # Limit
            tp_params = {
                "takeProfit":   str(tp),
                "tpTriggerBy":  "MarkPrice",
                "tpslMode":     "Partial",
                "tpOrderType":  "Limit",
                "tpLimitPrice": str(tp),
            }

    _throttle_acquire(1)
    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=side,
        orderType="Limit",
        qty=qty_str,
        price=str(entry),
        timeInForce="GTC",
        positionIdx=position_idx,
        **tp_params,
    )


def place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step):
    """
    Places a DCA safety limit entry order with an embedded partial TP.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    qty_str = _format_qty(dca_qty, qty_step)

    if TP_ORDER_TYPE == "Market":
        tp_params = {
            "takeProfit":   str(tp_price),
            "tpTriggerBy":  "MarkPrice",
            "tpslMode":     "Partial",
            "tpOrderType":  "Market",
        }
    else:  # Limit
        tp_params = {
            "takeProfit":   str(tp_price),
            "tpTriggerBy":  "MarkPrice",
            "tpslMode":     "Partial",
            "tpOrderType":  "Limit",
            "tpLimitPrice": str(tp_price),
        }

    _throttle_acquire(1)
    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=side,
        orderType="Limit",
        qty=qty_str,
        price=str(dca_price),
        positionIdx=position_idx,
        timeInForce="GTC",
        **tp_params,
    )


def place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step):
    """
    Places a standalone reduceOnly TP close order.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    qty_str = _format_qty(p_qty, qty_step)

    _throttle_acquire(1)
    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=tp_close_side,
        orderType=TP_ORDER_TYPE,
        qty=qty_str,
        price=str(p_price) if TP_ORDER_TYPE == "Limit" else None,
        positionIdx=position_idx,
        reduceOnly=True,
        timeInForce="GTC" if TP_ORDER_TYPE == "Limit" else "IOC",
    )


def place_market_close(symbol, close_side, position_idx, size):
    """
    Places an emergency market close order for the full position size.
    Always market — this is never toggled.
    Returns the raw Bybit API result dict.
    """
    _throttle_acquire(1)
    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=close_side,
        orderType="Market",
        qty=str(size),
        positionIdx=position_idx,
        reduceOnly=True,
    )
