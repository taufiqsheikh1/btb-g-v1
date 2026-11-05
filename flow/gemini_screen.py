"""
gemini_screen.py — AI trade selection and execution parameter generator.

Step 1: Enrich top screener candidates with live orderbook/trade data,
        normalize signals to relative rankings, then ask Gemini to pick
        the best coin, direction, and thesis.
Then (pure Python): resolve leverage and margin so order value clears
        the exchange minimum, using the chosen symbol's max leverage.
Step 2: Fetch a fresh indicator snapshot for the chosen coin, then ask
        Gemini for entry, TP, and confidence only. All arithmetic
        (RoM, RR, price move %) is computed here in Python post-response.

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

MIN_RR              = 1.8
MIN_CONFIDENCE      = 60
# Regime-opposing trades (e.g. LONG in BEARISH market) require higher conviction
MIN_CONFIDENCE_COUNTER_REGIME = 75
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


# ── PRE-RANK COINS (normalize signals before sending to Gemini) ───────────────

def _rank_label(values, reverse=False):
    """
    Given a list of (symbol, value) pairs, return a dict of symbol → rank label.
    reverse=True means higher value = worse (e.g. funding fighting the direction).
    """
    valid = [(s, v) for s, v in values if v is not None]
    if not valid:
        return {}
    ranked = sorted(valid, key=lambda x: x[1], reverse=(not reverse))
    labels = {s: f"#{i+1}/{len(ranked)}" for i, (s, _) in enumerate(ranked)}
    return labels


def prerank_coins(enriched, allowed_direction):
    """
    Compute relative signal rankings across all candidates so Gemini sees
    'RSI rank: #1/5' rather than raw float values that require mental arithmetic.
    Returns a list of compact dicts — one per coin — ready for the Step 1 prompt.
    """
    syms = [c["symbol"] for c in enriched]

    adx_ranks   = _rank_label([(c["symbol"], c.get("adx_15m")) for c in enriched])
    atr_ranks   = _rank_label([(c["symbol"], c.get("atr_pct")) for c in enriched])
    vol_ranks   = _rank_label([(c["symbol"], c.get("vol_spike")) for c in enriched])
    # RSI proximity to 50 (momentum clarity for scalping) — closest to 50 ranks best
    rsi_vals    = []
    for c in enriched:
        rsi = c.get("rsi_15m")
        rsi_vals.append((c["symbol"], abs(rsi - 50) if rsi else None))
    rsi_ranks   = _rank_label(rsi_vals, reverse=True)  # smaller distance = better = lower rank number

    # OB bid pct: for LONG higher is better; for SHORT lower is better
    if allowed_direction == "LONG":
        ob_vals = [(c["symbol"], c.get("ob_bid_pct")) for c in enriched]
    elif allowed_direction == "SHORT":
        ob_vals = [(c["symbol"], 100 - (c.get("ob_bid_pct") or 50)) for c in enriched]
    else:
        ob_vals = [(c["symbol"], abs((c.get("ob_bid_pct") or 50) - 50)) for c in enriched]
    ob_ranks = _rank_label(ob_vals)

    result = []
    for c in enriched:
        sym = c["symbol"]
        fr  = c.get("funding_rate")
        try:
            fr_float = float(fr) if fr is not None else None
        except (ValueError, TypeError):
            fr_float = None

        # Summarise funding direction relative to trade
        if fr_float is not None:
            if allowed_direction == "LONG" and fr_float < -0.0001:
                funding_note = f"negative ({fr_float:.4f}) — fights LONG"
            elif allowed_direction == "SHORT" and fr_float > 0.0001:
                funding_note = f"positive ({fr_float:.4f}) — fights SHORT"
            elif abs(fr_float) < 0.00005:
                funding_note = f"neutral ({fr_float:.4f})"
            else:
                funding_note = f"favourable ({fr_float:.4f})"
        else:
            funding_note = "unknown"

        result.append({
            "symbol":            sym,
            "price":             c.get("close"),
            "adx_15m":          c.get("adx_15m"),
            "adx_rank":         adx_ranks.get(sym, "N/A"),
            "atr_pct":          c.get("atr_pct"),
            "atr_rank":         atr_ranks.get(sym, "N/A"),
            "vol_spike":        c.get("vol_spike"),
            "vol_rank":         vol_ranks.get(sym, "N/A"),
            "rsi_15m":          c.get("rsi_15m"),
            "rsi_momentum_rank": rsi_ranks.get(sym, "N/A"),
            "ob_bid_pct":       c.get("ob_bid_pct"),
            "ob_rank":          ob_ranks.get(sym, "N/A"),
            "recent_buys":      c.get("recent_buys"),
            "recent_sells":     c.get("recent_sells"),
            "funding":          funding_note,
            "candles_5m_last6": c.get("candles_5m_last6", ""),
        })
    return result


# ── STEP 1: CHOOSE COIN ───────────────────────────────────────────────────────

def step1_choose_trade(coins, btc, allowed_direction):
    # Pre-rank signals so Gemini compares relative quality, not raw numbers
    ranked_coins = prerank_coins(coins, allowed_direction)
    coins_json   = json.dumps(ranked_coins, indent=2)

    if allowed_direction == "BOTH":
        direction_rule = "You may select either LONG or SHORT based on setup quality."
    else:
        direction_rule = (
            f"HARD RULE: You MUST select {allowed_direction} only. "
            f"Do NOT select the opposite direction under any circumstances — the macro regime forbids it."
        )

    prompt = f"""You are an elite high-frequency scalper selecting the single best micro-scalp trade available right now.

STRATEGY CONTEXT:
- Goal: Capture a fast, high-probability micro price move using high leverage on a small margin.
- TP is placed at the nearest credible structural level; exact return-on-margin is calculated externally.
- No stop loss. The position manager handles exits via DCA rescue grid if price moves against us.
- Minimum acceptable Risk/Reward: {MIN_RR} (move to TP vs distance to nearest invalidation).

DIRECTION CONSTRAINT:
{direction_rule}

MARKET CONTEXT:
- BTC regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}

CANDIDATES (signals pre-ranked #1=best across all candidates):
{coins_json}

EVALUATION CRITERIA — rank each candidate mentally before choosing:
1. Trend clarity (adx_rank) — strongest trend = most predictable micro move
2. Momentum clarity (rsi_momentum_rank, vol_rank) — decisive recent volume = conviction
3. Order book conviction (ob_rank) — imbalance supporting the allowed direction
4. Volatility suitability (atr_rank) — enough range for a meaningful move, not chaotic
5. Funding sentiment — avoid tiers where funding fights the trade direction

TASK:
1. Score and rank all candidates mentally, using the rank labels as your primary guide.
2. Select the single best candidate and direction (must comply with DIRECTION CONSTRAINT).
3. Write a detailed thesis (3–4 sentences): why this coin, why this direction, what structural level the TP will target, what makes this the cleanest setup right now.

Reply ONLY valid JSON:
{{
  "symbol": "DOGEUSDT",
  "direction": "LONG",
  "why_chosen": "2-sentence summary citing specific rank advantages",
  "thesis": "Full 3-4 sentence actionable thesis covering coin selection rationale, directional conviction, target structural level for TP, and current setup quality."
}}"""

    schema = {
        "type": "OBJECT",
        "properties": {
            "symbol":     {"type": "STRING"},
            "direction":  {"type": "STRING", "enum": ["LONG", "SHORT"]},
            "why_chosen": {"type": "STRING"},
            "thesis":     {"type": "STRING"},
        },
        "required": ["symbol", "direction", "why_chosen", "thesis"],
    }
    return ask_gemini_structured(prompt, schema=schema, temperature=0.1)


# ── STEP 2: DEFINE SCALPING PARAMETERS ────────────────────────────────────────

def step2_define_params(coin, btc, snap, leverage, order_size_usd):
    """
    Gemini's job here: identify structurally clean entry and the nearest
    credible structural TP level. Nothing else.
    All arithmetic (RoM, RR, price move %) is computed in Python after this call.
    """
    symbol    = coin.get("symbol", "?")
    direction = coin.get("direction", "LONG")
    thesis    = coin.get("thesis", coin.get("why_chosen", "No thesis provided."))
    close     = snap["close"]
    min_tp_dist = round((snap.get("atr_15m") or close * 0.005) * MIN_RR, 8)
    min_tp_pct  = round(min_tp_dist / close * 100, 3) if close else 0

    candles_str = "\n".join([
        f"  O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
        for c in snap["candles_15m"][-15:]
    ])

    swing_high_ref = snap["swing_highs"][-1] if snap["swing_highs"] else "N/A"
    swing_low_ref  = snap["swing_lows"][-1]  if snap["swing_lows"]  else "N/A"

    prompt = f"""You are an elite high-frequency scalp execution engine. Identify the cleanest entry and the nearest credible TP structural level for a trade already selected.

TRADE SELECTION THESIS:
"{thesis}"

TRADE DIRECTION:
- Symbol: {symbol}
- Direction: {direction}
- Current market price: {close}
- BTC regime: {btc['regime']}

FIXED EXECUTION PARAMETERS (already determined — do not change):
- Leverage: {leverage}x
- Margin: {order_size_usd} USDT

FRESH MARKET DATA:
- RSI 15m: {snap['rsi_15m']} | RSI 1h: {snap['rsi_1h']}
- EMA9/21 (15m): {snap['ema9_15m']} / {snap['ema21_15m']}
- EMA20/50 (1h): {snap['ema20_1h']} / {snap['ema50_1h']}
- ATR 15m: {snap['atr_15m']} ({snap['atr_pct']}% of price)
- VWAP 15m: {snap['vwap_15m']} | Above VWAP: {snap['above_vwap']}
- BB Upper/Lower: {snap['bb_upper']} / {snap['bb_lower']}
- Swing highs (resistance): {snap['swing_highs']}
- Swing lows (support): {snap['swing_lows']}
- LAST 15 CANDLES (15m):
{candles_str}

YOUR TASK — two structural judgments only:
1. ENTRY: Current close or slightly better if candle structure supports a tighter fill.
   - Must be a real price level, not an arbitrary offset.
2. TAKE PROFIT: The single nearest credible structural level consistent with the thesis.
   - LONG: nearest resistance from swing highs, candle highs, or BB upper.
   - SHORT: nearest support from swing lows, candle lows, or BB lower.
   - Pick the level price is most likely to reach and stall at — not the furthest.
   - TP must be strictly above entry for LONG, strictly below for SHORT.
   - MINIMUM TP DISTANCE: {min_tp_dist} ({min_tp_pct}% of price). A closer TP is rejected.
3. CONFIDENCE: 0–100 based on indicator alignment, candle momentum, VWAP/BB position, swing level clarity.
   - Below 60 = weak setup.
   - Reference specific data points: e.g. "RSI at 34 recovering, TP at swing high {swing_high_ref}".

DO NOT calculate or include: RoM %, price move %, RR ratio, leverage math. Those are handled externally.

Reply ONLY valid JSON:
{{
  "entry": 0.0,
  "tp": 0.0,
  "sl": 0.0,
  "confidence": 0,
  "entry_logic": "Specific entry rationale referencing thesis and indicator data",
  "tp_logic": "Specific TP rationale referencing named structural level"
}}"""

    schema = {
        "type": "OBJECT",
        "properties": {
            "entry":       {"type": "NUMBER"},
            "tp":          {"type": "NUMBER"},
            "sl":          {"type": "NUMBER"},
            "confidence":  {"type": "INTEGER"},
            "entry_logic": {"type": "STRING"},
            "tp_logic":    {"type": "STRING"},
        },
        "required": ["entry", "tp", "confidence", "entry_logic", "tp_logic"],
    }
    return ask_gemini_structured(prompt, schema=schema, temperature=0.1)


# ── RESOLVE LEVERAGE + MARGIN (pure Python, runs between Step 1 and Step 2) ────

def resolve_leverage_and_margin(symbol, order_size_usd, wallet_balance):
    """
    Given the configured margin (order_size_usd) and the symbol's max leverage,
    determine the leverage to use so that order value (margin × leverage) hits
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
    else:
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
        symbol    = trade_choice.get("symbol") or enriched[0]["symbol"]
        direction = trade_choice.get("direction") or "LONG"
        thesis    = trade_choice.get("thesis", trade_choice.get("why_chosen", ""))
    except Exception as e:
        print(f"    ⚠️  Gemini step 1 error: {e}. Defaulting to top screener coin.")
        symbol    = enriched[0]["symbol"]
        direction = "SHORT" if allowed_direction == "SHORT" else "LONG"
        thesis    = "Fallback to top screener coin due to API disruption."
        trade_choice = {"symbol": symbol, "direction": direction,
                        "why_chosen": thesis, "thesis": thesis}

    trade_choice["symbol"]    = symbol
    trade_choice["direction"] = direction
    trade_choice["thesis"]    = thesis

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

    # ── Determine effective minimum confidence (regime-aware) ─────────────────
    # Counter-regime trades require higher conviction to compensate for headwinds
    counter_regime = (
        (regime == "BEARISH" and direction == "LONG") or
        (regime == "BULLISH" and direction == "SHORT")
    )
    effective_min_conf = MIN_CONFIDENCE_COUNTER_REGIME if counter_regime else MIN_CONFIDENCE
    if counter_regime:
        print(f"\n⚠️  Counter-regime trade ({direction} in {regime} market) — "
              f"confidence threshold raised to {effective_min_conf}/100.")

    # ── Step 2: Entry / TP / Confidence ───────────────────────────────────────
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

    # ── All arithmetic computed here in Python ─────────────────────────────────
    realized_move_pct = abs(tp - entry) / entry if entry else 0.0
    realized_rom_pct  = round(realized_move_pct * leverage * 100, 2)

    # Basic RR sanity: estimate invalidation as 1 ATR beyond entry
    atr = snap.get("atr_15m") or (close * 0.005)
    est_invalidation_dist = atr
    tp_dist               = abs(tp - entry)
    est_rr                = round(tp_dist / est_invalidation_dist, 2) if est_invalidation_dist > 0 else 0
    if est_rr < MIN_RR:
        print(f"    ⚠️  Estimated RR {est_rr} below minimum {MIN_RR}. Penalising confidence by 15.")
        confidence = max(0, confidence - 15)

    # ── Confidence threshold (regime-aware) ───────────────────────────────────
    if confidence < effective_min_conf:
        print(f"\n⛔  Confidence {confidence}/100 below minimum {effective_min_conf}/100. Skipping trade.")
        decision = {
            "timestamp":  datetime.now(timezone.utc).isoformat(),
            "verdict":    "SKIP",
            "reason":     f"Confidence {confidence}/100 below minimum {effective_min_conf}/100.",
            "symbol":     symbol,
            "confidence": confidence,
        }
        with open(GEMINI_DECISION, "w") as f:
            json.dump(decision, f, indent=2)
        return None

    # ── Build and save decision ────────────────────────────────────────────────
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
        "estimated_rr":      est_rr,
        "why_chosen":        trade_choice.get("why_chosen"),
        "thesis":            thesis,
        "entry_logic":       params.get("entry_logic", "") if params else "",
        "tp_logic":          params.get("tp_logic", "") if params else "",
        "btc_regime":        btc["regime"],
        "counter_regime":    counter_regime,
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
    print(f"  Estimated RR     : {est_rr}x")
    print(f"  Realized RoM     : {decision['target_return_pct']} on Margin")
    if counter_regime:
        print(f"  ⚠️  Counter-Regime Trade (conf. threshold was {effective_min_conf})")
    print(f"{'═'*50}")
    print(f"\n✅  Saved to gemini_decision.json\n")
    return decision


if __name__ == "__main__":
    run()
