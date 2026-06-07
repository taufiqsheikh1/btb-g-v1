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

    prompt = f"""You are an elite high-frequency scalper. You must select exactly one trade setup right now.

MARKET CONTEXT:
- BTC regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}

CANDIDATES:
{coins_json}

TASK:
1. Choose the absolute best candidate from the list.
2. Determine trade direction (LONG or SHORT).
3. Skip is not allowed.

Reply ONLY valid JSON:
{{
  "symbol": "DOGEUSDT",
  "direction": "LONG",
  "why_chosen": "Explain chosen coin direction in 2 sentences"
}}"""

    resp = ask_gemini(prompt, temperature=0.1)
    return parse_json(resp)


# ── STEP 2: DEFINE SCALPING PARAMETERS ────────────────────────────────────────

def step2_define_params(coin, btc, fresh):
    symbol    = coin["symbol"]
    direction = coin["direction"]
    close     = fresh["close"]

    candles_str = "\n".join([
        f"  O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} V:{round(c['volume'])}"
        for c in fresh["candles_15m"][-15:]
    ])

    prompt = f"""You are an elite high-frequency scalp execution engine. 
Our strategy uses high leverage with micro margin amounts to capture quick price target moves.
We do NOT use a Stop Loss in this initial placement (our external manager handles exit rules later).

TRADE DIRECTION:
- Symbol: {symbol}
- Direction: {direction}
- Current market price: {close}

FRESH MARKET DATA:
- RSI 15m: {fresh['rsi_15m']} | RSI 1h: {fresh['rsi_1h']}
- EMA9/21 (15m): {fresh['ema9_15m']} / {fresh['ema21_15m']}
- ATR 15m: {fresh['atr_15m']} ({fresh['atr_pct']}% of price)
- Swing highs: {fresh['swing_highs']}
- Swing lows: {fresh['swing_lows']}
- LAST 15 CANDLES:
{candles_str}

SCALPING MATH & GOALS:
1. TARGET MOVE (Take Profit): Find a realistic micro price target based on immediate 5m/15m volatility (e.g., typical 1-2 candle price expansion).
2. RETURN ON MARGIN GOAL: We target a 30% to 40% gain on our margin (0.30 to 0.40 RoM) from this micro move.
3. DYNAMIC LEVERAGE CALCULATION:
   - Calculate the Price Move Percentage (Target Price Change / Entry Price).
   - Leverage = Target Return on Margin / Price Move Percentage.
   - Example: If the target move is a 1% price change and we want 35% return on margin, Leverage = 35x.
   - Ensure you output a calculated leverage value between 10 and 100.

RULES:
- Limit entry price should be placed at the current close or slightly optimized for execution.
- No stop loss (SL) is used. Set "sl" to 0.0 in the response.
- Target a take profit (TP) representing your micro target.

Reply ONLY valid JSON:
{{
  "entry": 0.0,
  "tp": 0.0,
  "sl": 0.0,
  "target_move_pct": 0.0,
  "calculated_leverage": 0,
  "entry_logic": "Explain limit optimization logic",
  "tp_logic": "Why this price target is highly realistic for a quick scalp"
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
    print(f"📊  Enriching top screener candidate ...")
    
    enriched_top = enrich_coin(coins[0])
    print(f"    → {enriched_top['symbol']} enriched successfully.")

    # STEP 1: Decide Trade
    print(f"\n🤖  Step 1: Choosing coin and direction …")
    try:
        trade_choice = step1_choose_trade([enriched_top], btc)
        symbol = trade_choice.get("symbol", enriched_top["symbol"])
        direction = trade_choice.get("direction", "LONG")
    except Exception as e:
        print(f"    ⚠️  Gemini Error choosing coin: {e}. Defaulting to Top Screener Coin (LONG).")
        symbol = enriched_top["symbol"]
        direction = "LONG"
        trade_choice = {
            "symbol": symbol,
            "direction": direction,
            "why_chosen": "Fallback to top screener coin due to API disruption."
        }

    print(f"    ✅ Selected: {symbol} {direction}")
    print(f"    Thesis: {trade_choice.get('why_chosen')}")

    # Fetch fresh indicators for parameters
    print(f"\n⚙️   Fetching indicators for {symbol} …")
    fresh = get_fresh_indicators(symbol)
    close = fresh["close"]

    # STEP 2: Entry Parameters with Dynamic Leverage
    print(f"\n🤖  Step 2: Calculating scalping parameters and target leverage …")
    try:
        params = step2_define_params(trade_choice, btc, fresh)
        entry = float(params.get("entry", close))
        tp = float(params.get("tp"))
        sl = 0.0  # Force zero stop loss configuration
        leverage = int(params.get("calculated_leverage", 30))
    except Exception as e:
        print(f"    ⚠️  Gemini Error defining parameters: {e}. Utilizing algorithmic backup parameters.")
        params = None

    # Algorithmic backup
    if not params or not tp or entry <= 0 or tp <= 0 or leverage <= 0:
        entry = close
        atr = fresh["atr_15m"] if fresh["atr_15m"] else (close * 0.005)
        # Target a micro move of ~0.8% of the price
        move_pct = 0.008
        leverage = 40  # 40x leverage * 0.8% price move = 32% return on margin
        if direction == "LONG":
            tp = round(entry * (1 + move_pct), 6)
        else:
            tp = round(entry * (1 - move_pct), 6)
        sl = 0.0
        params = {
            "entry_logic": "Algorithmic execution fallback.",
            "tp_logic": "Quick scalp target utilizing a standard 0.8% move with 40x leverage fallback."
        }

    # Restrict calculated leverage to safe boundaries (10x - 100x)
    leverage = max(10, min(100, leverage))

    # Success & Save Decision
    decision = {
        "timestamp":        datetime.now(timezone.utc).isoformat(),
        "symbol":           symbol,
        "direction":        direction,
        "entry":            entry,
        "sl":               sl,
        "tp":               tp,
        "leverage":         leverage,
        "confidence":       90,
        "margin_size_usd":  ORDER_SIZE_USD,
        "target_return_pct": "30% - 40%",
        "why_chosen":       trade_choice.get("why_chosen"),
        "entry_logic":      params.get("entry_logic"),
        "tp_logic":         params.get("tp_logic"),
        "btc_regime":       btc["regime"]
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
    print(f"  Target return    : {decision['target_return_pct']} on Margin")
    print(f"{'═'*50}")
    print(f"\n✅  Saved to gemini_decision.json\n")
    return decision


if __name__ == "__main__":
    run()