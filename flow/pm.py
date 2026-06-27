"""
pm.py — Algo Position Manager

Runs every 15 minutes while a position is open.
All decisions are pure Python — no AI calls.

WHAT IT DOES EACH CYCLE:
  1. Cycle stop check   — if wallet equity has dropped CYCLE_STOP_PCT% below
                          cycle_start_balance, close everything immediately.
  2. Grid audit         — decide HOLD or REPLACE_GRID based on price movement.
  3. Grid execution     — if replacing, place new DCA tiers from swing levels
                          (or ATR multiples as fallback), each with a paired TP.
  4. TP recalibration   — once per hour if position has grown beyond 1 unit,
                          replace standalone TP orders with fresh structural levels.

DECISION RULES (all algo):
  HOLD         : mark price has not moved more than GRID_REPLACE_ATR × ATR
                 from where tiers were last placed, and grid age < GRID_MAX_AGE_S
  REPLACE_GRID : moved beyond that threshold, or grid is stale
  CRITICAL_EXIT: wallet equity dropped CYCLE_STOP_PCT% below cycle start balance

DCA PLACEMENT:
  Tiers placed at nearest swing lows (LONG) or swing highs (SHORT) beyond
  DCA_MIN_DISTANCE_ATR × ATR from mark. Falls back to ATR multiples if no
  swing levels qualify. Each tier gets a paired TP at the nearest structural
  level above (LONG) or below (SHORT) the DCA entry.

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
from paths import LAST_ORDER, DECISION, PM_HISTORY, PM_STATE, CYCLE_LOG

# ── CONFIGURATION ─────────────────────────────────────────────────────────────

MAX_DCA_TIERS        = int(getattr(config, "MAX_DCA_TIERS",      3))
MAX_DCA_BUDGET_PCT   = float(getattr(config, "MAX_DCA_BUDGET_PCT", 15.0))  # % of wallet balance
CYCLE_STOP_PCT       = float(getattr(config, "CYCLE_STOP_PCT",     5.0))

DCA_MIN_DISTANCE_ATR = 0.5   # Min ATR gap between mark and first DCA tier
DCA_TIER_SPACING_ATR = 0.4   # Min ATR gap between consecutive DCA tiers
MIN_TP_PROFIT_ATR    = 0.3   # Min ATR profit distance on every DCA TP
GRID_REPLACE_ATR     = 1.0   # Replace grid if mark moved this many ATRs from last placement
GRID_MAX_AGE_S       = 4 * 3600   # Replace grid if older than this (seconds)
TP_RECALIBRATE_S     = 3600  # Hourly TP recalibration
TP_MIN_UNITS         = 2     # Skip standalone TP recalibration below this many units

# ── Dynamic risk scaling ─────────────────────────────────────────────
SPACING_FLOOR          = 0.15   # Min spacing multiplier (never fully zero)
TP_PULLBACK_RATIO_MAX  = 0.40   # Max fraction of zone→DCA distance to pull TP back


def get_dynamic_spacing_multiplier(reversal_risk):
    """1.0 = normal spacing, contracts toward SPACING_FLOOR as risk rises."""
    return max(1.0 - reversal_risk, SPACING_FLOOR)


def get_tp_pullback_ratio(reversal_risk):
    """
    0.0–1.0: fraction of distance from TP structural zone back toward
    the DCA price to pull the TP.  Higher risk → TP placed closer to
    DCA entry (smaller profit, but exits faster).
    """
    return reversal_risk * TP_PULLBACK_RATIO_MAX


# ── LOGGING ───────────────────────────────────────────────────────────────────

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


# ── STATE ─────────────────────────────────────────────────────────────────────

def _load_state():
    try:
        with open(PM_STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"last_tp_run": 0, "last_grid_price": None, "grid_placed_at": 0}


def _save_state(state):
    with open(PM_STATE, "w") as f:
        json.dump(state, f, indent=2)


# ── LOAD TRADE CONTEXT ────────────────────────────────────────────────────────

def _load_trade_context():
    """
    Load leverage, order_size_usd, and cycle_start_balance from last_order.json,
    falling back to decision.json then config defaults.
    """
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
                    print(f"    Leverage {leverage}× loaded from {os.path.basename(path)}")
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
        print(f"    ⚠️  Leverage fallback to config: {leverage}×")

    if order_size_usd is None:
        pct            = float(getattr(config, "ORDER_SIZE_PCT", 0.25))
        order_size_usd = round(100 * pct / 100, 4)
        print(f"    ⚠️  Margin fallback: ${order_size_usd}")

    if cycle_start_balance == 0.0:
        print("    ⚠️  cycle_start_balance not found — cycle stop guard disabled this run.")

    return leverage, order_size_usd, cycle_start_balance


# ── CRITICAL EXIT ─────────────────────────────────────────────────────────────

def _critical_exit(symbol, size, side, position_idx, reason,
                   reversal_risk=None, risk_signals=None):
    print(f"\n🚨  CRITICAL EXIT — {reason}")
    close_side = "Sell" if side == "Buy" else "Buy"
    try:
        exchange.cancel_all_orders(symbol)
        r = exchange.place_market_close(symbol, close_side, position_idx, size)
        print(f"    ✅  Market close sent. Code: {r.get('retCode')}")
        _log_action(symbol, "CRITICAL_EXIT", size, 0.0, reason,
                    reversal_risk, risk_signals)
    except Exception as e:
        print(f"    ❌  Market close failed: {e}")


# ── DCA PRICE BUILDERS ────────────────────────────────────────────────────────

def _build_dca_price(zone, side, mark, atr, deployed, tick_size,
                     spacing_multiplier=1.0):
    """
    Snap a zone anchor to a valid, spaced DCA price.
    Enforces: correct side of mark, min distance from mark, min spacing from prior tiers.
    spacing_multiplier: 1.0 = normal spacing, < 1.0 = tighter (higher reversal risk).
    """
    min_from_mark   = atr * DCA_MIN_DISTANCE_ATR * spacing_multiplier
    min_tier_gap    = atr * DCA_TIER_SPACING_ATR * spacing_multiplier

    if side == "Buy":          # LONG — DCA below mark
        price = min(zone, mark - min_from_mark)
        for prev in deployed:
            if price > prev - min_tier_gap:
                price = prev - min_tier_gap
    else:                      # SHORT — DCA above mark
        price = max(zone, mark + min_from_mark)
        for prev in deployed:
            if price < prev + min_tier_gap:
                price = prev + min_tier_gap

    return exchange._round_price(price, tick_size)


def _build_tp_price(tp_zone, dca_price, side, atr, tick_size,
                    spacing_multiplier=1.0, tp_pullback_ratio=0.0):
    """
    Snap a TP zone to a valid, profitable TP price.
    Enforces: correct side of dca_price, min profit distance.
    tp_pullback_ratio: 0.0 = no pullback (TP at zone), >0 = pull TP back
                       from zone toward dca_price (smaller profit, faster exit).
    """
    min_profit = atr * MIN_TP_PROFIT_ATR * spacing_multiplier

    if tp_pullback_ratio > 0:
        pull = abs(tp_zone - dca_price) * tp_pullback_ratio
        if side == "Buy":
            price = tp_zone - pull
        else:
            price = tp_zone + pull
    else:
        price = tp_zone

    # Floor: never place TP closer than min_profit from DCA price
    if side == "Buy":
        price = max(price, dca_price + min_profit)
    else:
        price = min(price, dca_price - min_profit)

    return exchange._round_price(price, tick_size)


def _dca_zones_from_structure(side, mark, atr, highs, lows,
                              spacing_multiplier=1.0):
    """
    Build DCA zone anchors from swing levels.
    LONG: use swing lows below mark as natural support zones.
    SHORT: use swing highs above mark as natural resistance zones.
    Falls back to ATR multiples if no structural levels qualify.
    spacing_multiplier: 1.0 = normal distance, < 1.0 = tighter.
    """
    min_dist = atr * DCA_MIN_DISTANCE_ATR * spacing_multiplier
    zones    = []

    if side == "Buy":
        candidates = sorted([l for l in lows if l < mark - min_dist], reverse=True)
        zones      = candidates[:MAX_DCA_TIERS]
    else:
        candidates = sorted([h for h in highs if h > mark + min_dist])
        zones      = candidates[:MAX_DCA_TIERS]

    # Fill remaining tiers with ATR multiples if structural levels ran out
    multipliers = [0.5, 1.0, 1.5, 2.0]
    i = 0
    while len(zones) < MAX_DCA_TIERS and i < len(multipliers):
        m = multipliers[i]
        fallback = mark - atr * (DCA_MIN_DISTANCE_ATR + m) if side == "Buy" \
                   else mark + atr * (DCA_MIN_DISTANCE_ATR + m)
        # Don't duplicate a level that's already close to an existing zone
        if not any(abs(fallback - z) < atr * 0.3 for z in zones):
            zones.append(fallback)
        i += 1

    return zones[:MAX_DCA_TIERS]


def _tp_zones_from_structure(dca_prices, side, atr, highs, lows,
                              spacing_multiplier=1.0):
    """
    For each DCA price, find the nearest structural TP target.
    LONG: nearest swing high above the DCA price.
    SHORT: nearest swing low below the DCA price.
    Falls back to MIN_TP_PROFIT_ATR × ATR above/below if no level qualifies.
    spacing_multiplier: 1.0 = normal profit target, < 1.0 = tighter.
    """
    tp_zones = []
    for dca in dca_prices:
        min_profit = atr * MIN_TP_PROFIT_ATR * spacing_multiplier
        if side == "Buy":
            candidates = [h for h in highs if h > dca + min_profit]
            tp = min(candidates) if candidates else dca + atr * 0.5
        else:
            candidates = [l for l in lows if l < dca - min_profit]
            tp = max(candidates) if candidates else dca - atr * 0.5
        tp_zones.append(tp)
    return tp_zones


# ── GRID EXECUTION ────────────────────────────────────────────────────────────

def _replace_grid(symbol, side, position_idx, open_dca_orders,
                  mark, atr, highs, lows,
                  order_size_usd, leverage, min_qty, qty_step, tick_size,
                  dca_budget, spacing_multiplier=1.0, tp_pullback_ratio=0.0):
    """Cancel existing DCA orders and deploy fresh tiers from structural zones."""
    print("🔄  Replacing DCA rescue grid …")

    for o in open_dca_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as e:
            print(f"    ⚠️  Could not cancel order {o.get('orderId')}: {e}")

    dca_zone_anchors = _dca_zones_from_structure(side, mark, atr, highs, lows,
                                                  spacing_multiplier)

    deployed_prices = []
    deployed_orders = []
    total_deployed  = 0.0

    for i, zone in enumerate(dca_zone_anchors):
        if total_deployed + order_size_usd > dca_budget:
            print(f"    ⛔  DCA budget cap ${round(dca_budget,2)} reached at tier {i+1}.")
            break

        dca_price = _build_dca_price(zone, side, mark, atr, deployed_prices, tick_size,
                                     spacing_multiplier)

        # TP for this tier
        tp_zone = _tp_zones_from_structure([dca_price], side, atr, highs, lows,
                                           spacing_multiplier)[0]
        tp_price = _build_tp_price(tp_zone, dca_price, side, atr, tick_size,
                                   spacing_multiplier, tp_pullback_ratio)

        # Sizing
        notional = max(order_size_usd * leverage, 5.1)
        dca_qty  = exchange._round_qty(notional / dca_price, qty_step)
        if dca_qty < min_qty:
            dca_qty = min_qty
        if dca_qty * dca_price < 5.0:
            steps   = math.ceil(5.1 / dca_price / qty_step)
            dca_qty = round(steps * qty_step, len(str(qty_step).split(".")[-1]))

        src = "swing" if i < len(dca_zone_anchors) else "ATR fallback"
        print(f"    [Tier {i+1}] {dca_qty} @ {dca_price}  TP:{tp_price}  "
              f"(anchor:{round(zone,4)}, {src})")

        try:
            r = exchange.place_dca_order(symbol, side, position_idx,
                                         dca_price, tp_price, dca_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                deployed_prices.append(dca_price)
                deployed_orders.append({"qty": dca_qty, "entry_price": dca_price})
                total_deployed += order_size_usd
                _log_action(symbol, f"DCA_TIER_{i+1}", dca_qty, dca_price,
                            f"anchor {round(zone,4)} → {dca_price} | TP {tp_price}")
            else:
                print(f"    ⚠️  Rejected tier {i+1}: {r.get('retMsg')}")
        except Exception as e:
            print(f"    ❌  Tier {i+1} placement failed: {e}")

    return deployed_orders


# ── TP RECALIBRATION ──────────────────────────────────────────────────────────

def _recalibrate_tps(symbol, side, position_idx, active_tp_orders,
                     total_qty, unit_qty, units_count,
                     entry_price, mark, atr, highs, lows,
                     order_size_usd, leverage, min_qty, qty_step, tick_size,
                     spacing_multiplier=1.0, tp_pullback_ratio=0.0):
    """
    Replace standalone TP orders with fresh structural levels.
    Algo decision: replace if mark has moved more than 0.5× ATR since last TP run,
    otherwise hold.
    """
    tp_close_side = "Sell" if side == "Buy" else "Buy"

    # Only manage standalone reduce-only TPs
    standalone_tps = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side and
           str(o.get("reduceOnly", "")).lower() == "true"
    ]

    if not standalone_tps:
        print("    No standalone TP orders to recalibrate.")
        return

    print(f"    Replacing {len(standalone_tps)} standalone TP order(s) …")
    for o in standalone_tps:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as e:
            print(f"    ⚠️  Could not cancel TP {o.get('orderId')}: {e}")

    # Build TP prices: one per filled unit, staggered structurally
    notional     = max(order_size_usd * leverage, 5.1)
    qty_decimals = len(str(qty_step).split(".")[-1])
    allocated    = 0.0
    min_profit   = atr * MIN_TP_PROFIT_ATR * spacing_multiplier
    step_offset  = atr * 0.6 * spacing_multiplier

    tp_orders = []
    for idx in range(units_count):
        # Structural TP for this layer
        base = max(entry_price, mark) if side == "Buy" else min(entry_price, mark)
        if side == "Buy":
            cands = [h for h in highs if h > base + min_profit + step_offset * idx]
            raw_tp = min(cands) if cands else base + min_profit + step_offset * idx
        else:
            cands = [l for l in lows if l < base - min_profit - step_offset * idx]
            raw_tp = max(cands) if cands else base - min_profit - step_offset * idx

        # Apply dynamic TP pullback when risk is elevated
        if tp_pullback_ratio > 0:
            if side == "Buy":
                raw_tp = raw_tp - abs(raw_tp - base) * tp_pullback_ratio
            else:
                raw_tp = raw_tp + abs(raw_tp - base) * tp_pullback_ratio

        tp_price = exchange._round_price(raw_tp, tick_size)

        # Direction guard
        if side == "Buy"  and tp_price <= mark:
            tp_price = exchange._round_price(mark + min_profit * (idx + 1), tick_size)
        elif side == "Sell" and tp_price >= mark:
            tp_price = exchange._round_price(mark - min_profit * (idx + 1), tick_size)

        # Qty
        if idx == units_count - 1:
            qty = round(total_qty - allocated, qty_decimals)
        else:
            qty = exchange._round_qty(notional / tp_price, qty_step)
        if qty < min_qty:
            qty = min_qty

        tp_orders.append({"qty": qty, "price": tp_price})
        allocated = round(allocated + qty, qty_decimals)

    # Sort and deduplicate
    tp_orders.sort(key=lambda x: x["price"], reverse=(side == "Sell"))
    seen = {}
    for item in tp_orders:
        p = item["price"]
        if p in seen:
            seen[p] += 1
            bump = atr * 0.15 * seen[p]
            item["price"] = exchange._round_price(
                p + bump if side == "Buy" else p - bump, tick_size
            )
        else:
            seen[p] = 0

    for idx, item in enumerate(tp_orders):
        qty   = exchange._round_qty(item["qty"], qty_step)
        price = item["price"]
        if qty < min_qty:
            qty = min_qty
        try:
            r = exchange.place_tp_order(symbol, tp_close_side, position_idx, price, qty, qty_step)
            time.sleep(0.1)
            status = "✅" if r.get("retCode") == 0 else f"⚠️  {r.get('retMsg')}"
            print(f"    [TP {idx+1}] {qty} @ {price}  {status}")
            if r.get("retCode") == 0:
                _log_action(symbol, f"TP_RECAL_{idx+1}", qty, price, "hourly recalibration")
        except Exception as e:
            print(f"    ❌  TP {idx+1} failed: {e}")


# ── MAIN ──────────────────────────────────────────────────────────────────────

def execute_strategy(reversal_risk=0.0, risk_signals=None):
    print("\n" + "─" * 50)
    print("  📊  Position Manager")
    print("─" * 50)

    if not getattr(config, "BYBIT_API_KEY", None):
        print("❌  Bybit credentials missing in config.py.")
        return

    # ── Load trade context ────────────────────────────────────────────────────
    print("📂  Loading trade context …")
    leverage, order_size_usd, cycle_start_balance = _load_trade_context()

    # ── PM state ──────────────────────────────────────────────────────────────
    state = _load_state()

    # ── Active positions ──────────────────────────────────────────────────────
    print("\n📡  Fetching active positions …")
    try:
        positions = exchange.get_positions()
    except Exception as e:
        print(f"❌  Exchange handshake failed: {e}")
        return

    if not positions:
        print("🟢  No active positions. PM dormant.")

        # ── Detect clean cycle end (TP hit) ───────────────────────────────────
        if cycle_start_balance > 0:
            try:
                balance_info = exchange.get_wallet_balance_usdt()
                current_equity = balance_info["total_wallet_balance"]
                pnl = round(current_equity - cycle_start_balance, 4)
                outcome = "TP_HIT" if pnl >= 0 else "CLOSED_LOSS"
                print(f"    Cycle ended. Start: ${cycle_start_balance} → "
                      f"Now: ${current_equity} | PnL: ${pnl}")
                _log_cycle("UNKNOWN", outcome, cycle_start_balance, current_equity, pnl,
                           reversal_risk=reversal_risk, risk_adjusted=(reversal_risk > 0))
            except Exception:
                pass
        return

    if len(positions) > 1:
        extras = [p.get("symbol", "?") for p in positions[1:]]
        print(f"⚠️  {len(extras)} additional position(s) not managed this cycle: {extras}")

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
        print("⚠️  Invalid entry price (0). Aborting to protect collateral.")
        return

    # ── Wallet balance ────────────────────────────────────────────────────────
    print("📡  Fetching wallet balance …")
    balance_info   = exchange.get_wallet_balance_usdt()
    current_equity = balance_info["total_wallet_balance"]
    print(f"    Equity: ${current_equity}  |  Available: ${balance_info['available_balance']}")

    # ── CYCLE STOP CHECK (first thing, before any other logic) ────────────────
    if cycle_start_balance > 0:
        drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance * 100
        print(f"\n🛡️   Cycle stop check: start=${cycle_start_balance} "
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
            return
        else:
            print(f"    ✅  Within limit.")
    else:
        print("\n⚠️   Cycle stop check skipped (no cycle_start_balance recorded).")

    # ── Position summary ──────────────────────────────────────────────────────
    margin  = (size * entry_price) / pos_lev if pos_lev > 0 else 0
    pnl_pct = (unrealized / margin * 100) if margin > 0 else 0.0
    print(f"\n⚡  {symbol} | {side} | Size: {size} | Entry: {entry_price} | Mark: {mark_price}")
    print(f"    Leverage: {pos_lev}× | Margin: ~${round(margin,2)} | PnL: {round(pnl_pct,2)}%")

    # ── Instrument filters ────────────────────────────────────────────────────
    filters   = exchange.get_instrument_info(symbol)
    min_qty   = filters["min_qty"]
    qty_step  = filters["qty_step"]
    tick_size = filters["tick_size"]

    # ── Open orders ───────────────────────────────────────────────────────────
    try:
        open_dca_orders, active_tp_orders = exchange.get_open_orders(symbol)
        open_dca_orders = [o for o in open_dca_orders if o.get("side") == side]
    except Exception as e:
        print(f"⚠️  Could not fetch open orders: {e}")
        open_dca_orders, active_tp_orders = [], []

    # ── Live indicators ───────────────────────────────────────────────────────
    print("\n⚙️   Computing indicators …")
    try:
        c15 = exchange.get_klines(symbol, "15", limit=60)
    except RuntimeError as e:
        print(f"❌  Cannot fetch candles: {e}. Aborting to protect position.")
        return

    atr         = indicators.calc_atr(c15) or (mark_price * 0.005)
    closes      = [c["close"] for c in c15]
    rsi         = indicators.calc_rsi(closes)
    highs, lows = indicators.swing_levels(c15)
    print(f"    ATR: {round(atr,4)}  RSI: {rsi}  "
          f"Swing highs: {len(highs)}  Swing lows: {len(lows)}")

    # ── Unit sizing ───────────────────────────────────────────────────────────
    notional_per_unit = max(order_size_usd * leverage, 5.1)
    unit_qty          = exchange._round_qty(notional_per_unit / entry_price, qty_step)
    if unit_qty < min_qty:
        unit_qty = min_qty
    total_qty   = exchange._round_qty(size, qty_step)
    units_count = max(1, math.floor(total_qty / unit_qty))
    print(f"    Unit qty: {unit_qty}  |  Active units: {units_count}")

    # ── Dynamic risk scaling ────────────────────────────────────────────────
    if reversal_risk > 0:
        spacing_mult = get_dynamic_spacing_multiplier(reversal_risk)
        tp_pullback  = get_tp_pullback_ratio(reversal_risk)
        print(f"\n🔴  Reversal risk: {reversal_risk:.2f}  |  "
              f"Spacing mult: {spacing_mult:.2f}  |  "
              f"TP pullback: {tp_pullback:.2f}")
        if risk_signals:
            active = {k: v for k, v in risk_signals.items() if "True" in str(v)}
            if active:
                print(f"    Signals: {active}")
    else:
        spacing_mult = 1.0
        tp_pullback  = 0.0

    # ── Grid audit: HOLD or REPLACE? ──────────────────────────────────────────
    last_grid_price = state.get("last_grid_price") or entry_price
    grid_age        = time.time() - state.get("grid_placed_at", 0)
    price_moved     = abs(mark_price - last_grid_price)
    moved_atrs      = price_moved / atr if atr > 0 else 0

    print(f"\n🔍  Grid audit: mark moved {round(moved_atrs, 2)}× ATR from last placement "
          f"(threshold {GRID_REPLACE_ATR}×) | grid age {round(grid_age/3600, 1)}h "
          f"(max {GRID_MAX_AGE_S/3600:.0f}h)")

    should_replace = (
        moved_atrs >= GRID_REPLACE_ATR or
        grid_age   >= GRID_MAX_AGE_S   or
        len(open_dca_orders) == 0
    )

    if should_replace:
        reason = (
            f"moved {round(moved_atrs,2)}× ATR" if moved_atrs >= GRID_REPLACE_ATR else
            f"grid age {round(grid_age/3600,1)}h" if grid_age >= GRID_MAX_AGE_S else
            "no open DCA orders"
        )
        print(f"    → REPLACE_GRID ({reason})")
        dca_budget = round(current_equity * MAX_DCA_BUDGET_PCT / 100, 2)
        print(f"    DCA budget: ${dca_budget} ({MAX_DCA_BUDGET_PCT}% of ${current_equity})")
        _replace_grid(
            symbol, side, position_idx, open_dca_orders,
            mark_price, atr, highs, lows,
            order_size_usd, leverage, min_qty, qty_step, tick_size,
            dca_budget, spacing_mult, tp_pullback,
        )
        state["last_grid_price"] = mark_price
        state["grid_placed_at"]  = time.time()
    else:
        print(f"    → HOLD (within ATR threshold and grid fresh)")

    # ── Hourly TP recalibration ───────────────────────────────────────────────
    now_ts      = time.time()
    tp_elapsed  = now_ts - state.get("last_tp_run", 0)
    pos_notional = total_qty * mark_price
    min_notional = TP_MIN_UNITS * notional_per_unit

    if tp_elapsed >= TP_RECALIBRATE_S and pos_notional >= min_notional:
        print(f"\n⏰  Hourly TP recalibration …")
        _recalibrate_tps(
            symbol, side, position_idx, active_tp_orders,
            total_qty, unit_qty, units_count,
            entry_price, mark_price, atr, highs, lows,
            order_size_usd, leverage, min_qty, qty_step, tick_size,
            spacing_mult, tp_pullback,
        )
        state["last_tp_run"] = now_ts
    elif tp_elapsed < TP_RECALIBRATE_S:
        remaining = int(TP_RECALIBRATE_S - tp_elapsed)
        print(f"\n⏸️   TP recalibration in {remaining}s.")
    else:
        print(f"\n⏸️   TP recalibration skipped — position below {TP_MIN_UNITS}× unit threshold.")

    _save_state(state)
    print("\n✅  PM cycle complete.\n")


if __name__ == "__main__":
    execute_strategy()
