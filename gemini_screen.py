"""
gemini_screen.py — Dynamic leverage generator for micro-scalping (No-SL strategy)
Step 1: Choose top screener candidate & determine direction.
Step 2: Dynamically calculate a small scalp target and the leverage required to hit 30-40% return.
No Stop Loss is defined. Outputs gemini_decision.json.

Run standalone:
    python3 gemini_screen.py
"""

import requests
import json
import time
import math
from datetime import datetime, timezone
import config

BASE_URL   = "https://api.bybit.com"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={config.GEMINI_API_KEY}"
ORDER_SIZE_USD = getattr(config, "ORDER_SIZE_USD", 1)
ACCOUNT_SIZE   = getattr(config, "ACCOUNT_SIZE", 100)
MIN_RR         = 1.8


# ── BYBIT HELPERS ─────────────────────────────────────────────────────────────

def get_klines(symbol, interval, limit=50):
    r = requests.get(f"{BASE_URL}/v5/market/kline", params={
        "category": "linear", "symbol": symbol,
        "interval": interval, "limit": limit,
    }, timeout=10)
    raw = r.json()["result"]["list"]
    candles = []
    for row in reversed(raw):
        candles.append({
            "time": int(row[0]), "open": float(row[1]),
            "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[5]),
        })
    return candles


def get_orderbook(symbol, limit=20):
    r = requests.get(f"{BASE_URL}/v5/market/orderbook", params={
        "category": "linear", "symbol": symbol, "limit": limit,
    }, timeout=10)
    return r.json()["result"]


def get_ticker(symbol):
    r = requests.get(f"{BASE_URL}/v5/market/tickers", params={
        "category": "linear", "symbol": symbol,
    }, timeout=10)
    return r.json()["result"]["list"][0]


def get_recent_trades(symbol, limit=30):
    r = requests.get(f"{BASE_URL}/v5/market/recent-trade", params={
        "category": "linear", "symbol": symbol, "limit": limit,
    }, timeout=10)
    return r.json()["result"]["list"]


# ── FRESH INDICATORS ──────────────────────────────────────────────────────────

def calc_ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
    return ema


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


def calc_vwap(candles):
    slice_ = candles[-50:]
    total_pv = sum(((c["high"] + c["low"] + c["close"]) / 3) * c["volume"] for c in slice_)
    total_v  = sum(c["volume"] for c in slice_)
    return total_pv / total_v if total_v > 0 else None


def calc_bollinger(closes, period=20):
    if len(closes) < period:
        return None, None, None
    slice_ = closes[-period:]
    mid = sum(slice_) / period
    std = math.sqrt(sum((x - mid) ** 2 for x in slice_) / period)
    return mid, mid + 2 * std, mid - 2 * std


def swing_levels(candles, lookback=50):
    candles = candles[-lookback:]
    highs, lows = [], []
    for i in range(2, len(candles) - 2):
        if candles[i]["high"] > candles[i-1]["high"] and candles[i]["high"] > candles[i+1]["high"]:
            highs.append(round(candles[i]["high"], 8))
        if candles[i]["low"] < candles[i-1]["low"] and candles[i]["low"] < candles[i+1]["low"]:
            lows.append(round(candles[i]["low"], 8))
    return highs[-3:], lows[-3:]


def get_fresh_indicators(symbol):
    c15 = get_klines(symbol, "15", limit=100)
    c1h = get_klines(symbol, "60", limit=100)

    closes_15 = [c["close"] for c in c15]
    closes_1h = [c["close"] for c in c1h]
    close = closes_15[-1]

    atr      = calc_atr(c15)
    rsi_15   = calc_rsi(closes_15)
    rsi_1h   = calc_rsi(closes_1h)
    ema9_15  = calc_ema(closes_15, 9)
    ema21_15 = calc_ema(closes_15, 21)
    ema20_1h = calc_ema(closes_1h, 20)
    ema50_1h = calc_ema(closes_1h, 50)
    vwap     = calc_vwap(c15)
    bb_mid, bb_upper, bb_lower = calc_bollinger(closes_15)
    s_highs, s_lows = swing_levels(c15)

    atr_pct = round(atr / close * 100, 4) if atr and close else None

    return {
        "close":      close,
        "rsi_15m":    rsi_15,
        "rsi_1h":     rsi_1h,
        "ema9_15m":   round(ema9_15,  8) if ema9_15  else None,
        "ema21_15m":  round(ema21_15, 8) if ema21_15 else None,
        "ema20_1h":   round(ema20_1h, 8) if ema20_1h else None,
        "ema50_1h":   round(ema50_1h, 8) if ema50_1h else None,
        "atr_15m":    round(atr, 8) if atr else None,
        "atr_pct":    atr_pct,
        "vwap_15m":   round(vwap, 8) if vwap else None,
        "above_vwap": close > vwap if vwap else None,
        "bb_upper":   round(bb_upper, 8) if bb_upper else None,
        "bb_lower":   round(bb_lower, 8) if bb_lower else None,
        "swing_highs": s_highs,
        "swing_lows":  s_lows,
        "candles_15m": c15,
    }


# ── GEMINI ────────────────────────────────────────────────────────────────────

def ask_gemini(prompt, temperature=0.2):
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    try:
        r = requests.post(GEMINI_URL, json=body, timeout=30)
    except requests.exceptions.Timeout:
        raise Exception("Gemini API timeout (>30s) — check connectivity")
    except requests.exceptions.ConnectionError as e:
        raise Exception(f"Gemini API connection error: {e}")

    if r.status_code != 200:
        try:
            err_body = r.json()
            err_msg  = err_body.get("error", {}).get("message", r.text[:300])
            err_code = err_body.get("error", {}).get("code", r.status_code)
        except Exception:
            err_msg  = r.text[:300]
            err_code = r.status_code
        raise Exception(f"Gemini API error {r.status_code} (code={err_code}): {err_msg}")

    data = r.json()
    candidates = data.get("candidates", [])
    if not candidates:
        finish = data.get("promptFeedback", {}).get("blockReason", "unknown")
        raise Exception(f"Gemini returned no candidates — blocked: {finish}")

    return candidates[0]["content"]["parts"][0]["text"].strip()


def parse_json(text):
    text = text.strip()
    if "```" in text:
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


# ── ENRICH COIN ───────────────────────────────────────────────────────────────

def enrich_coin(coin):
    symbol = coin["symbol"]
    try:
        ob     = get_orderbook(symbol)
        ticker = get_ticker(symbol)
        trades = get_recent_trades(symbol)
        c5m    = get_klines(symbol, "5", limit=24)

        bid_vol = sum(float(b[1]) for b in ob.get("b", [])[:10])
        ask_vol = sum(float(a[1]) for a in ob.get("a", [])[:10])
        ob_bid_pct = round(bid_vol / (bid_vol + ask_vol) * 100, 1) if (bid_vol + ask_vol) > 0 else 50

        buys  = sum(1 for t in trades if t.get("side") == "Buy")
        sells = len(trades) - buys

        last6 = c5m[-6:] if len(c5m) >= 6 else c5m
        candle_desc = " | ".join([
            f"{'▲' if c['close'] > c['open'] else '▼'} O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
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
        return {**coin, "enrich_error": str(e)}


# ── STEP 1: CHOOSE COIN ───────────────────────────────────────────────────────

def step1_choose_trade(coins, btc):
    coins_json = json.dumps([{
        k: v for k, v in c.items()
        if k != "candles_5m_last6"
    } for c in coins], indent=2)

    prompt = f"""You are an elite high-frequency scalper selecting the single best micro-scalp trade available right now.

STRATEGY CONTEXT:
- Goal: Capture a fast, high-probability micro price move using high leverage on a small margin.
- Target: 30–40% return on margin from a tight TP, placed at the nearest credible structural level.
- No stop loss is used. The position manager handles exits externally.
- Minimum acceptable Risk/Reward: {MIN_RR} (move to TP vs distance to nearest invalidation).

MARKET CONTEXT:
- BTC regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}

CANDIDATES (enriched with live market data):
{coins_json}

EVALUATION CRITERIA (rank each candidate mentally before choosing):
1. Momentum clarity — is price action decisive in one direction? (RSI, EMA alignment, candle structure)
2. Orderbook conviction — does the bid/ask imbalance support the intended direction?
3. Volatility suitability — is ATR high enough for a meaningful micro move without being chaotic?
4. Funding rate — avoid heavily negative (for LONG) or positive (for SHORT) funding that fights the trade.
5. BTC alignment — does the BTC regime support this direction?

TASK:
1. Score and rank all candidates mentally.
2. Select the single best candidate and direction (LONG or SHORT).
3. Write a detailed thesis (3–4 sentences) explaining: why this coin, why this direction, what structural level the TP will target, and what makes this the cleanest setup right now. This thesis will be passed directly to the execution engine — be specific and actionable.

Reply ONLY valid JSON:
{{
  "symbol": "DOGEUSDT",
  "direction": "LONG",
  "why_chosen": "2-sentence summary",
  "thesis": "Full 3-4 sentence actionable thesis covering coin selection rationale, directional conviction, target structural level for TP, and current setup quality."
}}"""

    resp = ask_gemini(prompt, temperature=0.1)
    return parse_json(resp)


# ── STEP 2: DEFINE SCALPING PARAMETERS ────────────────────────────────────────

def step2_define_params(coin, btc, fresh):
    symbol    = coin["symbol"]
    direction = coin["direction"]
    thesis    = coin.get("thesis", coin.get("why_chosen", "No thesis provided."))
    close     = fresh["close"]

    candles_str = "\n".join([
        f"  O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
        for c in fresh["candles_15m"][-15:]
    ])

    prompt = f"""You are an elite high-frequency scalp execution engine. Your job is to define precise entry, TP, and leverage parameters for a trade that has already been selected and analysed.

TRADE SELECTION THESIS (from Step 1 — your parameters must be consistent with this analysis):
"{thesis}"

TRADE DIRECTION:
- Symbol: {symbol}
- Direction: {direction}
- Current market price: {close}
- BTC regime: {btc['regime']}

FRESH MARKET DATA:
- RSI 15m: {fresh['rsi_15m']} | RSI 1h: {fresh['rsi_1h']}
- EMA9/21 (15m): {fresh['ema9_15m']} / {fresh['ema21_15m']}
- EMA20/50 (1h): {fresh['ema20_1h']} / {fresh['ema50_1h']}
- ATR 15m: {fresh['atr_15m']} ({fresh['atr_pct']}% of price)
- VWAP 15m: {fresh['vwap_15m']} | Above VWAP: {fresh['above_vwap']}
- BB Upper/Lower: {fresh['bb_upper']} / {fresh['bb_lower']}
- Swing highs: {fresh['swing_highs']}
- Swing lows: {fresh['swing_lows']}
- LAST 15 CANDLES (15m):
{candles_str}

SCALPING MATH & GOALS:
1. ENTRY: Place the limit entry at the current close or a slightly better price if the candle structure supports it (e.g. just above a micro support for LONG).
2. TAKE PROFIT: Place TP at the nearest credible structural resistance (LONG) or support (SHORT) visible in the candle data or swing levels — consistent with the thesis above. This must be a realistic 1–3 candle expansion target, not an arbitrary offset.
3. RETURN ON MARGIN GOAL: We target 30–40% gain on margin. Use this to derive leverage:
   - Price Move % = (TP - Entry) / Entry  [use absolute value]
   - Leverage = Target RoM (0.30–0.40) / Price Move %
   - Clamp leverage between 10x and 100x.However, we need to make sure that leverage is enough to make the order value at least 5.5 USDT.
4. MINIMUM RR: The ratio of (TP distance / nearest invalidation distance) must be at least {MIN_RR}. If the setup does not meet this threshold, still provide the best possible parameters and reflect it in a lower confidence score.
5. CONFIDENCE: Score 0–100 based on: indicator alignment with direction, candle momentum, VWAP/BB position, swing level clarity, and whether the thesis is well-supported by current data. Be honest — a weak setup should score below 60.

RULES:
- TP must be strictly above entry for LONG, strictly below entry for SHORT.
- No stop loss. Set "sl" to 0.0.
- entry_logic and tp_logic must directly reference the thesis and specific data points (e.g. "RSI at 34 recovering from oversold, TP at swing high {fresh['swing_highs'][-1] if fresh['swing_highs'] else 'N/A'}").

Reply ONLY valid JSON:
{{
  "entry": 0.0,
  "tp": 0.0,
  "sl": 0.0,
  "target_move_pct": 0.0,
  "calculated_leverage": 0,
  "confidence": 0,
  "entry_logic": "Specific entry rationale referencing thesis and indicator data",
  "tp_logic": "Specific TP rationale referencing structural level from thesis"
}}"""

    resp = ask_gemini(prompt, temperature=0.1)
    return parse_json(resp)


# ── RUN MAIN LOOP ─────────────────────────────────────────────────────────────

def run():
    try:
        with open("screener_output.json") as f:
            screener = json.load(f)
    except FileNotFoundError:
        print("❌  screener_output.json not found. Run screener.py first.")
        return None

    btc   = screener["btc"]
    coins = screener["coins"]

    if not coins:
        print("⛔  No coins passed screener. Cannot trade.")
        return None

    print(f"✅  BTC regime: {btc['regime']}")

    # ── Enrich top 5 candidates ───────────────────────────────────────────────
    top_coins = coins[:5]
    print(f"📊  Enriching top {len(top_coins)} screener candidates …")
    enriched = []
    for coin in top_coins:
        ec = enrich_coin(coin)
        status = "✅" if "enrich_error" not in ec else "⚠️ "
        print(f"    {status} {ec['symbol']}" + (f" — enrich error: {ec['enrich_error']}" if "enrich_error" in ec else ""))
        enriched.append(ec)

    if not enriched:
        print("❌  All enrichments failed. Cannot trade.")
        return None

    # ── STEP 1: Choose coin + direction + thesis ───────────────────────────────
    print(f"\n🤖  Step 1: Choosing best candidate from {len(enriched)} coins …")
    try:
        trade_choice = step1_choose_trade(enriched, btc)
        symbol    = trade_choice.get("symbol", enriched[0]["symbol"])
        direction = trade_choice.get("direction", "LONG")
        thesis    = trade_choice.get("thesis", trade_choice.get("why_chosen", ""))
    except Exception as e:
        print(f"    ⚠️  Gemini Error choosing coin: {e}. Defaulting to top screener coin (LONG).")
        symbol    = enriched[0]["symbol"]
        direction = "LONG"
        thesis    = "Fallback to top screener coin due to API disruption."
        trade_choice = {"symbol": symbol, "direction": direction,
                        "why_chosen": thesis, "thesis": thesis}

    print(f"    ✅  Selected : {symbol} {direction}")
    print(f"    Why chosen : {trade_choice.get('why_chosen')}")
    print(f"    Thesis     : {thesis}")

    # Attach thesis to trade_choice so step2 receives it
    trade_choice["thesis"] = thesis

    # ── Fetch fresh indicators for chosen symbol ───────────────────────────────
    print(f"\n⚙️   Fetching deep indicators for {symbol} …")
    fresh = get_fresh_indicators(symbol)
    close = fresh["close"]

    # ── STEP 2: Entry / TP / Leverage / Confidence ────────────────────────────
    print(f"\n🤖  Step 2: Calculating execution parameters …")
    params   = None
    entry    = close
    tp       = None
    leverage = 30
    confidence = 0

    try:
        params     = step2_define_params(trade_choice, btc, fresh)
        entry      = float(params.get("entry", close))
        tp         = float(params.get("tp", 0))
        leverage   = int(params.get("calculated_leverage", 30))
        confidence = int(params.get("confidence", 0))
    except Exception as e:
        print(f"    ⚠️  Gemini Error defining parameters: {e}. Using algorithmic fallback.")
        params = None

    # ── TP direction guard (#6) ────────────────────────────────────────────────
    # Ensures TP is strictly on the profitable side of entry before proceeding.
    tp_valid = (
        tp is not None and tp > 0 and
        ((direction == "LONG"  and tp > entry) or
         (direction == "SHORT" and tp < entry))
    )

    if not tp_valid:
        if tp is not None and tp > 0:
            print(f"    ⚠️  Gemini returned TP {tp} on wrong side of entry {entry} for {direction}. Using ATR fallback.")
        else:
            print(f"    ⚠️  Gemini returned invalid TP. Using ATR fallback.")

        # Algorithmic fallback — ATR-aware, direction-correct
        entry    = close
        atr      = fresh["atr_15m"] if fresh["atr_15m"] else (close * 0.005)
        move_pct = 0.008
        leverage = max(10, min(100, round(0.35 / move_pct)))  # ~43x for 0.8% move targeting 35% RoM
        if direction == "LONG":
            tp = round(entry * (1 + move_pct), 8)
        else:
            tp = round(entry * (1 - move_pct), 8)
        confidence = 40  # Lower confidence to reflect fallback
        params = {
            "entry_logic": "Algorithmic fallback — Gemini TP was invalid or wrong direction.",
            "tp_logic": f"ATR-based fallback: {move_pct*100}% micro move targeting ~35% RoM at {leverage}x.",
        }

    # ── Clamp leverage ─────────────────────────────────────────────────────────
    leverage = max(10, min(100, leverage))

    sl = 0.0  # No SL — managed externally

    # ── Build and save decision ────────────────────────────────────────────────
    decision = {
        "timestamp":         datetime.now(timezone.utc).isoformat(),
        "symbol":            symbol,
        "direction":         direction,
        "entry":             entry,
        "sl":                sl,
        "tp":                tp,
        "leverage":          leverage,
        "confidence":        confidence,
        "margin_size_usd":   ORDER_SIZE_USD,
        "target_return_pct": "30% - 40%",
        "why_chosen":        trade_choice.get("why_chosen"),
        "thesis":            thesis,
        "entry_logic":       params.get("entry_logic") if params else "",
        "tp_logic":          params.get("tp_logic") if params else "",
        "btc_regime":        btc["regime"],
    }

    with open("gemini_decision.json", "w") as f:
        json.dump(decision, f, indent=2)

    print(f"\n{'═'*50}")
    print(f"  ✅  SCALPER TRADE DECISION GENERATED")
    print(f"{'═'*50}")
    print(f"  Symbol           : {decision['symbol']}")
    print(f"  Direction        : {decision['direction']}")
    print(f"  Entry Price      : {decision['entry']}")
    print(f"  Take Profit (TP) : {decision['tp']}")
    print(f"  Stop Loss (SL)   : NONE (Managed externally)")
    print(f"  Dynamic Leverage : {decision['leverage']}x")
    print(f"  Confidence       : {decision['confidence']}/100")
    print(f"  Target return    : {decision['target_return_pct']} on Margin")
    print(f"{'═'*50}")
    print(f"\n✅  Saved to gemini_decision.json\n")
    return decision


if __name__ == "__main__":
    run()
