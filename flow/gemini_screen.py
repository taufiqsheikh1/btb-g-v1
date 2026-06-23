"""
gemini_screen.py — AI trade selection and execution parameter generator.

Step 1: Enrich top screener candidates with live orderbook/trade data,
        then ask Gemini to pick the best coin, direction, and thesis.
Then (pure Python): resolve leverage and margin so order value clears
        the exchange minimum, using the chosen symbol's max leverage.
Step 2: Fetch a fresh indicator snapshot for the chosen coin, then ask
        Gemini to calculate entry, TP, and a dynamic RoM target using
        the fixed leverage/margin from the step above.

Outputs gemini_decision.json.

Run standalone:
    python3 gemini_screen.py
"""

import json
import math
from datetime import datetime, timezone
import config
from core import exchange, analysis
from core.gemini import ask_gemini, ask_gemini_structured
from paths import SCREENER_OUTPUT, GEMINI_DECISION

MIN_RR         = 1.8
MIN_CONFIDENCE = 60
MIN_ORDER_VALUE_USD = 5.1


# ── ENRICH COIN ───────────────────────────────────────────────────────────────

def enrich_coin(coin):
    """Add live orderbook, funding, trade flow, and 5m candle context to a screener coin."""
    symbol = coin["symbol"]
    try:
        ob     = exchange.get_orderbook(symbol)
        ticker = exchange.get_ticker(symbol)
        trades = exchange.get_recent_trades(symbol)
        c5m    = exchange.get_klines(symbol, "5", limit=24)

        bid_vol    = sum(float(b[1]) for b in ob.get("b", [])[:10])
        ask_vol    = sum(float(a[1]) for a in ob.get("a", [])[:10])
        ob_bid_pct = round(bid_vol / (bid_vol + ask_vol) * 100, 1) if (bid_vol + ask_vol) > 0 else 50

        buys  = sum(1 for t in trades if t.get("side") == "Buy")
        sells = len(trades) - buys

        last6 = c5m[-6:] if len(c5m) >= 6 else c5m
        candle_desc = " | ".join([
            f"{'▲' if c['close'] > c['open'] else '▼'} "
            f"O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
            for c in last6
        ])

        return {
            **coin,
            "ob_bid_pct":       ob_bid_pct,
            "recent_buys":      buys,
            "recent_sells":     sells,
            "funding_rate":     ticker.get("fundingRate"),
            "open_interest":    ticker.get("openInterest"),
            "price_change_24h": ticker.get("price24hPcnt"),
            "candles_5m_last6": candle_desc,
        }
    except Exception as e:
        print(f"    ⚠️  {symbol} enrich error: {e}")
        return {**coin, "enrich_error": str(e)}


# ── STEP 1: CHOOSE COIN ───────────────────────────────────────────────────────

def step1_choose_trade(coins, btc, allowed_direction):
    coins_json = json.dumps([
        {k: v for k, v in c.items() if k != "candles_5m_last6"}
        for c in coins
    ], indent=2)

    if allowed_direction == "BOTH":
        direction_rule = "You may select either LONG or SHORT based on setup quality."
    else:
        direction_rule = f"HARD RULE: You MUST select {allowed_direction} only. Do NOT select the opposite direction under any circumstances — the macro regime forbids it."

    prompt = f"""You are an elite high-frequency scalper selecting the single best micro-scalp trade available right now.

STRATEGY CONTEXT:
- Goal: Capture a fast, high-probability micro price move using high leverage on a small margin.
- TP is placed at the nearest credible structural level; the exact return-on-margin target is decided later based on setup quality.
- No stop loss is used. The position manager handles exits externally.
- Minimum acceptable Risk/Reward: {MIN_RR} (move to TP vs distance to nearest invalidation).

DIRECTION CONSTRAINT:
{direction_rule}

MARKET CONTEXT:
- BTC regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}

CANDIDATES (enriched with live market data):
{coins_json}

EVALUATION CRITERIA (rank each candidate mentally before choosing):
1. Momentum clarity — is price action decisive in the allowed direction? (RSI, EMA alignment, candle structure)
2. Orderbook conviction — does the bid/ask imbalance support the allowed direction?
3. Volatility suitability — is ATR high enough for a meaningful micro move without being chaotic?
4. Funding rate — avoid heavily negative (for LONG) or positive (for SHORT) funding that fights the trade.
5. Setup quality among allowed-direction candidates — pick the cleanest one.

TASK:
1. Score and rank all candidates mentally, considering only the allowed direction.
2. Select the single best candidate and direction (must comply with DIRECTION CONSTRAINT above).
3. Write a detailed thesis (3–4 sentences) explaining: why this coin, why this direction, what structural level the TP will target, and what makes this the cleanest setup right now.

Reply ONLY valid JSON:
{{
  "symbol": "DOGEUSDT",
  "direction": "LONG",
  "why_chosen": "2-sentence summary",
  "thesis": "Full 3-4 sentence actionable thesis covering coin selection rationale, directional conviction, target structural level for TP, and current setup quality."
}}"""

    return ask_gemini_structured(prompt, temperature=0.1)


# ── STEP 2: DEFINE SCALPING PARAMETERS ────────────────────────────────────────

def step2_define_params(coin, btc, snap, leverage, order_size_usd):
    symbol    = coin["symbol"]
    direction = coin["direction"]
    thesis    = coin.get("thesis", coin.get("why_chosen", "No thesis provided."))
    close     = snap["close"]

    candles_str = "\n".join([
        f"  O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
        for c in snap["candles_15m"][-15:]
    ])

    swing_high_ref = snap["swing_highs"][-1] if snap["swing_highs"] else "N/A"

    prompt = f"""You are an elite high-frequency scalp execution engine. Define precise entry and TP for a trade already selected and analysed. Leverage and margin are fixed — you are not setting them.

TRADE SELECTION THESIS:
"{thesis}"

TRADE DIRECTION:
- Symbol: {symbol}
- Direction: {direction}
- Current market price: {close}
- BTC regime: {btc['regime']}

FIXED EXECUTION PARAMETERS (already determined — do not change):
- Leverage: {leverage}x
- Margin (order size): {order_size_usd} USDT
- Position value: {round(leverage * order_size_usd, 2)} USDT

FRESH MARKET DATA:
- RSI 15m: {snap['rsi_15m']} | RSI 1h: {snap['rsi_1h']}
- EMA9/21 (15m): {snap['ema9_15m']} / {snap['ema21_15m']}
- EMA20/50 (1h): {snap['ema20_1h']} / {snap['ema50_1h']}
- ATR 15m: {snap['atr_15m']} ({snap['atr_pct']}% of price)
- VWAP 15m: {snap['vwap_15m']} | Above VWAP: {snap['above_vwap']}
- BB Upper/Lower: {snap['bb_upper']} / {snap['bb_lower']}
- Swing highs: {snap['swing_highs']}
- Swing lows: {snap['swing_lows']}
- LAST 15 CANDLES (15m):
{candles_str}

SCALPING MATH & GOALS:
1. ENTRY: Current close or slightly better if candle structure supports it.
2. TAKE PROFIT: Nearest credible structural resistance (LONG) or support (SHORT) from candle data or swing levels — consistent with thesis.
3. RETURN ON MARGIN TARGET: Given the fixed leverage above, judge from the indicators and candle structure how strong this setup is, and pick a realistic RoM target for the TP you choose:
   - Price Move % = abs(TP - Entry) / Entry
   - Resulting RoM = Price Move % × {leverage}
   - Stronger, cleaner setups can justify a higher RoM target; choppier or less convicted setups should use a smaller, nearer TP.
   - The TP must come from real structure (swing level, candle high/low) — do not pick a TP just to hit a round RoM number.
4. MINIMUM RR: TP distance / nearest invalidation distance ≥ {MIN_RR}. Reflect weak RR in lower confidence.
5. CONFIDENCE: Score 0–100 based on indicator alignment, candle momentum, VWAP/BB position, swing level clarity. Below 60 = weak setup.

RULES:
- TP strictly above entry for LONG, strictly below for SHORT.
- No stop loss — set "sl" to 0.0.
- entry_logic and tp_logic must reference the thesis and specific data points (e.g. "RSI at 34 recovering, TP at swing high {swing_high_ref}").

Reply ONLY valid JSON:
{{
  "entry": 0.0,
  "tp": 0.0,
  "sl": 0.0,
  "target_move_pct": 0.0,
  "target_rom_pct": 0.0,
  "confidence": 0,
  "entry_logic": "Specific entry rationale referencing thesis and indicator data",
  "tp_logic": "Specific TP rationale referencing structural level from thesis"
}}"""

    return ask_gemini_structured(prompt, temperature=0.1)


# ── RESOLVE LEVERAGE + MARGIN (pure Python, runs between Step 1 and Step 2) ────

def resolve_leverage_and_margin(symbol, order_size_usd, wallet_balance):
    """
    Given the configured margin (order_size_usd) and the symbol's max leverage,
    determine the leverage to use so that order value (margin x leverage) hits
    at least MIN_ORDER_VALUE_USD.

    Prefers raising leverage. Only raises margin if max leverage isn't enough.
    Returns (leverage, order_size_usd, was_overridden).
    """
    info          = exchange.get_instrument_info(symbol)
    max_leverage  = info["max_leverage"]

    needed_leverage = math.ceil(MIN_ORDER_VALUE_USD / order_size_usd)

    if needed_leverage <= max_leverage:
        leverage = needed_leverage
        was_overridden = False
    else:
        # Max leverage isn't enough on its own — raise margin to compensate.
        leverage = int(max_leverage)
        new_order_size_usd = round(MIN_ORDER_VALUE_USD / leverage, 4)
        pct_of_balance = round((new_order_size_usd / wallet_balance) * 100, 4) if wallet_balance > 0 else 0
        print(f"    ⚠️  Max leverage {leverage}x insufficient at configured margin "
              f"${order_size_usd}. Raising margin to ${new_order_size_usd} "
              f"({pct_of_balance}% of balance) to meet ${MIN_ORDER_VALUE_USD} minimum order value.")
        order_size_usd = new_order_size_usd
        was_overridden = True

    return leverage, order_size_usd, was_overridden


# ── RUN ───────────────────────────────────────────────────────────────────────

def run():
    try:
        with open(SCREENER_OUTPUT) as f:
            screener_out = json.load(f)
    except FileNotFoundError:
        print("❌  screener_output.json not found. Run screener.py first.")
        return None

    btc   = screener_out["btc"]
    coins = screener_out["coins"]

    if not coins:
        print("⛔  No coins passed screener. Cannot trade.")
        return None

    # ── Fetch live wallet balance and calculate order size ────────────────────
    order_size_pct = getattr(config, "ORDER_SIZE_PCT", 0.25)
    print(f"💰  Fetching wallet balance for order sizing ({order_size_pct}%) …")
    balance_info   = exchange.get_wallet_balance_usdt()
    wallet_balance = balance_info["total_wallet_balance"]
    order_size_usd = round(wallet_balance * (order_size_pct / 100), 4)
    print(f"    Wallet: ${wallet_balance} | Order size: ${order_size_usd} USDT ({order_size_pct}%)")

    regime = btc["regime"]
    if regime == "BEARISH":
        allowed_direction = "SHORT"
        print(f"✅  BTC regime: {regime} → only SHORT entries permitted.")
    elif regime == "BULLISH":
        allowed_direction = "LONG"
        print(f"✅  BTC regime: {regime} → only LONG entries permitted.")
    else:  # CHOPPY or UNKNOWN
        allowed_direction = "BOTH"
        print(f"⚠️  BTC regime: {regime} → both directions permitted (Gemini decides).")

    # ── Enrich top 5 candidates ───────────────────────────────────────────────
    top_coins = coins[:5]
    print(f"📊  Enriching top {len(top_coins)} screener candidates …")
    enriched = []
    for coin in top_coins:
        ec = enrich_coin(coin)
        status = "✅" if "enrich_error" not in ec else "⚠️ "
        print(f"    {status} {ec['symbol']}" + (f" — {ec['enrich_error']}" if "enrich_error" in ec else ""))
        enriched.append(ec)

    if not enriched:
        print("❌  All enrichments failed. Cannot trade.")
        return None

    # ── Step 1: Choose coin + direction + thesis ───────────────────────────────
    print(f"\n🤖  Step 1: Choosing best candidate from {len(enriched)} coins …")
    try:
        trade_choice = step1_choose_trade(enriched, btc, allowed_direction)
        symbol    = trade_choice.get("symbol", enriched[0]["symbol"])
        direction = trade_choice.get("direction", "LONG")
        thesis    = trade_choice.get("thesis", trade_choice.get("why_chosen", ""))
    except Exception as e:
        print(f"    ⚠️  Gemini step 1 error: {e}. Defaulting to top screener coin.")
        symbol    = enriched[0]["symbol"]
        direction = "SHORT" if allowed_direction == "SHORT" else "LONG"
        thesis    = "Fallback to top screener coin due to API disruption."
        trade_choice = {"symbol": symbol, "direction": direction,
                        "why_chosen": thesis, "thesis": thesis}

    trade_choice["thesis"] = thesis

    # ── Hard direction enforcement (belt-and-suspenders after Gemini) ─────────
    if allowed_direction != "BOTH" and direction != allowed_direction:
        print(f"    ⛔  Direction override: Gemini returned {direction} but regime requires {allowed_direction}. Correcting.")
        direction = allowed_direction
        trade_choice["direction"] = allowed_direction

    print(f"    ✅  Selected : {symbol} {direction}")
    print(f"    Why chosen : {trade_choice.get('why_chosen')}")
    print(f"    Thesis     : {thesis}")

    # ── Resolve leverage + margin (pure Python, now that symbol is known) ─────
    print(f"\n🧮  Resolving leverage and margin for {symbol} …")
    leverage, order_size_usd, was_overridden = resolve_leverage_and_margin(
        symbol, order_size_usd, wallet_balance
    )
    print(f"    ✅  Leverage: {leverage}x | Margin: ${order_size_usd} USDT "
          f"| Order value: ${round(leverage * order_size_usd, 2)} USDT"
          + (" (overridden)" if was_overridden else ""))

    # ── Fetch fresh snapshot for chosen symbol ─────────────────────────────────
    print(f"\n⚙️   Fetching deep indicators for {symbol} …")
    try:
        snap  = analysis.build_snapshot(symbol)
    except Exception as e:
        print(f"❌  Failed to build indicator snapshot for {symbol}: {e}")
        return None
    close = snap["close"]

    # ── Step 2: Entry / TP / Confidence (leverage + margin are fixed) ─────────
    print(f"\n🤖  Step 2: Calculating execution parameters …")
    params     = None
    entry      = close
    tp         = None
    confidence = 0

    try:
        params     = step2_define_params(trade_choice, btc, snap, leverage, order_size_usd)
        entry      = float(params.get("entry", close))
        tp         = float(params.get("tp", 0))
        confidence = int(params.get("confidence", 0))
    except Exception as e:
        print(f"    ⚠️  Gemini step 2 error: {e}. Using ATR fallback.")

    # ── TP direction guard ─────────────────────────────────────────────────────
    tp_valid = (
        tp is not None and tp > 0 and
        ((direction == "LONG"  and tp > entry) or
         (direction == "SHORT" and tp < entry))
    )

    if not tp_valid:
        print(f"    ⚠️  TP {tp} invalid for {direction} at {entry}. Using ATR fallback.")
        entry      = close
        atr        = snap["atr_15m"] or (close * 0.005)
        move_pct   = 0.008
        tp         = round(entry * (1 + move_pct if direction == "LONG" else 1 - move_pct), 8)
        confidence = 40
        params     = {
            "entry_logic": "Algorithmic fallback — Gemini TP was invalid.",
            "tp_logic":    f"ATR fallback: {move_pct*100}% micro move at {leverage}x.",
        }

    # ── Confidence threshold ───────────────────────────────────────────────────
    if confidence < MIN_CONFIDENCE:
        print(f"\n⛔  Confidence {confidence}/100 below minimum {MIN_CONFIDENCE}/100. Skipping trade.")
        decision = {
            "timestamp":  datetime.now(timezone.utc).isoformat(),
            "verdict":    "SKIP",
            "reason":     f"Confidence {confidence}/100 below minimum {MIN_CONFIDENCE}/100.",
            "symbol":     symbol,
            "confidence": confidence,
        }
        with open(GEMINI_DECISION, "w") as f:
            json.dump(decision, f, indent=2)
        return None

    # ── Build and save decision ────────────────────────────────────────────────
    realized_move_pct = abs(tp - entry) / entry if entry else 0.0
    realized_rom_pct  = round(realized_move_pct * leverage * 100, 2)

    decision = {
        "timestamp":         datetime.now(timezone.utc).isoformat(),
        "symbol":            symbol,
        "direction":         direction,
        "entry":             entry,
        "sl":                0.0,
        "tp":                tp,
        "leverage":          leverage,
        "confidence":        confidence,
        "margin_size_usd":   order_size_usd,
        "margin_overridden": was_overridden,
        "target_return_pct": f"{realized_rom_pct}%",
        "why_chosen":        trade_choice.get("why_chosen"),
        "thesis":            thesis,
        "entry_logic":       params.get("entry_logic", "") if params else "",
        "tp_logic":          params.get("tp_logic", "") if params else "",
        "btc_regime":        btc["regime"],
    }

    with open(GEMINI_DECISION, "w") as f:
        json.dump(decision, f, indent=2)

    print(f"\n{'═'*50}")
    print(f"  ✅  SCALPER TRADE DECISION GENERATED")
    print(f"{'═'*50}")
    print(f"  Symbol           : {decision['symbol']}")
    print(f"  Direction        : {decision['direction']}")
    print(f"  Entry Price      : {decision['entry']}")
    print(f"  Take Profit (TP) : {decision['tp']}")
    print(f"  Stop Loss (SL)   : NONE (Managed externally)")
    print(f"  Leverage         : {decision['leverage']}x" + (" (margin overridden)" if was_overridden else ""))
    print(f"  Confidence       : {decision['confidence']}/100")
    print(f"  Realized RoM     : {decision['target_return_pct']} on Margin")
    print(f"{'═'*50}")
    print(f"\n✅  Saved to gemini_decision.json\n")
    return decision


if __name__ == "__main__":
    run()
