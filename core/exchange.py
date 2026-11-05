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
import time
import requests
from pybit.unified_trading import HTTP
import config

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

def get_klines(symbol, interval, limit=50, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/kline", params={
                "category": "linear", "symbol": symbol,
                "interval": interval, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            raw = data["result"]["list"]
            candles = []
            for row in reversed(raw):
                candles.append({
                    "time": int(row[0]), "open": float(row[1]),
                    "high": float(row[2]), "low": float(row[3]),
                    "close": float(row[4]), "volume": float(row[5]),
                })
            return candles
        except Exception as e:
            print(f"  ⚠️ get_klines attempt {attempt + 1} failed for {symbol}/{interval}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_klines failed for {symbol}/{interval} after {retries} attempts.")


def get_orderbook(symbol, limit=20, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/orderbook", params={
                "category": "linear", "symbol": symbol, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]
        except Exception as e:
            print(f"  ⚠️ get_orderbook attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_orderbook failed for {symbol} after {retries} attempts.")


def get_ticker(symbol, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/tickers", params={
                "category": "linear", "symbol": symbol,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"][0]
        except Exception as e:
            print(f"  ⚠️ get_ticker attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_ticker failed for {symbol} after {retries} attempts.")


def get_recent_trades(symbol, limit=30, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/recent-trade", params={
                "category": "linear", "symbol": symbol, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"]
        except Exception as e:
            print(f"  ⚠️ get_recent_trades attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_recent_trades failed for {symbol} after {retries} attempts.")


def get_all_tickers(retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/tickers",
                             params={"category": "linear"}, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"]
        except Exception as e:
            print(f"  ⚠️ get_all_tickers attempt {attempt + 1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_all_tickers failed after {retries} attempts.")


# ═══════════════════════════════════════════════════════════════════════════════
# AUTHENTICATED READS
# ═══════════════════════════════════════════════════════════════════════════════

def get_instrument_info(symbol):
    """Returns min_qty, qty_step, tick_size, and max_leverage for a linear symbol."""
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
        r = _session.get_wallet_balance(accountType="UNIFIED", coin="USDT")
        result_list = r.get("result", {}).get("list", [])
        if not result_list:
            return {"total_wallet_balance": 0.0, "available_balance": 0.0}

        account_data = result_list[0]
        coin_list = account_data.get("coin", [])

        total_balance = safe_float(account_data.get("totalWalletBalance"))
        avail_balance = safe_float(account_data.get("totalAvailableBalance", total_balance))

        if coin_list:
            coin_data = coin_list[0]
            coin_wallet = safe_float(coin_data.get("walletBalance"), total_balance)
            coin_avail  = safe_float(coin_data.get("availableToWithdraw"), coin_wallet)
            if coin_wallet > 0.0:
                total_balance = coin_wallet
            if coin_avail > 0.0:
                avail_balance = coin_avail

        return {
            "total_wallet_balance": round(total_balance, 2),
            "available_balance":    round(avail_balance, 2),
        }
    except Exception as e:
        print(f"⚠️ Failed to parse Unified wallet balance: {e}")
        return {"total_wallet_balance": 0.0, "available_balance": 0.0}


def get_positions():
    """Returns all open linear positions with a non-zero size."""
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
    r = _session.get_closed_pnl(category="linear", limit=limit)
    if r.get("retCode") != 0:
        raise ValueError(f"Bybit error {r.get('retCode')}: {r.get('retMsg')}")
    return r.get("result", {}).get("list", [])


def get_open_orders(symbol):
    """Returns (dca_orders, tp_orders) for the given symbol."""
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


def get_closed_pnl_page(limit=100, cursor=None):
    """One page of closed PnL records. Bybit retains ~7 days."""
    kw = {"category": "linear", "limit": limit}
    if cursor:
        kw["cursor"] = cursor
    r = _session.get_closed_pnl(**kw)
    res = r.get("result", {})
    return res.get("list", []), res.get("nextPageCursor")


def get_executions(symbol, start_ms=None, end_ms=None, limit=100, cursor=None):
    """One page of execution (fill) records for a symbol."""
    kw = {"category": "linear", "symbol": symbol, "limit": limit}
    if start_ms:
        kw["startTime"] = start_ms
    if end_ms:
        kw["endTime"] = end_ms
    if cursor:
        kw["cursor"] = cursor
    r = _session.get_executions(**kw)
    res = r.get("result", {})
    return res.get("list", []), res.get("nextPageCursor")


def get_kline_range(symbol, interval, start_ms, end_ms, limit=200):
    """Candles for an explicit time window (max 200 per Bybit page)."""
    r = requests.get(f"{BASE_URL}/v5/market/kline", params={
        "category": "linear", "symbol": symbol,
        "interval": interval, "start": start_ms, "end": end_ms, "limit": limit,
    }, timeout=10)
    r.raise_for_status()
    data = r.json()
    if data.get("retCode", 0) != 0:
        raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
    rows = reversed(data["result"]["list"])
    return [{"time": int(x[0]), "open": float(x[1]), "high": float(x[2]),
             "low": float(x[3]), "close": float(x[4]), "volume": float(x[5])}
            for x in rows]


def detect_position_mode(symbol, direction):
    """
    Returns positionIdx based on whether the account is in Hedge or One-Way mode.
    One-Way → 0. Hedge → 1 for LONG, 2 for SHORT.
    """
    try:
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
    _session.cancel_order(category="linear", symbol=symbol, orderId=order_id)


def cancel_all_orders(symbol):
    """Cancels all open orders for a symbol."""
    _session.cancel_all_orders(category="linear", symbol=symbol)


def cancel_other_coin_orders(symbol):
    """
    Cancels all open orders on coins OTHER than symbol.
    Orders on the same symbol are left untouched.
    """
    print(f"\n🔍  Checking for open orders on other coins …")
    try:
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
            _session.cancel_order(category="linear", symbol=order["symbol"], orderId=order["orderId"])
            print(f"       ✅  Cancelled order {order['orderId']} on {order['symbol']}")
            cancelled += 1
        except Exception as e:
            print(f"       ❌  Failed to cancel order {order['orderId']} on {order['symbol']}: {e}")
            failed += 1

    print(f"    🏁  Cleanup complete — {cancelled} cancelled, {failed} failed.")


def cancel_all_open_orders():
    """
    Cancels ALL open orders on every coin. Used when flat (no positions):
    any live order is stale by definition — leftover entries or orphaned
    DCA/TP orders from a closed position.
    Returns (cancelled, failed) counts.
    """
    print(f"\n🧹  Flat-state sweep — checking for stale open orders …")
    try:
        response   = _session.get_open_orders(category="linear", settleCoin="USDT")
        all_orders = response.get("result", {}).get("list", [])
    except Exception as e:
        print(f"    ⚠️  Could not fetch open orders: {e}")
        return 0, 0

    if not all_orders:
        print(f"    ✅  No open orders. Nothing to sweep.")
        return 0, 0

    symbols = sorted(set(o.get("symbol", "?") for o in all_orders))
    print(f"    ⚠️  Found {len(all_orders)} stale order(s) on: {', '.join(symbols)} — cancelling all …")

    cancelled, failed = 0, 0
    for order in all_orders:
        try:
            _session.cancel_order(category="linear", symbol=order["symbol"], orderId=order["orderId"])
            print(f"       ✅  Cancelled order {order['orderId']} on {order['symbol']}")
            cancelled += 1
        except Exception as e:
            print(f"       ❌  Failed to cancel order {order['orderId']} on {order.get('symbol')}: {e}")
            failed += 1

    print(f"    🏁  Sweep complete — {cancelled} cancelled, {failed} failed.")
    return cancelled, failed


def count_open_orders():
    """Returns the total number of open linear orders (all symbols). 0 on error."""
    try:
        response = _session.get_open_orders(category="linear", settleCoin="USDT")
        return len(response.get("result", {}).get("list", []))
    except Exception as e:
        print(f"    ⚠️  Could not count open orders: {e}")
        return -1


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
    # Post-round floor: rounding DOWN can drag value back under Bybit's
    # 5 USDT minimum (e.g. 9.75 → 9 coins × $0.5231 = $4.71 → rejected 110094).
    # Ceil one step so value lands back at/above $5.1 (mirrors pm.py DCA guard).
    if qty * entry_price < 5.0:
        decimals = len(str(qty_step).rstrip("0").split(".")[-1]) if qty_step < 1 else 0
        steps = math.ceil((5.1 / entry_price) / qty_step)
        qty = round(steps * qty_step, decimals)
        if qty < min_qty:
            qty = min_qty
        print(f"    ⚡  Post-round value below $5 — ceiled qty to {qty} "
              f"(value ~${round(qty * entry_price, 2)}).")
    return qty


# ═══════════════════════════════════════════════════════════════════════════════
# BUSINESS-LEVEL PLACEMENT FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx, link_id=None):
    """
    Places the initial entry limit order with an attached partial TP.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    side     = "Buy" if direction == "LONG" else "Sell"
    qty_str  = _format_qty(qty, qty_step)
    link_params = {"orderLinkId": link_id} if link_id else {}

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

    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=side,
        orderType="Limit",
        qty=qty_str,
        price=str(entry),
        timeInForce="GTC",
        positionIdx=position_idx,
        **link_params,
        **tp_params,
    )


def place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step, link_id=None):
    """
    Places a DCA safety limit entry order with an embedded partial TP.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    qty_str = _format_qty(dca_qty, qty_step)
    link_params = {"orderLinkId": link_id} if link_id else {}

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

    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=side,
        orderType="Limit",
        qty=qty_str,
        price=str(dca_price),
        positionIdx=position_idx,
        timeInForce="GTC",
        **link_params,
        **tp_params,
    )


def place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step, link_id=None):
    """
    Places a standalone reduceOnly TP close order.
    TP order type is controlled by TP_ORDER_TYPE in config.
    Returns the raw Bybit API result dict.
    """
    qty_str = _format_qty(p_qty, qty_step)
    link_params = {"orderLinkId": link_id} if link_id else {}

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
        **link_params,
    )


def place_market_close(symbol, close_side, position_idx, size, link_id=None):
    """
    Places an emergency market close order for the full position size.
    Always market — this is never toggled.
    Returns the raw Bybit API result dict.
    """
    link_params = {"orderLinkId": link_id} if link_id else {}
    return _session.place_order(
        category="linear",
        symbol=symbol,
        side=close_side,
        orderType="Market",
        qty=str(size),
        positionIdx=position_idx,
        reduceOnly=True,
        **link_params,
    )
