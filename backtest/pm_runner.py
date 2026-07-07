"""
pm_runner.py — Position Manager for backtesting.

Ported from flow/pm.py. Uses backtest.exchange_sim instead of
core.exchange.  Same Gridient DCA logic (unbounded spacing, no TP
pullback), same cycle stop guard, same hourly TP recalibration —
but all fills are simulated.

Called by the engine each time PM should run (15-min boundaries and
when reversal risk jumps).
"""

import math
from core import indicators
import backtest.exchange_sim as exchange
from backtest import config as cfg


# Constants matching live pm.py
DCA_MIN_DISTANCE_ATR = 0.5
MIN_TP_PROFIT_ATR = 0.3
TP_RECALIBRATE_MS = 3600000  # 1 hour in milliseconds (matches bar_ts scale)
TP_MIN_UNITS = 2
DCA_SPACING_FACTOR = 1
TP_SPACING_FACTOR = 1


# ── state ─────────────────────────────────────────────────────────────────

class PMState:
    def __init__(self):
        self.last_tp_run = 0.0


# ── Gridient helpers ──────────────────────────────────────────────────────

def get_dca_spacing_multiplier(reversal_risk):
    """Gridient: DCA spacing grows with risk (expand when market turns)."""
    return 1.0 + reversal_risk * DCA_SPACING_FACTOR


def get_tp_spacing_multiplier(reversal_risk):
    """Gridient: TP spacing shrinks with risk (compress when market turns)."""
    return 1.0 + (1.0 - reversal_risk) * TP_SPACING_FACTOR


def _geo_dca_prices(mark, side, atr, dca_spacing, max_tiers):
    prices = []
    cumulative = 0.0
    for i in range(max_tiers):
        tier_gap = atr * DCA_MIN_DISTANCE_ATR * dca_spacing * (cfg.GEO_RATIO ** i)
        cumulative += tier_gap
        if side == "Buy":
            prices.append(mark - cumulative)
        else:
            prices.append(mark + cumulative)
    return prices


def _geo_tp_for_dca(dca_price, side, atr, tp_spacing, tier_idx):
    distance = atr * MIN_TP_PROFIT_ATR * tp_spacing * (cfg.GEO_RATIO ** tier_idx)
    if side == "Buy":
        return dca_price + distance
    else:
        return dca_price - distance


def _geo_tp_for_unit(base_price, side, atr, tp_spacing, tier_idx):
    distance = atr * MIN_TP_PROFIT_ATR * tp_spacing * (cfg.GEO_RATIO ** tier_idx)
    if side == "Buy":
        return base_price + distance
    else:
        return base_price - distance


# ── trade context ─────────────────────────────────────────────────────────

def _load_trade_context(context):
    """Extract leverage, margin, and cycle_start_balance from context dict."""
    leverage = context.get("leverage")
    order_size_usd = context.get("margin_size_usd")
    cycle_start_balance = context.get("cycle_start_balance", 0.0)

    if leverage is None:
        leverage = 10
    if order_size_usd is None:
        order_size_usd = round(100 * cfg.ORDER_SIZE_PCT / 100, 4)
    if cycle_start_balance is None:
        cycle_start_balance = 0.0

    return int(leverage), float(order_size_usd), float(cycle_start_balance)


# ── critical exit ─────────────────────────────────────────────────────────

def _critical_exit(symbol, size, side, position_idx, reason):
    close_side = "Sell" if side == "Buy" else "Buy"
    try:
        exchange.cancel_all_orders(symbol)
        r = exchange.place_market_close(symbol, close_side, position_idx, size)
        return {
            "action": "CRITICAL_EXIT",
            "symbol": symbol,
            "size": size,
            "reason": reason,
            "result": r.get("retCode"),
        }
    except Exception as e:
        return {"action": "CRITICAL_EXIT_FAILED", "error": str(e)}


# ── grid deployment ───────────────────────────────────────────────────────

def _replace_grid(symbol, side, position_idx, open_dca_orders,
                  mark, atr, order_size_usd, leverage, min_qty, qty_step, tick_size,
                  max_margin_budget, position_margin, dca_spacing, tp_spacing):
    for o in open_dca_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
        except Exception:
            pass

    dca_prices = _geo_dca_prices(mark, side, atr, dca_spacing, cfg.MAX_DCA_TIERS)

    deployed = []
    total_deployed = 0.0

    for i, dca_price in enumerate(dca_prices):
        if position_margin + total_deployed + order_size_usd > max_margin_budget:
            break

        dca_price = exchange._round_price(dca_price, tick_size)
        tp_price_raw = _geo_tp_for_dca(dca_price, side, atr, tp_spacing, i)
        tp_price = exchange._round_price(tp_price_raw, tick_size)

        if side == "Buy" and tp_price <= dca_price:
            tp_price = exchange._round_price(dca_price + atr * MIN_TP_PROFIT_ATR, tick_size)
        elif side == "Sell" and tp_price >= dca_price:
            tp_price = exchange._round_price(dca_price - atr * MIN_TP_PROFIT_ATR, tick_size)

        notional = max(order_size_usd * leverage, 5.1)
        dca_qty = exchange._round_qty(notional / dca_price, qty_step)
        if dca_qty < min_qty:
            dca_qty = min_qty
        if dca_qty * dca_price < 5.0:
            steps = math.ceil(5.1 / dca_price / qty_step)
            dca_qty = round(steps * qty_step, len(str(qty_step).split(".")[-1]))

        try:
            r = exchange.place_dca_order(symbol, side, position_idx,
                                         dca_price, tp_price, dca_qty, qty_step)
            if r.get("retCode") == 0:
                deployed.append({"qty": dca_qty, "entry_price": dca_price,
                                 "tp": tp_price, "tier": i + 1})
                total_deployed += order_size_usd
        except Exception:
            pass

    return deployed


# ── TP recalibration ──────────────────────────────────────────────────────

def _recalibrate_tps(symbol, side, position_idx, active_tp_orders,
                     total_qty, unit_qty, units_count,
                     entry_price, mark, atr,
                     order_size_usd, leverage, min_qty, qty_step, tick_size,
                     tp_spacing):
    tp_close_side = "Sell" if side == "Buy" else "Buy"

    standalone_tps = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side and
           str(o.get("reduceOnly", "")).lower() == "true"
    ]

    if not standalone_tps:
        return []

    for o in standalone_tps:
        try:
            exchange.cancel_order(symbol, o["orderId"])
        except Exception:
            pass

    notional = max(order_size_usd * leverage, 5.1)
    qty_decimals = len(str(qty_step).split(".")[-1])
    allocated = 0.0

    base_price = max(entry_price, mark) if side == "Buy" else min(entry_price, mark)

    tp_orders = []
    for idx in range(units_count):
        raw_tp = _geo_tp_for_unit(base_price, side, atr,
                                   tp_spacing, idx)
        tp_price = exchange._round_price(raw_tp, tick_size)

        if side == "Buy" and tp_price <= mark:
            tp_price = exchange._round_price(
                mark + atr * MIN_TP_PROFIT_ATR * (idx + 1), tick_size)
        elif side == "Sell" and tp_price >= mark:
            tp_price = exchange._round_price(
                mark - atr * MIN_TP_PROFIT_ATR * (idx + 1), tick_size)

        if idx == units_count - 1:
            qty = round(total_qty - allocated, qty_decimals)
        else:
            if tp_price <= 0:
                tp_price = mark  # guard against zero in ultra-low-price coins
            qty = exchange._round_qty(notional / tp_price, qty_step)
        if qty < min_qty:
            qty = min_qty

        tp_orders.append({"qty": qty, "price": tp_price})
        allocated = round(allocated + qty, qty_decimals)

    tp_orders.sort(key=lambda x: x["price"], reverse=(side == "Sell"))

    placed = []
    for idx, item in enumerate(tp_orders):
        qty = exchange._round_qty(item["qty"], qty_step)
        price = item["price"]
        if qty < min_qty:
            qty = min_qty
        try:
            r = exchange.place_tp_order(symbol, tp_close_side, position_idx, price, qty, qty_step)
            if r.get("retCode") == 0:
                placed.append({"qty": qty, "price": price, "tier": idx + 1})
        except Exception:
            pass

    return placed


# ── main entry ────────────────────────────────────────────────────────────

def execute(trade_context, state, reversal_risk=0.0, bar_ts=None):
    """
    Run one PM cycle. Returns a dict of events for the engine to log.

    Args:
        trade_context: dict with leverage, margin_size_usd, cycle_start_balance
        state: PMState instance
        reversal_risk: 0-1 float from risk scoring

    Returns:
        dict with keys:
            events: list of event dicts
            is_exit: bool — True if cycle ended (stop or all TPs filled)
            outcome: str or None — 'CYCLE_STOP', 'TP_HIT', 'CLOSED_LOSS'
    """
    events = []

    leverage, order_size_usd, cycle_start_balance = _load_trade_context(trade_context)

    positions = exchange.get_positions()
    if not positions:
        if cycle_start_balance > 0:
            balance_info = exchange.get_wallet_balance_usdt()
            current_equity = balance_info["total_wallet_balance"]
            pnl = round(current_equity - cycle_start_balance, 4)
            outcome = "TP_HIT" if pnl >= 0 else "CLOSED_LOSS"
            events.append({
                "type": "cycle_end",
                "outcome": outcome,
                "start_balance": cycle_start_balance,
                "end_balance": current_equity,
                "pnl": pnl,
            })
            return {"events": events, "is_exit": True, "outcome": outcome}
        return {"events": events, "is_exit": False, "outcome": None}

    pos = positions[0]
    symbol = pos.get("symbol")
    side = pos.get("side")
    size = float(pos.get("size", 0))
    entry_price = float(pos.get("avgPrice", 0))
    mark_price = float(pos.get("markPrice", 0))
    pos_lev = float(pos.get("leverage", leverage))
    position_idx = int(pos.get("positionIdx", 0))

    if entry_price <= 0:
        return {"events": events, "is_exit": False, "outcome": None}

    balance_info = exchange.get_wallet_balance_usdt()
    current_equity = balance_info["total_wallet_balance"]

    # Cycle stop check
    if cycle_start_balance > 0:
        drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance * 100
        if drop_pct >= cfg.CYCLE_STOP_PCT:
            reason = f"Equity dropped {round(drop_pct, 3)}% below cycle start {cycle_start_balance}"
            exit_event = _critical_exit(symbol, size, side, position_idx, reason)
            events.append({
                "type": "cycle_stop",
                "drop_pct": round(drop_pct, 3),
                "exit": exit_event,
                "pnl": round(current_equity - cycle_start_balance, 4),
            })
            return {"events": events, "is_exit": True, "outcome": "CYCLE_STOP"}

    # Instrument filters
    filters = exchange.get_instrument_info(symbol)
    min_qty = filters["min_qty"]
    qty_step = filters["qty_step"]
    tick_size = filters["tick_size"]

    # Open orders
    open_dca_orders, active_tp_orders = exchange.get_open_orders(symbol)
    open_dca_orders = [o for o in open_dca_orders if o.get("side") == side]

    # Indicators
    c15 = exchange.get_klines(symbol, "15", limit=60)
    atr = indicators.calc_atr(c15) or (mark_price * 0.005)
    closes = [c["close"] for c in c15]
    rsi = indicators.calc_rsi(closes)

    # Unit sizing
    notional_per_unit = max(order_size_usd * leverage, 5.1)
    unit_qty = exchange._round_qty(notional_per_unit / entry_price, qty_step)
    if unit_qty < min_qty:
        unit_qty = min_qty
    total_qty = exchange._round_qty(size, qty_step)
    units_count = max(1, math.floor(total_qty / unit_qty))

    # Gridient scaling — DCA expands with risk, TP compresses
    dca_spacing = get_dca_spacing_multiplier(reversal_risk)
    tp_spacing = get_tp_spacing_multiplier(reversal_risk)

    # Clean zombie TP orders before deploying grid: cancel any TP whose
    # price is > 3 ATR from mark in the wrong direction (will never fill).
    for o in active_tp_orders:
        try:
            o_price = float(o.get("price", 0))
            if o_price <= 0:
                continue
            if side == "Buy" and o.get("side") == "Sell":
                if o_price < mark_price - 3 * atr:
                    exchange.cancel_order(symbol, o["orderId"])
            elif side == "Sell" and o.get("side") == "Buy":
                if o_price > mark_price + 3 * atr:
                    exchange.cancel_order(symbol, o["orderId"])
        except Exception:
            pass

    position_notional = total_qty * mark_price
    position_margin = position_notional / leverage
    max_margin_budget = round(current_equity * cfg.MAX_DCA_BUDGET_PCT / 100, 2)
    deployed = _replace_grid(
        symbol, side, position_idx, open_dca_orders,
        mark_price, atr, order_size_usd, leverage,
        min_qty, qty_step, tick_size, max_margin_budget,
        position_margin, dca_spacing, tp_spacing,
    )
    if deployed:
        events.append({
            "type": "grid_deployed",
            "tiers": len(deployed),
            "dca_orders": deployed,
            "atr": round(atr, 4),
            "spacing_mult": round(dca_spacing, 2),
            "reversal_risk": reversal_risk,
        })

    # Hourly TP recalibration
    if bar_ts is None:
        bar_ts = 0.0
    tp_elapsed = bar_ts - state.last_tp_run
    pos_notional = total_qty * mark_price
    min_notional = TP_MIN_UNITS * notional_per_unit

    if tp_elapsed >= TP_RECALIBRATE_MS and pos_notional >= min_notional:
        recal = _recalibrate_tps(
            symbol, side, position_idx, active_tp_orders,
            total_qty, unit_qty, units_count,
            entry_price, mark_price, atr,
            order_size_usd, leverage, min_qty, qty_step, tick_size,
            tp_spacing,
        )
        if recal:
            events.append({"type": "tp_recalibrated", "orders": recal})
        state.last_tp_run = bar_ts

    return {"events": events, "is_exit": False, "outcome": None}
