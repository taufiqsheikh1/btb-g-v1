"""
pm.py — Self-Correcting Autonomous Risk Engine (Position Grid Manager)
Continuously audits active positions and wallet balances on Bybit, consults Gemini for real-time risk evaluations,
and dynamically manages a matched safety DCA entry ladder with natively attached partial TP limits.

TP Management Policy:
- DCA limit orders are placed with embedded partial TPs (takeProfit param) — always.
- Standalone reduceOnly close orders: only created if the active position has NO existing
  reduceOnly coverage on the correct close side. If any coverage exists, it is left completely
  untouched. New standalone TPs are only placed to fill a gap (uncovered qty).

Run standalone:
    python3 pm.py
"""

import json
import time
import math
import os
import csv
import requests
from datetime import datetime, timezone
from pybit.unified_trading import HTTP
import config

# ── CONFIGURATION & LIMITS ───────────────────────────────────────────────────
BASE_URL = "https://api.bybit.com"
GEMINI_API_KEY = getattr(config, "GEMINI_API_KEY", "")
if not GEMINI_API_KEY:
    raise ValueError("GEMINI_API_KEY is not set in config.py — cannot start Position Manager.")
# Configured model is gemini-3.1-flash-lite
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={GEMINI_API_KEY}"
PM_LOG_FILE = "pm_history.csv"

# Safety rules for DCA Grid - Optimized for High-Frequency Scalping
MAX_DCA_TIERS = 3              # Maximum number of scaling safety levels allowed
DCA_MIN_DISTANCE_ATR = 0.5     # Tightened from 0.8: allows aggressive capture of micro-pullbacks/liquidity sweeps
MAX_TOTAL_ALLOCATION_USD = 25.0 # Absolute guardrail to prevent runaway exposure


# ── HELPER: EXPONENTIAL BACKOFF FOR GEMINI ────────────────────────────────────

def ask_gemini_with_retry(prompt, system_instruction, response_schema=None):
    """Sends a prompt to Gemini with exponential backoff safety (Up to 5 retries)."""
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "systemInstruction": {"parts": [{"text": system_instruction}]}
    }
    
    if response_schema:
        payload["generationConfig"] = {
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
            "temperature": 0.2
        }
    else:
        payload["generationConfig"] = {
            "temperature": 0.2
        }

    delays = [1, 2, 4, 8, 16]
    for attempt, delay in enumerate(delays):
        try:
            r = requests.post(GEMINI_URL, json=payload, timeout=20)
            if r.status_code == 200:
                result = r.json()
                text = result["candidates"][0]["content"]["parts"][0]["text"]
                return text
            elif r.status_code == 429:
                print(f"  ⚠️ Gemini attempt {attempt + 1}: rate limited (429). Retrying in {delay}s...")
            else:
                print(f"  ⚠️ Gemini attempt {attempt + 1}: HTTP {r.status_code} — {r.text[:200]}")
        except Exception as e:
            print(f"  ⚠️ Gemini attempt {attempt + 1} exception: {e}")
        time.sleep(delay)

    raise RuntimeError("Gemini API became unresponsive after 5 retries with exponential backoff.")


# ── BYBIT DATA FETCHERS ───────────────────────────────────────────────────────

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
            print(f"  ⚠️ get_klines attempt {attempt + 1} failed: {e}")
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
            print(f"  ⚠️ get_orderbook attempt {attempt + 1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_orderbook failed for {symbol} after {retries} attempts.")


def get_instrument_info(symbol, session):
    r = session.get_instruments_info(category="linear", symbol=symbol)
    info = r["result"]["list"][0]
    lot = info["lotSizeFilter"]
    price_filter = info["priceFilter"]
    return {
        "min_qty": float(lot["minOrderQty"]),
        "qty_step": float(lot["qtyStep"]),
        "tick_size": float(price_filter["tickSize"])
    }


def get_wallet_balance_usdt(session):
    """Fetches real-time available and total wallet balance defensively from Unified Trading Account."""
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
        r = session.get_wallet_balance(accountType="UNIFIED", coin="USDT")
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
            coin_avail = safe_float(coin_data.get("availableToWithdraw"), coin_wallet)
            
            if coin_wallet > 0.0:
                total_balance = coin_wallet
            if coin_avail > 0.0:
                avail_balance = coin_avail

        return {
            "total_wallet_balance": round(total_balance, 2),
            "available_balance": round(avail_balance, 2)
        }
    except Exception as e:
        print(f"⚠️ Failed to parse Unified wallet balance defensively: {e}")
        return {"total_wallet_balance": 0.0, "available_balance": 0.0}


# ── INDICATOR MATHEMATICS ─────────────────────────────────────────────────────

def calc_atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i-1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains) / period
    al = sum(losses) / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0)) / period
        al = (al * (period - 1) + max(-d, 0)) / period
    if al == 0:
        return 100.0
    return round(100 - (100 / (1 + ag / al)), 2)


def swing_levels(candles, lookback=30):
    candles = candles[-lookback:]
    highs, lows = [], []
    for i in range(2, len(candles) - 2):
        if candles[i]["high"] > candles[i-1]["high"] and candles[i]["high"] > candles[i+1]["high"]:
            highs.append(round(candles[i]["high"], 8))
        if candles[i]["low"] < candles[i-1]["low"] and candles[i]["low"] < candles[i+1]["low"]:
            lows.append(round(candles[i]["low"], 8))
    return highs[-3:], lows[-3:]


# ── AUTONOMOUS RISK LOGIC & ARTIFACT UPDATING ─────────────────────────────────

def log_risk_action(symbol, action, size, price, reason):
    """Appends risk adjustment records to the position history CSV."""
    write_header = not os.path.exists(PM_LOG_FILE) or os.path.getsize(PM_LOG_FILE) == 0
    with open(PM_LOG_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["timestamp", "symbol", "action", "size", "execution_price", "reason"])
        writer.writerow([datetime.now(timezone.utc).isoformat(), symbol, action, size, price, reason])


def execute_strategy():
    # Setup connection parameters
    bybit_api_key = getattr(config, "BYBIT_API_KEY", getattr(config, "API_KEY", None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))
    order_size_usd = getattr(config, "ORDER_SIZE_USD", getattr(config, "MARGIN_SIZE_USD", 1.0))
    config_leverage = getattr(config, "LEVERAGE", None)

    if not bybit_api_key or not bybit_api_secret:
        print("❌ Bybit credentials missing. Update config.py first.")
        return

    # ── LOAD ORIGINAL TRADE LEVERAGE ─────────────────────────────────────────
    # pm.py derives unit_qty using the leverage that was ACTUALLY used to open
    # the initial position. The position object on Bybit reports the symbol-level
    # leverage setting, which can diverge from the per-trade leverage chosen by
    # Gemini. We read from last_order.json first (most accurate), fall back to
    # gemini_decision.json, then config.LEVERAGE, then position leverage.
    original_leverage = None
    for artifact, key in [("last_order.json", "leverage"), ("gemini_decision.json", "leverage")]:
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

    session = HTTP(testnet=False, api_key=bybit_api_key, api_secret=bybit_api_secret)

    # ── EARLY EXIT GUARD ──────────────────────────────────────────────────────
    print("📡 Auditing active positions on exchange...")
    try:
        positions_res = session.get_positions(category="linear", settleCoin="USDT")
        positions_list = [p for p in positions_res["result"]["list"] if float(p.get("size", 0)) > 0]
    except Exception as e:
        print(f"❌ Handshake failed: {e}")
        return

    if not positions_list:
        print("🟢 No active positions found. Position Manager is dormant. Exiting.")
        return

    # Warn if multiple positions exist — we manage them one at a time per cycle
    if len(positions_list) > 1:
        unmanaged = [p.get("symbol", "?") for p in positions_list[1:]]
        print(f"⚠️  {len(unmanaged)} additional position(s) found but NOT managed this cycle: {unmanaged}")
        print(f"   Re-run pm.py after this cycle to manage remaining positions.")

    # Choose first open position to manage
    pos = positions_list[0]
    symbol = pos.get("symbol")
    side = pos.get("side") # Buy or Sell
    
    # Defensive parsing of position metrics to handle dynamic Bybit API casing
    size = float(pos.get("size", 0.0))
    entry_price = float(pos.get("avgPrice") or pos.get("entryPrice") or 0.0)
    mark_price = float(pos.get("markPrice") or 0.0)
    pos_leverage = float(pos.get("leverage") or 10.0)
    unrealized_pnl = float(pos.get("unrealisedPnl") or pos.get("unrealizedPnl") or 0.0)
    liq_price = float(pos.get("liqPrice") or 0.0)
    position_idx = int(pos.get("positionIdx", 0)) # Hedge vs One-way index

    # Resolve final leverage for unit sizing: prefer original trade leverage,
    # fall back to position-reported leverage only as last resort.
    if original_leverage is None:
        original_leverage = int(pos_leverage)
        print(f"⚠️  No trade artifact found. Using position-reported leverage: {original_leverage}x (may be inaccurate)")

    if entry_price <= 0:
        print("⚠️ Entry price fetched is invalid (0). Aborting calibration loop to safeguard collateral.")
        return

    # Fetch wallet balance and indicators
    print("📡 Auditing exchange wallet balance...")
    balance_info = get_wallet_balance_usdt(session)
    print(f"   Wallet Balance: ${balance_info['total_wallet_balance']} | Available: ${balance_info['available_balance']}")

    # Calculate performance metrics using position leverage (accurate for margin display)
    margin = (size * entry_price) / pos_leverage
    pnl_pct = (unrealized_pnl / margin) * 100 if margin > 0 else 0.0

    print(f"\n⚡ Active Position Found: {symbol} | Side: {side} | Size: {size}")
    print(f"   Entry: {entry_price} | Current Mark: {mark_price}")
    print(f"   Position Leverage: {pos_leverage}x | Trade Leverage (sizing): {original_leverage}x | Margin: ${round(margin, 2)} | Unrealized PnL: {round(pnl_pct, 2)}%")

    # Fetch instrument filter criteria
    filters = get_instrument_info(symbol, session)
    min_qty = filters["min_qty"]
    qty_step = filters["qty_step"]
    tick_size = filters["tick_size"]

    # Price and quantity rounding helpers
    def round_price(p):
        return round(math.floor(p / tick_size) * tick_size, len(str(tick_size).split(".")[-1]))

    def round_qty(q):
        factor = 1 / qty_step
        return round(math.floor(q * factor) / factor, len(str(qty_step).split(".")[-1]))

    # Gather open DCA and TP orders for precision grid management
    try:
        open_orders_res = session.get_open_orders(category="linear", symbol=symbol, limit=50)
        all_orders = open_orders_res["result"]["list"]
    except Exception as e:
        print(f"⚠️ Failed to fetch active orders: {e}")
        all_orders = []

    # Filter out DCA limit entries vs Reduce-only TP targets
    open_dca_orders = []
    active_tp_orders = []
    for o in all_orders:
        is_reduce = o.get("reduceOnly") == True or o.get("reduceOnly") == "true"
        if is_reduce:
            active_tp_orders.append(o)
        else:
            if o.get("side") == side:
                open_dca_orders.append(o)

    total_dca_qty = sum(float(o.get("qty", 0.0)) for o in open_dca_orders)
    total_tp_qty = sum(float(o.get("qty", 0.0)) for o in active_tp_orders)

    # Gather Context Indicators
    print("⚙️  Calculating live indicators & scanning orderbook imbalance...")
    try:
        c15 = get_klines(symbol, "15", limit=60)
    except RuntimeError as e:
        print(f"❌ Cannot fetch candles: {e}. Aborting to protect position.")
        return
    closes_15 = [c["close"] for c in c15]
    atr_15m = calc_atr(c15)
    rsi_15m = calc_rsi(closes_15)
    highs, lows = swing_levels(c15)

    # Scan current active orderbook depth
    try:
        ob = get_orderbook(symbol, limit=10)
    except RuntimeError as e:
        print(f"⚠️ Orderbook fetch failed: {e}. Defaulting to neutral bid ratio.")
        ob = {"b": [], "a": []}
    bid_vol = sum(float(b[1]) for b in ob.get("b", []))
    ask_vol = sum(float(a[1]) for a in ob.get("a", []))
    bid_ratio = bid_vol / (bid_vol + ask_vol) if (bid_vol + ask_vol) > 0 else 0.5

    # Determine modular sizing layers inside position.
    # Uses original_leverage (from last_order.json/gemini_decision.json) to match
    # the exact margin-per-unit that order.py used when placing the initial trade.
    base_position_size_usd = order_size_usd * original_leverage
    if base_position_size_usd < 5.0:
        base_position_size_usd = 5.1
    unit_qty = round_qty(base_position_size_usd / entry_price)
    if unit_qty < min_qty:
        unit_qty = min_qty

    total_active_qty = round_qty(size)
    # Use floor (not round) to avoid over-counting layers due to rounding artifacts
    active_units_count = max(1, math.floor(total_active_qty / unit_qty))

    print(f"   Unit sizing: ${order_size_usd} margin × {original_leverage}x = ${base_position_size_usd:.2f} → unit_qty={unit_qty} | Active layers: {active_units_count}")

    # Prepare highly tactical, scalp-centric prompt for Gemini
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
- Single Layer Size: {unit_qty} units (= ${order_size_usd} margin at {original_leverage}x)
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
            "action": {
                "type": "STRING",
                "enum": ["HOLD", "REPLACE_GRID", "CRITICAL_EXIT"]
            },
            "dca_tiers": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "entry_price": {"type": "NUMBER"},
                        "paired_tp": {"type": "NUMBER"}
                    },
                    "required": ["entry_price", "paired_tp"]
                }
            },
            "reason": {"type": "STRING"}
        },
        "required": ["action", "dca_tiers", "reason"]
    }

    print("🧠 Consulting Gemini Autonomous Grid Engine for strategic decisions...")
    try:
        response_text = ask_gemini_with_retry(prompt, system_instruction, schema)
        decision = json.loads(response_text)
    except Exception as e:
        print(f"⚠️ Grid Decision Engine error: {e}. Defaulting to HOLD position.")
        decision = {
            "action": "HOLD",
            "dca_tiers": [],
            "reason": f"Fallback to HOLD due to engine communication failure: {str(e)}"
        }

    action = decision.get("action", "HOLD")
    dca_tiers = decision.get("dca_tiers", [])
    reason = decision.get("reason", "No structural adjustments required.")

    print(f"\n🧠 RISK SENTINEL VERDICT: [{action}]")
    print(f"   Reason: {reason}")
    print(f"   Proposed Safety Tiers: {len(dca_tiers)} levels.")

    # Execute risk actions
    if action == "CRITICAL_EXIT":
        print("🚨 EMERGENCY SYSTEM CUT-OFF TRIGGERED! Closing position via Market Order.")
        close_side = "Sell" if side == "Buy" else "Buy"
        try:
            session.cancel_all_orders(category="linear", symbol=symbol)
            r = session.place_order(
                category="linear",
                symbol=symbol,
                side=close_side,
                orderType="Market",
                qty=str(round_qty(size)),
                positionIdx=position_idx,
                reduceOnly=True
            )
            print(f"✅ Position closed successfully. Exchange Code: {r.get('retCode')}")
            log_risk_action(symbol, "CRITICAL_EXIT", size, mark_price, reason)
            return
        except Exception as ex:
            print(f"❌ Emergency close rejected: {ex}")
            return

    elif action == "REPLACE_GRID":
        print("🔄 Recalibrating safety DCA layers...")

        # Purge legacy DCA orders before writing clean tiers
        for o in open_dca_orders:
            try:
                session.cancel_order(category="linear", symbol=symbol, orderId=o["orderId"])
                time.sleep(0.1)  # Rate limit guard between cancels
            except Exception as ex:
                print(f"⚠️ Failed to purge old DCA order: {ex}")

        # Deploy fresh structured DCA grid
        deployed_dca_orders = []
        total_deployed_usd = 0.0
        for i, tier in enumerate(dca_tiers[:MAX_DCA_TIERS]):
            # Allocation cap guard
            if total_deployed_usd + order_size_usd > MAX_TOTAL_ALLOCATION_USD:
                print(f"   ⛔ Allocation cap ${MAX_TOTAL_ALLOCATION_USD} reached. Skipping tier {i+1} and beyond.")
                break

            raw_entry = float(tier["entry_price"])
            raw_tp = float(tier["paired_tp"])

            dca_price = round_price(raw_entry)
            tp_price = round_price(raw_tp)

            # Hard directional check — DCA must be on the correct side of mark price
            if side == "Buy" and dca_price >= mark_price:
                print(f"   ⛔ Tier {i+1} DCA price {dca_price} >= mark {mark_price} for LONG. Skipping invalid tier.")
                continue
            if side == "Sell" and dca_price <= mark_price:
                print(f"   ⛔ Tier {i+1} DCA price {dca_price} <= mark {mark_price} for SHORT. Skipping invalid tier.")
                continue

            # Safety distance check — must be at least ATR offset away from mark
            atr_offset = (atr_15m * DCA_MIN_DISTANCE_ATR) if atr_15m else (mark_price * 0.005)
            if side == "Buy" and dca_price > (mark_price - atr_offset):
                dca_price = round_price(mark_price - atr_offset)
            elif side == "Sell" and dca_price < (mark_price + atr_offset):
                dca_price = round_price(mark_price + atr_offset)

            # Margin size math: ALWAYS matched to the configured order_size_usd × original_leverage
            position_size_usd = order_size_usd * original_leverage
            if position_size_usd < 5.0:
                position_size_usd = 5.1

            dca_qty = round_qty(position_size_usd / dca_price)
            if dca_qty < min_qty:
                dca_qty = min_qty

            actual_value = dca_qty * dca_price
            if actual_value < 5.0:
                dca_qty = round_qty(5.1 / dca_price)
                if dca_qty < min_qty:
                    dca_qty = min_qty

            print(f"   [Tier {i+1}] Deploying safety limit order with Native TP: {dca_qty} units at {dca_price} (TP: {tp_price}) [Val: ${round(dca_qty * dca_price, 2)}]...")
            try:
                r = session.place_order(
                    category="linear",
                    symbol=symbol,
                    side=side,
                    orderType="Limit",
                    qty=str(dca_qty),
                    price=str(dca_price),
                    positionIdx=position_idx,
                    timeInForce="GTC",
                    takeProfit=str(tp_price),
                    tpTriggerBy="MarkPrice",
                    tpslMode="Partial"
                )
                time.sleep(0.1)  # Rate limit guard between order placements
                if r.get("retCode") == 0:
                    deployed_dca_orders.append({
                        "qty": dca_qty,
                        "entry_price": dca_price
                    })
                    total_deployed_usd += order_size_usd
                    log_risk_action(symbol, f"DCA_TIER_{i+1}", dca_qty, dca_price, f"Deployed with Native TP at {tp_price}")
                else:
                    print(f"   ⚠️ Exchange rejected Tier {i+1}: {r.get('retMsg')} (Code: {r.get('retCode')})")
            except Exception as ex:
                print(f"   ❌ Failed to deploy DCA safety tier {i+1}: {ex}")

        # Update open DCA reference points locally
        open_dca_orders = deployed_dca_orders

    # ── STANDALONE TP COVERAGE AUDIT ──────────────────────────────────────────
    # Policy: never touch existing reduceOnly close orders.
    # Only act if the active position has NO reduceOnly coverage on the correct
    # close side at all — meaning zero qty of close orders exist for this position.
    # If any coverage exists (even partial), leave everything untouched.
    print("\n📋 Auditing standalone TP coverage for active position...")

    tp_close_side = "Sell" if side == "Buy" else "Buy"

    # Filter reduceOnly orders that are on the correct closing side for this position
    directional_tp_orders = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side
    ]
    covered_tp_qty = round_qty(sum(float(o.get("qty", 0.0)) for o in directional_tp_orders))

    if covered_tp_qty > 0:
        print(f"✅ Existing TP coverage detected: {covered_tp_qty} units across {len(directional_tp_orders)} order(s). Leaving untouched.")
    else:
        print(f"⚠️  No standalone TP coverage found for {side} position ({total_active_qty} units). Consulting Gemini for exit targets...")

        # ── SECONDARY GEMINI PROMPT: TP PLACEMENT ONLY ────────────────────────
        tp_prompt = f"""You are a precise scalping exit strategist. An active leveraged position has no close orders protecting it and needs standalone take-profit limit orders placed now.

POSITION:
- Symbol: {symbol}
- Direction: {"LONG (Buy)" if side == "Buy" else "SHORT (Sell)"}
- Total Position Size: {total_active_qty} units
- Layer Unit Size: {unit_qty} units (= ${order_size_usd} margin at {original_leverage}x)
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
Place {active_units_count} independent take-profit exit prices — one per active layer — as reduceOnly limit orders to close this position in layers.

Rules:
- Each TP must be on the profitable side of the current mark price: above mark for LONG, below mark for SHORT.
- Price each TP at a structurally meaningful level: nearest local resistance cluster for LONG, nearest support for SHORT. Use the swing highs/lows and ATR context — do not just add a fixed offset.
- Stagger the targets so each layer exits at a progressively better price (ascending staircase for LONG, descending for SHORT). Layers deeper in profit can target further structure.
- Do not cluster all exits at the same price. Each level must be distinct and serve an independent structural purpose.
- If the position is in drawdown and a minor bounce is structurally capped (e.g. RSI recovering but hitting resistance), it is acceptable to set early layers near breakeven or at a small loss to reduce exposure — risk management over ego.

Return exactly {active_units_count} target prices in the "tp_targets" array, ordered from nearest to furthest from current mark price.
"""

        tp_system = "You are a surgical scalping exit engine. Your only job is pricing independent layer exits at structurally sound levels. Be precise, be realistic, and account for current momentum and market structure."

        tp_schema = {
            "type": "OBJECT",
            "properties": {
                "tp_targets": {
                    "type": "ARRAY",
                    "items": {"type": "NUMBER"}
                },
                "reason": {"type": "STRING"}
            },
            "required": ["tp_targets", "reason"]
        }

        try:
            tp_response = ask_gemini_with_retry(tp_prompt, tp_system, tp_schema)
            tp_decision = json.loads(tp_response)
            raw_tp_targets = tp_decision.get("tp_targets", [])
            tp_reason = tp_decision.get("reason", "")
            print(f"   🧠 Gemini TP targets: {raw_tp_targets}")
            print(f"   Reason: {tp_reason}")
        except Exception as e:
            print(f"⚠️ TP Gemini call failed: {e}. Building fallback targets from ATR structure.")
            raw_tp_targets = []
            tp_reason = f"Fallback due to Gemini failure: {str(e)}"

        # ── BUILD TP GRID FROM TARGETS ─────────────────────────────────────────
        # Integer-based qty tracking to avoid float accumulation drift
        qty_step_int_factor = round(1 / qty_step)
        total_active_units_int = round(total_active_qty * qty_step_int_factor)
        unit_qty_int = round(unit_qty * qty_step_int_factor)
        allocated_units_int = 0

        profit_spacing = (atr_15m * 0.6) if atr_15m else (entry_price * 0.003)

        tp_grid = []
        for layer_idx in range(active_units_count):
            # Last layer absorbs any remaining qty to avoid float drift
            if layer_idx == active_units_count - 1:
                layer_units_int = total_active_units_int - allocated_units_int
            else:
                layer_units_int = unit_qty_int

            layer_qty = round(layer_units_int / qty_step_int_factor, len(str(qty_step).split(".")[-1]))

            if layer_qty < min_qty:
                print(f"   ⚠️ Layer {layer_idx+1}: computed qty {layer_qty} < min_qty {min_qty}. Skipping.")
                continue

            p_price = 0.0
            if layer_idx < len(raw_tp_targets):
                candidate = round_price(float(raw_tp_targets[layer_idx]))
                if side == "Buy" and candidate > mark_price:
                    p_price = candidate
                elif side == "Sell" and candidate < mark_price:
                    p_price = candidate
                else:
                    print(f"   ⚠️ Layer {layer_idx+1}: Gemini TP {candidate} wrong side of mark {mark_price}. Using fallback.")

            # Fallback: ATR-based staircase if Gemini target invalid or missing
            if p_price <= 0.0:
                scaling_multiplier = 1.0 + (layer_idx * 0.5)
                if side == "Buy":
                    p_price = round_price(entry_price + (profit_spacing * scaling_multiplier))
                    if p_price <= mark_price:
                        p_price = round_price(mark_price + (atr_15m * 0.3 if atr_15m else mark_price * 0.001) * (layer_idx + 1))
                else:
                    p_price = round_price(entry_price - (profit_spacing * scaling_multiplier))
                    if p_price >= mark_price:
                        p_price = round_price(mark_price - (atr_15m * 0.3 if atr_15m else mark_price * 0.001) * (layer_idx + 1))

            tp_grid.append({"qty": layer_qty, "tp_price": p_price})
            allocated_units_int += layer_units_int

        # ── STAIRCASE DE-DUPLICATION ───────────────────────────────────────────
        print("🪜 Spreading TP targets into granular staircase...")
        seen_prices = {}
        for idx, tp_item in enumerate(tp_grid):
            raw_price = tp_item["tp_price"]
            if raw_price in seen_prices:
                seen_prices[raw_price] += 1
                step_offset = (atr_15m * 0.1) if atr_15m else (raw_price * 0.0008)
                if side == "Buy":
                    adjusted = raw_price + (seen_prices[raw_price] * step_offset)
                else:
                    adjusted = raw_price - (seen_prices[raw_price] * step_offset)
                tp_grid[idx]["tp_price"] = round_price(adjusted)
            else:
                seen_prices[raw_price] = 0

        # Sort: ascending for LONG (lowest exits first), descending for SHORT
        tp_grid.sort(key=lambda x: x["tp_price"], reverse=(side == "Sell"))

        # ── DEPLOY STANDALONE TP ORDERS ────────────────────────────────────────
        print(f"🔄 Deploying {len(tp_grid)} standalone TP close orders ({tp_close_side}, reduceOnly)...")
        for idx, tp_item in enumerate(tp_grid):
            p_qty = round_qty(tp_item["qty"])
            p_price = round_price(tp_item["tp_price"])

            if p_qty < min_qty:
                p_qty = min_qty

            print(f"   [TP Layer {idx+1}] Placing: {p_qty} units at {p_price} (reduceOnly=True)...")
            try:
                r = session.place_order(
                    category="linear",
                    symbol=symbol,
                    side=tp_close_side,
                    orderType="Limit",
                    qty=str(p_qty),
                    price=str(p_price),
                    positionIdx=position_idx,
                    reduceOnly=True,
                    timeInForce="GTC"
                )
                time.sleep(0.1)
                if r.get("retCode") == 0:
                    print(f"      ✅ [TP Layer {idx+1}] Placed at {p_price}!")
                    log_risk_action(symbol, f"STANDALONE_TP_{idx+1}", p_qty, p_price, f"Gap-fill TP. {tp_reason}")
                else:
                    print(f"      ⚠️ [TP Layer {idx+1}] Rejected: {r.get('retMsg')} (Code: {r.get('retCode')})")
            except Exception as ex:
                print(f"      ❌ Failed to place TP order {idx+1}: {ex}")


if __name__ == "__main__":
    execute_strategy()
