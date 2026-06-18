"""
pm.py — Self-Correcting Autonomous Risk Engine (Position Grid Manager)

Continuously audits active positions and wallet balances on Bybit, consults Gemini for
real-time risk evaluations, and dynamically manages a matched safety DCA entry ladder
with natively attached partial TP limits.

TP Management Policy:
- DCA limit orders are placed with embedded partial TPs — always.
- Standalone reduceOnly close orders: only created if the active position has NO existing
  reduceOnly coverage on the correct close side. If any coverage exists, it is left
  completely untouched. New standalone TPs are only placed to fill a gap (uncovered qty).

All order placement is delegated to core/exchange.py.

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
from core.gemini import ask_gemini_structured
from paths import LAST_ORDER, GEMINI_DECISION, PM_HISTORY

# ── CONFIGURATION & LIMITS ────────────────────────────────────────────────────

MAX_DCA_TIERS           = 3     # Maximum number of scaling safety levels allowed
DCA_MIN_DISTANCE_ATR    = 0.5   # Minimum ATR multiples between mark price and DCA entry
MAX_TOTAL_ALLOCATION_USD = 25.0  # Absolute guardrail to prevent runaway exposure


# ── LOGGING ───────────────────────────────────────────────────────────────────

def log_risk_action(symbol, action, size, price, reason):
    """Appends risk adjustment records to the position history CSV."""
    write_header = not os.path.exists(PM_HISTORY) or os.path.getsize(PM_HISTORY) == 0
    with open(PM_HISTORY, "a", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["timestamp", "symbol", "action", "size", "execution_price", "reason"])
        writer.writerow([datetime.now(timezone.utc).isoformat(), symbol, action, size, price, reason])


# ── LEVERAGE LOADING ──────────────────────────────────────────────────────────

def load_trade_leverage(config_leverage):
    """Derives the leverage that was ACTUALLY used to open the initial position."""
    original_leverage = None
    for artifact, key in [(LAST_ORDER, "leverage"), (GEMINI_DECISION, "leverage")]:
        try:
            with open(artifact) as f:
                data = json.load(f)
                val = data.get(key)
                if val and int(float(val)) > 0:
                    original_leverage = int(float(val))
                    print(f"📂 Trade leverage loaded from {artifact}: {original_leverage}x")
                    break
        except (FileNotFoundError, Exception):
            pass
    if original_leverage is None and config_leverage:
        original_leverage = int(config_leverage)
        print(f"📂 Trade leverage fallback to config.LEVERAGE: {original_leverage}x")
    return original_leverage


# ── GEMINI CONSULTATIONS ──────────────────────────────────────────────────────

def consult_gemini_grid(symbol, side, total_active_qty, unit_qty, active_units_count,
                        entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
                        open_dca_orders, atr_15m, rsi_15m, highs, lows, bid_ratio,
                        balance_info, order_size_usd):
    """Tactical consultation with Gemini Autonomous Grid Engine."""
    prompt = f"""You are a hyper-focused high-frequency scalping risk manager responsible for grid calibration on an active leveraged position.

Our priority is fast turnover (seconds to minutes): tight DCA safety nets, quick re-entry at structural demand/supply, and embedded per-tier exits that lock small profits before structure deteriorates.

PORTFOLIO DETAILS:
- Total Wallet Balance: {balance_info['total_wallet_balance']} USDT
- Available Trading Balance: {balance_info['available_balance']} USDT
- Target Margin per DCA Tier: {order_size_usd} USDT

ACTIVE POSITION STATE:
- Symbol: {symbol}
- Direction: {"LONG (Buy)" if side == "Buy" else "SHORT (Sell)"}
- Combined Active Position Size: {total_active_qty} units
- Single Layer Size: {unit_qty} units (= {order_size_usd} margin at {original_leverage}x)
- Total Active Filled Layers: {active_units_count} layers
- Average Entry Price: {entry_price}
- Current Mark Price: {mark_price}
- Leverage: {original_leverage}x
- Unrealized PnL: {unrealized_pnl} USDT ({pnl_pct:.2f}% on margin)
- Existing open DCA safety orders: {len(open_dca_orders)} tiers

MARKET CONTEXT:
- 15m ATR: {atr_15m} ({(atr_15m/mark_price)*100:.3f}% of price) — your volatility ruler
- 15m RSI: {rsi_15m}
- Recent Swing Highs (resistance): {highs}
- Recent Swing Lows (support): {lows}
- Orderbook Bid/Ask Depth Ratio: {bid_ratio:.2f} (>0.5 = bid-heavy, <0.5 = ask-heavy)

YOUR TASK — DCA GRID CALIBRATION:
Decide whether the current safety grid needs replacing, and if so, propose up to {MAX_DCA_TIERS} new DCA limit entry tiers.

Decision logic to apply:
- HOLD: Grid is appropriately placed relative to current structure. No recalibration needed.
- REPLACE_GRID: Grid is stale, misaligned with current structure, or price has moved enough that existing levels are no longer meaningful safety nets. Propose fresh tiers.
- CRITICAL_EXIT: Position is in acute danger (approaching liquidation, catastrophic structure break, runaway adverse move). Close immediately via market order.

For each DCA tier you propose:
- "entry_price": Place below current demand zones for LONG, above resistance for SHORT. Space tiers {DCA_MIN_DISTANCE_ATR}x–1.2x ATR apart. Do not cluster — each tier must serve a distinct structural purpose.
- "paired_tp": The exit price for that specific tier if it fills. Target the nearest credible structural resistance (LONG) or support (SHORT) above/below entry. This should be a realistic micro-scalp exit — where price is structurally likely to stall — not an arbitrary offset.

Return:
- "action": one of ["HOLD", "REPLACE_GRID", "CRITICAL_EXIT"]
- "dca_tiers": array of up to {MAX_DCA_TIERS} objects with "entry_price" and "paired_tp"
- "reason": technically grounded explanation — cite the specific ATR context, RSI state, swing levels, and orderbook imbalance that drove your decision. Be specific, not generic.
"""

    system_instruction = "You are a self-correcting autonomous scalping risk engine. Your primary goals are: preserving capital with quick entries/profitable exits, deploying tight safety grids to exploit volatility, and executing fast, realistic take-profits."

    schema = {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["HOLD", "REPLACE_GRID", "CRITICAL_EXIT"]},
            "dca_tiers": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "entry_price": {"type": "NUMBER"},
                        "paired_tp":   {"type": "NUMBER"},
                    },
                    "required": ["entry_price", "paired_tp"],
                },
            },
            "reason": {"type": "STRING"},
        },
        "required": ["action", "dca_tiers", "reason"],
    }

    print("🧠 Consulting Gemini Autonomous Grid Engine for strategic decisions...")
    try:
        decision = ask_gemini_structured(prompt, system=system_instruction, schema=schema)
    except Exception as e:
        print(f"⚠️ Grid Decision Engine error: {e}. Defaulting to HOLD position.")
        decision = {
            "action":    "HOLD",
            "dca_tiers": [],
            "reason":    f"Fallback to HOLD due to engine communication failure: {str(e)}",
        }
    return decision


def consult_gemini_tp(symbol, side, total_active_qty, unit_qty, active_units_count,
                      entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
                      atr_15m, rsi_15m, highs, lows, bid_ratio, order_size_usd):
    """Consults Gemini for standalone TP exit targets."""
    tp_prompt = f"""You are a precise scalping exit strategist. An active leveraged position has no close orders protecting it and needs standalone take-profit limit orders placed now.

POSITION:
- Symbol: {symbol}
- Direction: {"LONG (Buy)" if side == "Buy" else "SHORT (Sell)"}
- Total Position Size: {total_active_qty} units
- Layer Unit Size: {unit_qty} units (= {order_size_usd} margin at {original_leverage}x)
- Number of Active Layers: {active_units_count}
- Average Entry Price: {entry_price}
- Current Mark Price: {mark_price}
- Leverage: {original_leverage}x
- Unrealized PnL: {unrealized_pnl} USDT ({pnl_pct:.2f}% on margin)

MARKET CONTEXT:
- 15m ATR: {atr_15m} ({(atr_15m/mark_price)*100:.3f}% of price)
- 15m RSI: {rsi_15m}
- Recent Swing Highs (resistance): {highs}
- Recent Swing Lows (support): {lows}
- Orderbook Bid/Ask Depth Ratio: {bid_ratio:.2f}

YOUR TASK:
Place {active_units_count} independent take-profit exit prices — one per active layer — as reduceOnly orders to close this position in layers.

Rules:
- Each TP must be on the profitable side of the current mark price: above mark for LONG, below mark for SHORT.
- Price each TP at a structurally meaningful level: nearest local resistance cluster for LONG, nearest support for SHORT. Use the swing highs/lows and ATR context — do not just add a fixed offset.
- Stagger the targets so each layer exits at a progressively better price (ascending staircase for LONG, descending for SHORT). Layers deeper in profit can target further structure.
- Do not cluster all exits at the same price. Each level must be distinct and serve an independent structural purpose.
- If the position is in drawdown and a minor bounce is structurally capped, it is acceptable to set early layers near breakeven or at a small loss to reduce exposure.

Return exactly {active_units_count} target prices in the "tp_targets" array, ordered from nearest to furthest from current mark price.
"""

    tp_system = "You are a surgical scalping exit engine. Your only job is pricing independent layer exits at structurally sound levels. Be precise, be realistic, and account for current momentum and market structure."

    tp_schema = {
        "type": "OBJECT",
        "properties": {
            "tp_targets": {"type": "ARRAY", "items": {"type": "NUMBER"}},
            "reason":     {"type": "STRING"},
        },
        "required": ["tp_targets", "reason"],
    }

    try:
        result = ask_gemini_structured(tp_prompt, system=tp_system, schema=tp_schema)
        print(f"   🧠 Gemini TP targets: {result.get('tp_targets', [])}")
        print(f"   Reason: {result.get('reason', '')}")
        return result
    except Exception as e:
        print(f"⚠️ TP Gemini call failed: {e}. Building fallback targets from ATR structure.")
        return {"tp_targets": [], "reason": f"Fallback due to Gemini failure: {str(e)}"}


# ── RISK ACTIONS ──────────────────────────────────────────────────────────────

def execute_critical_exit(symbol, size, side, position_idx, reason):
    """Executes a critical emergency close via market order."""
    print("🚨 EMERGENCY SYSTEM CUT-OFF TRIGGERED! Closing position via Market Order.")
    close_side = "Sell" if side == "Buy" else "Buy"
    try:
        exchange.cancel_all_orders(symbol)
        r = exchange.place_market_close(symbol, close_side, position_idx, size)
        print(f"✅ Position closed successfully. Exchange Code: {r.get('retCode')}")
        log_risk_action(symbol, "CRITICAL_EXIT", size, r.get("result", {}).get("price", 0.0), reason)
    except Exception as ex:
        print(f"❌ Emergency close rejected: {ex}")


def execute_replace_grid(symbol, side, position_idx, open_dca_orders, dca_tiers,
                         order_size_usd, original_leverage, mark_price, atr_15m,
                         min_qty, qty_step, tick_size):
    """Purges the old safety grid and deploys the new calibrated DCA layers."""
    print("🔄 Recalibrating safety DCA layers...")

    # Purge legacy DCA orders
    for o in open_dca_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as ex:
            print(f"⚠️ Failed to purge old DCA order: {ex}")

    deployed_dca_orders  = []
    total_deployed_usd   = 0.0

    for i, tier in enumerate(dca_tiers[:MAX_DCA_TIERS]):
        if total_deployed_usd + order_size_usd > MAX_TOTAL_ALLOCATION_USD:
            print(f"   ⛔ Allocation cap ${MAX_TOTAL_ALLOCATION_USD} reached. Skipping tier {i+1} and beyond.")
            break

        raw_entry = float(tier["entry_price"])
        raw_tp    = float(tier["paired_tp"])

        dca_price = exchange._round_price(raw_entry, tick_size)
        tp_price  = exchange._round_price(raw_tp, tick_size)

        # Hard directional check
        if side == "Buy" and dca_price >= mark_price:
            print(f"   ⛔ Tier {i+1} DCA price {dca_price} >= mark {mark_price} for LONG. Skipping.")
            continue
        if side == "Sell" and dca_price <= mark_price:
            print(f"   ⛔ Tier {i+1} DCA price {dca_price} <= mark {mark_price} for SHORT. Skipping.")
            continue

        # Safety distance check
        atr_offset = (atr_15m * DCA_MIN_DISTANCE_ATR) if atr_15m else (mark_price * 0.005)
        if side == "Buy" and dca_price > (mark_price - atr_offset):
            dca_price = exchange._round_price(mark_price - atr_offset, tick_size)
        elif side == "Sell" and dca_price < (mark_price + atr_offset):
            dca_price = exchange._round_price(mark_price + atr_offset, tick_size)

        # Sizing
        position_size_usd = order_size_usd * original_leverage
        if position_size_usd < 5.0:
            position_size_usd = 5.1

        dca_qty = exchange._round_qty(position_size_usd / dca_price, qty_step)
        if dca_qty < min_qty:
            dca_qty = min_qty
        if dca_qty * dca_price < 5.0:
            dca_qty = exchange._round_qty(5.1 / dca_price, qty_step)
            if dca_qty < min_qty:
                dca_qty = min_qty

        print(f"   [Tier {i+1}] Deploying DCA limit + TP ({exchange.TP_ORDER_TYPE}): "
              f"{dca_qty} units at {dca_price} (TP: {tp_price}) "
              f"[Val: ${round(dca_qty * dca_price, 2)}]...")
        try:
            r = exchange.place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                deployed_dca_orders.append({"qty": dca_qty, "entry_price": dca_price})
                total_deployed_usd += order_size_usd
                log_risk_action(symbol, f"DCA_TIER_{i+1}", dca_qty, dca_price,
                                f"Deployed with {exchange.TP_ORDER_TYPE} TP at {tp_price}")
            else:
                print(f"   ⚠️ Exchange rejected Tier {i+1}: {r.get('retMsg')} (Code: {r.get('retCode')})")
        except Exception as ex:
            print(f"   ❌ Failed to deploy DCA safety tier {i+1}: {ex}")

    return deployed_dca_orders


def audit_and_deploy_tp(symbol, side, position_idx, active_tp_orders, total_active_qty,
                        unit_qty, active_units_count, entry_price, mark_price,
                        original_leverage, unrealized_pnl, pnl_pct, atr_15m, rsi_15m,
                        highs, lows, bid_ratio, order_size_usd, min_qty, qty_step, tick_size):
    """Audits standalone TP coverage and deploys exit targets if missing."""
    print("\n📋 Auditing standalone TP coverage for active position...")

    tp_close_side = "Sell" if side == "Buy" else "Buy"

    # Filter reduceOnly orders on the correct closing side
    directional_tp_orders = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side and
           (o.get("reduceOnly") == True or str(o.get("reduceOnly", "")).lower() == "true")
    ]

    covered_tp_qty = exchange._round_qty(
        sum(float(o.get("qty", 0.0)) for o in directional_tp_orders), qty_step
    )

    if covered_tp_qty > 0:
        print(f"✅ Existing TP coverage detected: {covered_tp_qty} units across "
              f"{len(directional_tp_orders)} order(s). Leaving untouched.")
        return

    print(f"⚠️  No standalone TP coverage found for {side} position "
          f"({total_active_qty} units). Consulting Gemini for exit targets...")

    tp_decision    = consult_gemini_tp(symbol, side, total_active_qty, unit_qty,
                                       active_units_count, entry_price, mark_price,
                                       original_leverage, unrealized_pnl, pnl_pct,
                                       atr_15m, rsi_15m, highs, lows, bid_ratio, order_size_usd)
    raw_tp_targets = tp_decision.get("tp_targets", [])
    tp_reason      = tp_decision.get("reason", "")

    # Build TP grid
    qty_step_int_factor    = round(1 / qty_step)
    total_active_units_int = round(total_active_qty * qty_step_int_factor)
    unit_qty_int           = round(unit_qty * qty_step_int_factor)
    allocated_units_int    = 0
    profit_spacing         = (atr_15m * 0.6) if atr_15m else (entry_price * 0.003)

    tp_grid = []
    for layer_idx in range(active_units_count):
        if layer_idx == active_units_count - 1:
            layer_units_int = total_active_units_int - allocated_units_int
        else:
            layer_units_int = unit_qty_int

        layer_qty = round(layer_units_int / qty_step_int_factor,
                          len(str(qty_step).split(".")[-1]))

        if layer_qty < min_qty:
            print(f"   ⚠️ Layer {layer_idx+1}: computed qty {layer_qty} < min_qty {min_qty}. Skipping.")
            continue

        p_price = 0.0
        if layer_idx < len(raw_tp_targets):
            candidate = exchange._round_price(float(raw_tp_targets[layer_idx]), tick_size)
            if side == "Buy" and candidate > mark_price:
                p_price = candidate
            elif side == "Sell" and candidate < mark_price:
                p_price = candidate
            else:
                print(f"   ⚠️ Layer {layer_idx+1}: Gemini TP {candidate} wrong side of mark {mark_price}. Using fallback.")

        # ATR-based fallback if Gemini target invalid or missing
        if p_price <= 0.0:
            scaling_multiplier = 1.0 + (layer_idx * 0.5)
            if side == "Buy":
                p_price = exchange._round_price(entry_price + (profit_spacing * scaling_multiplier), tick_size)
                if p_price <= mark_price:
                    p_price = exchange._round_price(
                        mark_price + (atr_15m * 0.3 if atr_15m else mark_price * 0.001) * (layer_idx + 1), tick_size
                    )
            else:
                p_price = exchange._round_price(entry_price - (profit_spacing * scaling_multiplier), tick_size)
                if p_price >= mark_price:
                    p_price = exchange._round_price(
                        mark_price - (atr_15m * 0.3 if atr_15m else mark_price * 0.001) * (layer_idx + 1), tick_size
                    )

        tp_grid.append({"qty": layer_qty, "tp_price": p_price})
        allocated_units_int += layer_units_int

    # Staircase de-duplication
    print("🪜 Spreading TP targets into granular staircase...")
    seen_prices = {}
    for idx, tp_item in enumerate(tp_grid):
        raw_price = tp_item["tp_price"]
        if raw_price in seen_prices:
            seen_prices[raw_price] += 1
            step_offset = (atr_15m * 0.1) if atr_15m else (raw_price * 0.0008)
            adjusted = raw_price + (seen_prices[raw_price] * step_offset) if side == "Buy" \
                       else raw_price - (seen_prices[raw_price] * step_offset)
            tp_grid[idx]["tp_price"] = exchange._round_price(adjusted, tick_size)
        else:
            seen_prices[raw_price] = 0

    # Sort: ascending for LONG, descending for SHORT
    tp_grid.sort(key=lambda x: x["tp_price"], reverse=(side == "Sell"))

    # Deploy standalone TP orders
    print(f"🔄 Deploying {len(tp_grid)} standalone TP close orders "
          f"({tp_close_side}, reduceOnly, {exchange.TP_ORDER_TYPE})...")
    for idx, tp_item in enumerate(tp_grid):
        p_qty   = exchange._round_qty(tp_item["qty"], qty_step)
        p_price = exchange._round_price(tp_item["tp_price"], tick_size)
        if p_qty < min_qty:
            p_qty = min_qty

        print(f"   [TP Layer {idx+1}] Placing: {p_qty} units at {p_price} (reduceOnly=True)...")
        try:
            r = exchange.place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                print(f"      ✅ [TP Layer {idx+1}] Placed at {p_price}!")
                log_risk_action(symbol, f"STANDALONE_TP_{idx+1}", p_qty, p_price,
                                f"Gap-fill {exchange.TP_ORDER_TYPE} TP. {tp_reason}")
            else:
                print(f"      ⚠️ [TP Layer {idx+1}] Rejected: {r.get('retMsg')} (Code: {r.get('retCode')})")
        except Exception as ex:
            print(f"      ❌ Failed to place TP order {idx+1}: {ex}")


# ── MAIN ──────────────────────────────────────────────────────────────────────

def execute_strategy():
    order_size_usd  = getattr(config, "ORDER_SIZE_USD", getattr(config, "MARGIN_SIZE_USD", 1.0))
    config_leverage = getattr(config, "LEVERAGE", None)

    if not getattr(config, "BYBIT_API_KEY", None) or not getattr(config, "BYBIT_API_SECRET", None):
        print("❌ Bybit credentials missing. Update config.py first.")
        return

    original_leverage = load_trade_leverage(config_leverage)

    # ── Fetch active positions ────────────────────────────────────────────────
    print("📡 Auditing active positions on exchange...")
    try:
        positions_list = exchange.get_positions()
    except Exception as e:
        print(f"❌ Handshake failed: {e}")
        return

    if not positions_list:
        print("🟢 No active positions found. Position Manager is dormant. Exiting.")
        return

    if len(positions_list) > 1:
        unmanaged = [p.get("symbol", "?") for p in positions_list[1:]]
        print(f"⚠️  {len(unmanaged)} additional position(s) found but NOT managed this cycle: {unmanaged}")
        print(f"   Re-run pm.py after this cycle to manage remaining positions.")

    pos          = positions_list[0]
    symbol       = pos.get("symbol")
    side         = pos.get("side")
    size         = float(pos.get("size", 0.0))
    entry_price  = float(pos.get("avgPrice") or pos.get("entryPrice") or 0.0)
    mark_price   = float(pos.get("markPrice") or 0.0)
    pos_leverage = float(pos.get("leverage") or 10.0)
    unrealized_pnl = float(pos.get("unrealisedPnl") or pos.get("unrealizedPnl") or 0.0)
    position_idx = int(pos.get("positionIdx", 0))

    if original_leverage is None:
        original_leverage = int(pos_leverage)
        print(f"⚠️  No trade artifact found. Using position-reported leverage: {original_leverage}x")

    if entry_price <= 0:
        print("⚠️ Entry price fetched is invalid (0). Aborting to safeguard collateral.")
        return

    # ── Wallet balance ────────────────────────────────────────────────────────
    print("📡 Auditing exchange wallet balance...")
    balance_info = exchange.get_wallet_balance_usdt()
    print(f"   Wallet Balance: ${balance_info['total_wallet_balance']} | Available: ${balance_info['available_balance']}")

    margin  = (size * entry_price) / pos_leverage
    pnl_pct = (unrealized_pnl / margin) * 100 if margin > 0 else 0.0

    print(f"\n⚡ Active Position Found: {symbol} | Side: {side} | Size: {size}")
    print(f"   Entry: {entry_price} | Current Mark: {mark_price}")
    print(f"   Leverage: {pos_leverage}x | Trade Leverage (sizing): {original_leverage}x | "
          f"Margin: ${round(margin, 2)} | Unrealized PnL: {round(pnl_pct, 2)}%")

    # ── Instrument filters ────────────────────────────────────────────────────
    filters  = exchange.get_instrument_info(symbol)
    min_qty  = filters["min_qty"]
    qty_step = filters["qty_step"]
    tick_size = filters["tick_size"]

    # ── Open orders ───────────────────────────────────────────────────────────
    try:
        open_dca_orders, active_tp_orders = exchange.get_open_orders(symbol)
    except Exception as e:
        print(f"⚠️ Failed to fetch active orders: {e}")
        open_dca_orders, active_tp_orders = [], []

    # Filter DCA orders to matching side only
    open_dca_orders = [o for o in open_dca_orders if o.get("side") == side]

    # ── Live indicators ───────────────────────────────────────────────────────
    print("⚙️  Calculating live indicators & scanning orderbook imbalance...")
    try:
        c15 = exchange.get_klines(symbol, "15", limit=60)
    except RuntimeError as e:
        print(f"❌ Cannot fetch candles: {e}. Aborting to protect position.")
        return

    closes_15 = [c["close"] for c in c15]
    atr_15m   = indicators.calc_atr(c15)
    rsi_15m   = indicators.calc_rsi(closes_15)
    highs, lows = indicators.swing_levels(c15)

    try:
        ob = exchange.get_orderbook(symbol, limit=10)
    except RuntimeError as e:
        print(f"⚠️ Orderbook fetch failed: {e}. Defaulting to neutral bid ratio.")
        ob = {"b": [], "a": []}

    bid_vol   = sum(float(b[1]) for b in ob.get("b", []))
    ask_vol   = sum(float(a[1]) for a in ob.get("a", []))
    bid_ratio = bid_vol / (bid_vol + ask_vol) if (bid_vol + ask_vol) > 0 else 0.5

    # ── Unit sizing ───────────────────────────────────────────────────────────
    base_position_size_usd = order_size_usd * original_leverage
    if base_position_size_usd < 5.0:
        base_position_size_usd = 5.1
    unit_qty = exchange._round_qty(base_position_size_usd / entry_price, qty_step)
    if unit_qty < min_qty:
        unit_qty = min_qty

    total_active_qty    = exchange._round_qty(size, qty_step)
    active_units_count  = max(1, math.floor(total_active_qty / unit_qty))

    print(f"   Unit sizing: ${order_size_usd} margin × {original_leverage}x = "
          f"${base_position_size_usd:.2f} → unit_qty={unit_qty} | Active layers: {active_units_count}")

    # ── Consult Gemini grid engine ────────────────────────────────────────────
    decision = consult_gemini_grid(
        symbol, side, total_active_qty, unit_qty, active_units_count,
        entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
        open_dca_orders, atr_15m, rsi_15m, highs, lows, bid_ratio,
        balance_info, order_size_usd,
    )
    action    = decision.get("action", "HOLD")
    dca_tiers = decision.get("dca_tiers", [])
    reason    = decision.get("reason", "No structural adjustments required.")

    print(f"\n🧠 RISK SENTINEL VERDICT: [{action}]")
    print(f"   Reason: {reason}")
    print(f"   Proposed Safety Tiers: {len(dca_tiers)} levels.")

    # ── Execute risk actions ──────────────────────────────────────────────────
    if action == "CRITICAL_EXIT":
        execute_critical_exit(symbol, total_active_qty, side, position_idx, reason)
        return

    elif action == "REPLACE_GRID":
        open_dca_orders = execute_replace_grid(
            symbol, side, position_idx, open_dca_orders, dca_tiers,
            order_size_usd, original_leverage, mark_price, atr_15m,
            min_qty, qty_step, tick_size,
        )

    # ── Standalone TP audit and placement ────────────────────────────────────
    audit_and_deploy_tp(
        symbol, side, position_idx, active_tp_orders, total_active_qty,
        unit_qty, active_units_count, entry_price, mark_price,
        original_leverage, unrealized_pnl, pnl_pct, atr_15m, rsi_15m,
        highs, lows, bid_ratio, order_size_usd, min_qty, qty_step, tick_size,
    )


if __name__ == "__main__":
    execute_strategy()
