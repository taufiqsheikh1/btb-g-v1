"""
pm.py — Algo Position Manager

Runs every 15 minutes while a position is open.
All decisions are pure Python — no AI calls.

WHAT IT DOES EACH CYCLE:
  1. Cycle stop check   — if wallet equity has dropped CYCLE_STOP_PCT% below
                           cycle_start_balance, close everything immediately.
  2. Grid deployment    — cancel existing DCA limit orders and place 3 new
                           tiers at geometric ATR distances from current mark,
                           each with an embedded take-profit (Gridient-scaled).
  3. TP recalibration   — once per hour, replace all standalone TP orders with
                           fresh ones at geometric ATR distances from the
                           average entry price, one TP per filled unit.

GRIDIENT (Grid + Gradient):
  DCA spacing and TP placement scale dynamically with reversal risk.
  - Low risk  -> DCA compressed (tight), TP expanded (full ATR distance)
  - High risk -> DCA expanded (wide), TP compressed (pulled back for fast exit)
  Spacing follows a geometric progression: each tier is GEO_RATIO x further
  than the previous, creating a fade-out effect.  The direction of asymmetry
  is driven by reversal risk: when risk is elevated, DCA orders spread out
  (avoid piling in) and TPs are pulled back closer to their entries.

DECISION RULES (all algo):
  REPLACE_GRID  : always - every 15m cycle cancels and re-deploys DCA grid
                   with fresh Gridient-adjusted geometric prices.
  TP_RECALIBRATE: every 60m - replaces standalone TPs with fresh geometric
                   levels based on average entry price.
  CRITICAL_EXIT : wallet equity dropped CYCLE_STOP_PCT% below cycle start balance

DCA PLACEMENT:
  Tiers placed at geometric ATR distances below (LONG) or above (SHORT) the
  current mark price.  Each tier gets an embedded TP at the same geometric
  ATR distance above its own entry (LONG) or below (SHORT), scaled by the
  current Gridient parameters.

TP RECALIBRATION:
  Standalone reduceOnly TP orders are replaced hourly.  Each filled position
  unit gets a TP at geometric ATR distance from the average entry price,
  pulled back by Gridient.  Qty per TP is sized by the unit's margin at the
  target price (one unit = one initial-margin-sized chunk).

Run standalone:
    python3 -m flow.pm
"""

import json
import time
import math
import os
import csv
from datetime import datetime, timezone
import config
from core import exchange, indicators
from paths import LAST_ORDER, DECISION, PM_HISTORY, PM_STATE, CYCLE_LOG, COOLDOWN

# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

MAX_DCA_TIERS        = int(getattr(config, "MAX_DCA_TIERS",      3))
MAX_DCA_BUDGET_PCT   = float(getattr(config, "MAX_DCA_BUDGET_PCT", 15.0))
CYCLE_STOP_PCT       = float(getattr(config, "CYCLE_STOP_PCT",     5.0))
GEO_RATIO            = float(getattr(config, "GEO_RATIO",          1.5))
COOLDOWN_CYCLES      = int(getattr(config, "COOLDOWN_CYCLES",      2))

DCA_MIN_DISTANCE_ATR = 0.5   # Min ATR gap between mark and first DCA tier
MIN_TP_PROFIT_ATR    = 0.3   # Min ATR profit distance on every DCA TP
TP_RECALIBRATE_S     = 3600  # Hourly TP recalibration
TP_MIN_UNITS         = 2     # Skip standalone TP recalibration below this many units

TP_PULLBACK_RATIO_MAX = 0.40   # Max fraction of TP distance to pull back toward entry


def _write_cooldown():
    """Write a cooldown file that prevents the looper from starting a new
    trade for COOLDOWN_CYCLES × 5 minutes after a CYCLE_STOP."""
    if COOLDOWN_CYCLES <= 0:
        return
    cooldown_s = COOLDOWN_CYCLES * 300
    state = {
        "cooldown_until": time.time() + cooldown_s,
        "reason": "CYCLE_STOP",
        "cycles": COOLDOWN_CYCLES,
    }
    try:
        with open(COOLDOWN, "w") as f:
            json.dump(state, f)
        print(f"    🧊  Cooldown set — no new trades for {COOLDOWN_CYCLES} cycle(s).")
    except Exception as e:
        print(f"    ⚠️  Could not write cooldown file: {e}")


def get_dynamic_spacing_multiplier(reversal_risk):
    """Gridient: DCA spacing expands as risk rises.
    1.0 = normal, > 1.0 = wider (high risk -> avoid piling in)."""
    return 1.0 + reversal_risk


def get_tp_pullback_ratio(reversal_risk):
    """Gridient: TP compresses as risk rises.
    0.0 - 0.40: fraction of TP distance to pull back toward entry.
    Higher risk -> TP placed closer to entry (faster exit, smaller profit)."""
    return reversal_risk * TP_PULLBACK_RATIO_MAX


# ---------------------------------------------------------------------------
# GEOMETRIC GRIDIENT PRICING
# ---------------------------------------------------------------------------

def _geo_dca_prices(mark, side, atr, dca_spacing, max_tiers):
    """DCA limit prices at geometric ATR distances from mark.

    Each tier is GEO_RATIO x further than the previous, creating a fade-out
    effect: tight near mark, spreading out with distance.

    Returns list of prices, nearest to furthest from mark.
    """
    prices = []
    cumulative = 0.0
    for i in range(max_tiers):
        tier_gap = atr * DCA_MIN_DISTANCE_ATR * dca_spacing * (GEO_RATIO ** i)
        cumulative += tier_gap
        if side == "Buy":
            prices.append(mark - cumulative)
        else:
            prices.append(mark + cumulative)
    return prices


def _geo_tp_for_dca(dca_price, side, atr, tp_spacing, tp_pullback, tier_idx):
    """Embedded TP price for a single DCA tier, relative to the DCA entry.

    TP is at geometric ATR distance above (LONG) / below (SHORT) the DCA
    entry, then pulled back toward entry by the Gridient pullback ratio.
    Higher risk -> more pullback -> faster exit for that tier.
    """
    distance = atr * MIN_TP_PROFIT_ATR * tp_spacing * (GEO_RATIO ** tier_idx)
    if side == "Buy":
        raw = dca_price + distance
        return raw - distance * tp_pullback
    else:
        raw = dca_price - distance
        return raw + distance * tp_pullback


def _geo_tp_for_unit(base_price, side, atr, tp_spacing, tp_pullback, tier_idx):
    """TP price for a filled position unit, relative to a base price.

    Used during hourly recalibration.  TP is at geometric ATR distance
    above (LONG) / below (SHORT) the base price (average entry), then
    pulled back by the Gridient ratio.
    """
    distance = atr * MIN_TP_PROFIT_ATR * tp_spacing * (GEO_RATIO ** tier_idx)
    if side == "Buy":
        raw = base_price + distance
        return raw - distance * tp_pullback
    else:
        raw = base_price - distance
        return raw + distance * tp_pullback


# ---------------------------------------------------------------------------
# LOGGING
# ---------------------------------------------------------------------------

def _log_action(symbol, action, size, price, reason,
                reversal_risk=None, risk_signals=None):
    new = not os.path.exists(PM_HISTORY) or os.path.getsize(PM_HISTORY) == 0
    with open(PM_HISTORY, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["timestamp", "symbol", "action", "size", "price", "reason",
                        "reversal_risk", "risk_signals"])
        w.writerow([datetime.now(timezone.utc).isoformat(), symbol, action, size, price, reason,
                    reversal_risk, json.dumps(risk_signals) if risk_signals else None])


def _log_cycle(symbol, outcome, start_balance, end_balance, pnl_usd,
               reversal_risk=None, risk_adjusted=False):
    new = not os.path.exists(CYCLE_LOG) or os.path.getsize(CYCLE_LOG) == 0
    with open(CYCLE_LOG, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["timestamp", "symbol", "outcome", "start_balance",
                        "end_balance", "pnl_usd", "pnl_pct",
                        "reversal_risk", "risk_adjusted"])
        pnl_pct = round((pnl_usd / start_balance) * 100, 4) if start_balance else 0
        w.writerow([datetime.now(timezone.utc).isoformat(), symbol, outcome,
                    start_balance, end_balance, pnl_usd, pnl_pct,
                    reversal_risk, risk_adjusted])


# ---------------------------------------------------------------------------
# STATE
# ---------------------------------------------------------------------------

def _load_state():
    try:
        with open(PM_STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"last_tp_run": 0}


def _save_state(state):
    with open(PM_STATE, "w") as f:
        json.dump(state, f, indent=2)


# ---------------------------------------------------------------------------
# LOAD TRADE CONTEXT
# ---------------------------------------------------------------------------

def _load_trade_context():
    leverage           = None
    order_size_usd     = None
    cycle_start_balance = 0.0

    for path, lev_key, size_key in [
        (LAST_ORDER, "leverage",  "order_size_usd"),
        (DECISION,   "leverage",  "margin_size_usd"),
    ]:
        try:
            with open(path) as f:
                d = json.load(f)
            if leverage is None:
                v = d.get(lev_key)
                if v and int(float(v)) > 0:
                    leverage = int(float(v))
                    print(f"    Leverage {leverage}x loaded from {os.path.basename(path)}")
            if order_size_usd is None:
                v = d.get(size_key)
                if v and float(v) > 0:
                    order_size_usd = float(v)
                    print(f"    Margin ${order_size_usd} loaded from {os.path.basename(path)}")
            if cycle_start_balance == 0.0 and path == LAST_ORDER:
                csb = d.get("cycle_start_balance", 0.0)
                if csb and float(csb) > 0:
                    cycle_start_balance = float(csb)
                    print(f"    Cycle start balance: ${cycle_start_balance}")
        except (FileNotFoundError, Exception):
            pass

    if leverage is None:
        cfg = getattr(config, "LEVERAGE", None)
        leverage = int(cfg) if cfg else 10
        print(f"    Warning: Leverage fallback to config: {leverage}x")

    if order_size_usd is None:
        pct            = float(getattr(config, "ORDER_SIZE_PCT", 0.25))
        order_size_usd = round(100 * pct / 100, 4)
        print(f"    Warning: Margin fallback: ${order_size_usd}")

    if cycle_start_balance == 0.0:
        print("    Warning: cycle_start_balance not found - cycle stop guard disabled this run.")

    return leverage, order_size_usd, cycle_start_balance


# ---------------------------------------------------------------------------
# CRITICAL EXIT
# ---------------------------------------------------------------------------

def _critical_exit(symbol, size, side, position_idx, reason,
                   reversal_risk=None, risk_signals=None):
    print(f"\nCRITICAL EXIT - {reason}")
    close_side = "Sell" if side == "Buy" else "Buy"
    try:
        exchange.cancel_all_orders(symbol)
        r = exchange.place_market_close(symbol, close_side, position_idx, size)
        print(f"    Market close sent. Code: {r.get('retCode')}")
        _log_action(symbol, "CRITICAL_EXIT", size, 0.0, reason,
                    reversal_risk, risk_signals)
    except Exception as e:
        print(f"    Market close failed: {e}")


# ---------------------------------------------------------------------------
# GEOMETRIC GRID EXECUTION
# ---------------------------------------------------------------------------

def _replace_grid(symbol, side, position_idx, open_dca_orders,
                  mark, atr,
                  order_size_usd, leverage, min_qty, qty_step, tick_size,
                  dca_budget, spacing_multiplier=1.0, tp_pullback_ratio=0.0):
    """Cancel existing DCA orders and deploy 3 fresh geometric Gridient tiers.

    Each tier is placed at a geometric ATR distance from the current mark
    price with an embedded TP at the same geometric ATR distance from the
    tier's own entry, pulled back by Gridient.
    """
    print("Replacing Gridient grid ...")

    for o in open_dca_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as e:
            print(f"    Could not cancel order {o.get('orderId')}: {e}")

    dca_prices = _geo_dca_prices(mark, side, atr, spacing_multiplier, MAX_DCA_TIERS)

    deployed_orders = []
    total_deployed  = 0.0

    for i, dca_price in enumerate(dca_prices):
        if total_deployed + order_size_usd > dca_budget:
            print(f"    DCA budget cap ${round(dca_budget,2)} reached at tier {i+1}.")
            break

        dca_price = exchange._round_price(dca_price, tick_size)

        tp_price_raw = _geo_tp_for_dca(dca_price, side, atr, spacing_multiplier,
                                        tp_pullback_ratio, i)
        tp_price = exchange._round_price(tp_price_raw, tick_size)

        # Direction guard: embedded TP must be on the correct side of DCA price
        if side == "Buy" and tp_price <= dca_price:
            tp_price = exchange._round_price(dca_price + atr * MIN_TP_PROFIT_ATR, tick_size)
        elif side == "Sell" and tp_price >= dca_price:
            tp_price = exchange._round_price(dca_price - atr * MIN_TP_PROFIT_ATR, tick_size)

        # Sizing
        notional = max(order_size_usd * leverage, 5.1)
        dca_qty  = exchange._round_qty(notional / dca_price, qty_step)
        if dca_qty < min_qty:
            dca_qty = min_qty
        if dca_qty * dca_price < 5.0:
            steps   = math.ceil(5.1 / dca_price / qty_step)
            dca_qty = round(steps * qty_step, len(str(qty_step).split(".")[-1]))

        atr_dist = abs(mark - dca_price) / atr
        print(f"    [Tier {i+1}] {dca_qty} @ {dca_price}  TP:{tp_price}  "
              f"(geo ATR dist {round(atr_dist, 2)}x)")

        try:
            r = exchange.place_dca_order(symbol, side, position_idx,
                                         dca_price, tp_price, dca_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                deployed_orders.append({"qty": dca_qty, "entry_price": dca_price})
                total_deployed += order_size_usd
                _log_action(symbol, f"DCA_TIER_{i+1}", dca_qty, dca_price,
                            f"geo ATR tier {i+1} | TP {tp_price}")
            else:
                print(f"    Rejected tier {i+1}: {r.get('retMsg')}")
        except Exception as e:
            print(f"    Tier {i+1} placement failed: {e}")

    return deployed_orders


# ---------------------------------------------------------------------------
# TP RECALIBRATION (hourly, geometric ATR from average entry)
# ---------------------------------------------------------------------------

def _recalibrate_tps(symbol, side, position_idx, active_tp_orders,
                     total_qty, unit_qty, units_count,
                     entry_price, mark, atr,
                     order_size_usd, leverage, min_qty, qty_step, tick_size,
                     spacing_multiplier=1.0, tp_pullback_ratio=0.0):
    """Replace standalone TP orders with fresh geometric Gridient levels.

    Cancels all existing reduceOnly TP orders and places new ones at
    geometric ATR distances from the average entry price, one per filled
    unit, sized by margin at target price.
    """
    tp_close_side = "Sell" if side == "Buy" else "Buy"

    standalone_tps = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side and
           str(o.get("reduceOnly", "")).lower() == "true"
    ]

    if not standalone_tps:
        print("    No standalone TP orders to recalibrate.")
        return

    print(f"    Replacing {len(standalone_tps)} standalone TP order(s) ...")
    for o in standalone_tps:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as e:
            print(f"    Could not cancel TP {o.get('orderId')}: {e}")

    notional     = max(order_size_usd * leverage, 5.1)
    qty_decimals = len(str(qty_step).split(".")[-1])
    allocated    = 0.0

    # Base for TP distance: higher of entry and mark (conservative for LONG)
    base_price = max(entry_price, mark) if side == "Buy" else min(entry_price, mark)

    tp_orders = []
    for idx in range(units_count):
        raw_tp = _geo_tp_for_unit(base_price, side, atr,
                                   spacing_multiplier, tp_pullback_ratio, idx)
        tp_price = exchange._round_price(raw_tp, tick_size)

        # Direction guard: TP must be on the correct side of current mark
        if side == "Buy" and tp_price <= mark:
            tp_price = exchange._round_price(
                mark + atr * MIN_TP_PROFIT_ATR * (idx + 1), tick_size
            )
        elif side == "Sell" and tp_price >= mark:
            tp_price = exchange._round_price(
                mark - atr * MIN_TP_PROFIT_ATR * (idx + 1), tick_size
            )

        # Qty per unit sized by margin at the target price
        if idx == units_count - 1:
            qty = round(total_qty - allocated, qty_decimals)
        else:
            qty = exchange._round_qty(notional / tp_price, qty_step)
        if qty < min_qty:
            qty = min_qty

        tp_orders.append({"qty": qty, "price": tp_price})
        allocated = round(allocated + qty, qty_decimals)

    tp_orders.sort(key=lambda x: x["price"], reverse=(side == "Sell"))

    for idx, item in enumerate(tp_orders):
        qty   = exchange._round_qty(item["qty"], qty_step)
        price = item["price"]
        if qty < min_qty:
            qty = min_qty
        try:
            r = exchange.place_tp_order(symbol, tp_close_side, position_idx, price, qty, qty_step)
            time.sleep(0.1)
            status = "ok" if r.get("retCode") == 0 else f"fail: {r.get('retMsg')}"
            print(f"    [TP {idx+1}] {qty} @ {price}  {status}")
            if r.get("retCode") == 0:
                _log_action(symbol, f"TP_RECAL_{idx+1}", qty, price, "hourly recalibration")
        except Exception as e:
            print(f"    TP {idx+1} failed: {e}")


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def execute_strategy(reversal_risk=0.0, risk_signals=None):
    print("\n" + "-" * 50)
    print("  Position Manager")
    print("-" * 50)

    if not getattr(config, "BYBIT_API_KEY", None):
        print("Bybit credentials missing in config.py.")
        return

    # Load trade context
    print("Loading trade context ...")
    leverage, order_size_usd, cycle_start_balance = _load_trade_context()

    # PM state
    state = _load_state()

    # Active positions
    print("\nFetching active positions ...")
    try:
        positions = exchange.get_positions()
    except Exception as e:
        print(f"Exchange handshake failed: {e}")
        return

    if not positions:
        print("No active positions. PM dormant.")

        # Detect clean cycle end (TP hit)
        if cycle_start_balance > 0:
            try:
                balance_info = exchange.get_wallet_balance_usdt()
                current_equity = balance_info["total_wallet_balance"]
                pnl = round(current_equity - cycle_start_balance, 4)
                outcome = "TP_HIT" if pnl >= 0 else "CLOSED_LOSS"
                print(f"    Cycle ended. Start: ${cycle_start_balance} -> "
                      f"Now: ${current_equity} | PnL: ${pnl}")
                _log_cycle("UNKNOWN", outcome, cycle_start_balance, current_equity, pnl,
                           reversal_risk=reversal_risk, risk_adjusted=(reversal_risk > 0))
            except Exception:
                pass
        return

    if len(positions) > 1:
        extras = [p.get("symbol", "?") for p in positions[1:]]
        print(f"{len(extras)} additional position(s) not managed this cycle: {extras}")

    pos           = positions[0]
    symbol        = pos.get("symbol")
    side          = pos.get("side")
    size          = float(pos.get("size", 0.0))
    entry_price   = float(pos.get("avgPrice") or pos.get("entryPrice") or 0.0)
    mark_price    = float(pos.get("markPrice") or 0.0)
    pos_lev       = float(pos.get("leverage") or leverage)
    unrealized    = float(pos.get("unrealisedPnl") or pos.get("unrealizedPnl") or 0.0)
    position_idx  = int(pos.get("positionIdx", 0))

    if entry_price <= 0:
        print("Invalid entry price (0). Aborting to protect collateral.")
        return

    # Wallet balance
    print("Fetching wallet balance ...")
    balance_info   = exchange.get_wallet_balance_usdt()
    current_equity = balance_info["total_wallet_balance"]
    print(f"    Equity: ${current_equity}  |  Available: ${balance_info['available_balance']}")

    # CYCLE STOP CHECK (first thing, before any other logic)
    if cycle_start_balance > 0:
        drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance * 100
        print(f"\nCycle stop check: start=${cycle_start_balance} "
              f"current=${current_equity} drop={round(drop_pct, 3)}% "
              f"(limit={CYCLE_STOP_PCT}%)")
        if drop_pct >= CYCLE_STOP_PCT:
            reason = (
                f"Equity dropped {round(drop_pct, 3)}% below cycle start "
                f"${cycle_start_balance} (limit {CYCLE_STOP_PCT}%)."
            )
            _critical_exit(symbol, size, side, position_idx, reason,
                           reversal_risk, risk_signals)
            _log_cycle(symbol, "CYCLE_STOP", cycle_start_balance, current_equity,
                       round(current_equity - cycle_start_balance, 4),
                       reversal_risk=reversal_risk, risk_adjusted=(reversal_risk > 0))
            _write_cooldown()
            return
        else:
            print(f"    Within limit.")
    else:
        print("\nCycle stop check skipped (no cycle_start_balance recorded).")

    # Position summary
    margin  = (size * entry_price) / pos_lev if pos_lev > 0 else 0
    pnl_pct = (unrealized / margin * 100) if margin > 0 else 0.0
    print(f"\n{symbol} | {side} | Size: {size} | Entry: {entry_price} | Mark: {mark_price}")
    print(f"    Leverage: {pos_lev}x | Margin: ~${round(margin,2)} | PnL: {round(pnl_pct,2)}%")

    # Instrument filters
    filters   = exchange.get_instrument_info(symbol)
    min_qty   = filters["min_qty"]
    qty_step  = filters["qty_step"]
    tick_size = filters["tick_size"]

    # Open orders
    try:
        open_dca_orders, active_tp_orders = exchange.get_open_orders(symbol)
        open_dca_orders = [o for o in open_dca_orders if o.get("side") == side]
    except Exception as e:
        print(f"Could not fetch open orders: {e}")
        open_dca_orders, active_tp_orders = [], []

    # Live indicators
    print("\nComputing indicators ...")
    try:
        c15 = exchange.get_klines(symbol, "15", limit=60)
    except RuntimeError as e:
        print(f"Cannot fetch candles: {e}. Aborting to protect position.")
        return

    atr         = indicators.calc_atr(c15) or (mark_price * 0.005)
    closes      = [c["close"] for c in c15]
    rsi         = indicators.calc_rsi(closes)
    print(f"    ATR: {round(atr,4)}  RSI: {rsi}")

    # Unit sizing
    notional_per_unit = max(order_size_usd * leverage, 5.1)
    unit_qty          = exchange._round_qty(notional_per_unit / entry_price, qty_step)
    if unit_qty < min_qty:
        unit_qty = min_qty
    total_qty   = exchange._round_qty(size, qty_step)
    units_count = max(1, math.floor(total_qty / unit_qty))
    print(f"    Unit qty: {unit_qty}  |  Active units: {units_count}")

    # Dynamic risk scaling (Gridient)
    if reversal_risk > 0:
        spacing_mult = get_dynamic_spacing_multiplier(reversal_risk)
        tp_pullback  = get_tp_pullback_ratio(reversal_risk)
        print(f"\nReversal risk: {reversal_risk:.2f}  |  "
              f"Spacing mult: {spacing_mult:.2f}  |  "
              f"TP pullback: {tp_pullback:.2f}  |  "
              f"Geo ratio: {GEO_RATIO}")
        if risk_signals:
            active = {k: v for k, v in risk_signals.items() if "True" in str(v)}
            if active:
                print(f"    Signals: {active}")
    else:
        spacing_mult = 1.0
        tp_pullback  = 0.0

    # DCA GRID: cancel + re-place every cycle (geometric Gridient ATR)
    dca_budget = round(current_equity * MAX_DCA_BUDGET_PCT / 100, 2)
    print(f"\nDeploying DCA grid (budget ${dca_budget}, "
          f"{MAX_DCA_TIERS} tiers, geo ratio {GEO_RATIO}) ...")

    _replace_grid(
        symbol, side, position_idx, open_dca_orders,
        mark_price, atr,
        order_size_usd, leverage, min_qty, qty_step, tick_size,
        dca_budget, spacing_mult, tp_pullback,
    )

    # Hourly TP recalibration (standalone TP orders, from avg entry)
    now_ts       = time.time()
    tp_elapsed   = now_ts - state.get("last_tp_run", 0)
    pos_notional = total_qty * mark_price
    min_notional = TP_MIN_UNITS * notional_per_unit

    if tp_elapsed >= TP_RECALIBRATE_S and pos_notional >= min_notional:
        print(f"\nHourly TP recalibration ...")
        _recalibrate_tps(
            symbol, side, position_idx, active_tp_orders,
            total_qty, unit_qty, units_count,
            entry_price, mark_price, atr,
            order_size_usd, leverage, min_qty, qty_step, tick_size,
            spacing_mult, tp_pullback,
        )
        state["last_tp_run"] = now_ts
    elif tp_elapsed < TP_RECALIBRATE_S:
        remaining = int(TP_RECALIBRATE_S - tp_elapsed)
        print(f"\nTP recalibration in {remaining}s.")
    else:
        print(f"\nTP recalibration skipped - position below {TP_MIN_UNITS}x unit threshold.")

    _save_state(state)
    print("\nPM cycle complete.\n")


if __name__ == "__main__":
    execute_strategy()
