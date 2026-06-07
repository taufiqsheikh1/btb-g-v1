"""
screener.py — Reliable multi-gate screener for scalping
Gate 1: Liquidity (volume, orderbook depth, spread)
Gate 2: Volatility window (ATR%)
Gate 3: Trend clarity (ADX on 15m + 1h) — relaxed thresholds
Score:  Normalized composite (ADX, volume spike, BB squeeze, RSI neutrality, 5m momentum)
Outputs screener_output.json + appends to gate_skip_log.csv

Run standalone:
    python3 screener.py
"""

import requests
import json
import time
import math
import csv
import os
from datetime import datetime, timezone

# ── CONFIG ────────────────────────────────────────────────────────────────────
MIN_VOLUME_24H      = 30_000_000   # $30M
MIN_ORDERBOOK_DEPTH = 50_000       # $50K each side
MAX_SPREAD_PCT      = 0.05         # 0.05% of price
MIN_ATR_PCT         = 0.3          # minimum ATR as % of price
MAX_ATR_PCT         = 4.5          # raised from 3.0 — recovers high-momentum coins
MIN_ADX_15M         = 18           # relaxed from 25 — fewer coins killed by lagging ADX
MIN_ADX_1H          = 15           # relaxed from 20
TOP_N               = 5
BASE_URL            = "https://api.bybit.com"
SKIP_LOG            = "gate_skip_log.csv"
# ─────────────────────────────────────────────────────────────────────────────


# ── SKIP LOG ──────────────────────────────────────────────────────────────────

def log_skip(symbol, gate, reason):
    """Append one skip entry to the CSV log."""
    file_exists = os.path.exists(SKIP_LOG)
    with open(SKIP_LOG, "a", newline="") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["timestamp", "symbol", "gate_failed", "reason"])
        writer.writerow([datetime.now(timezone.utc).isoformat(), symbol, gate, reason])


# ── BYBIT HELPERS ─────────────────────────────────────────────────────────────

def get_klines(symbol, interval, limit=100):
    r = requests.get(f"{BASE_URL}/v5/market/kline", params={
        "category": "linear", "symbol": symbol,
        "interval": interval, "limit": limit,
    }, timeout=10)
    raw = r.json()["result"]["list"]
    candles = []
    for row in reversed(raw):
        candles.append({
            "time":   int(row[0]),
            "open":   float(row[1]),
            "high":   float(row[2]),
            "low":    float(row[3]),
            "close":  float(row[4]),
            "volume": float(row[5]),
        })
    return candles


def get_all_tickers():
    r = requests.get(f"{BASE_URL}/v5/market/tickers",
                     params={"category": "linear"}, timeout=10)
    return r.json()["result"]["list"]


def get_orderbook(symbol, limit=20):
    r = requests.get(f"{BASE_URL}/v5/market/orderbook", params={
        "category": "linear", "symbol": symbol, "limit": limit,
    }, timeout=10)
    return r.json()["result"]


# ── INDICATORS ────────────────────────────────────────────────────────────────

def calc_ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
    return ema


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


def calc_adx(candles, period=14):
    """
    Average Directional Index — measures trend strength (not direction).
    > 25 = strong trend, < 20 = ranging/choppy.
    """
    if len(candles) < period * 2 + 1:
        return None

    plus_dm_list  = []
    minus_dm_list = []
    tr_list       = []

    for i in range(1, len(candles)):
        high      = candles[i]["high"]
        low       = candles[i]["low"]
        prev_high = candles[i-1]["high"]
        prev_low  = candles[i-1]["low"]
        prev_close = candles[i-1]["close"]

        up_move   = high - prev_high
        down_move = prev_low - low

        plus_dm  = up_move   if up_move > down_move and up_move > 0   else 0
        minus_dm = down_move if down_move > up_move and down_move > 0 else 0

        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))

        plus_dm_list.append(plus_dm)
        minus_dm_list.append(minus_dm)
        tr_list.append(tr)

    def wilder_smooth(values, p):
        s = sum(values[:p])
        smoothed = [s]
        for v in values[p:]:
            s = s - (s / p) + v
            smoothed.append(s)
        return smoothed

    atr_s   = wilder_smooth(tr_list, period)
    plus_s  = wilder_smooth(plus_dm_list, period)
    minus_s = wilder_smooth(minus_dm_list, period)

    dx_list = []
    for i in range(len(atr_s)):
        if atr_s[i] == 0:
            continue
        plus_di  = 100 * plus_s[i]  / atr_s[i]
        minus_di = 100 * minus_s[i] / atr_s[i]
        denom = plus_di + minus_di
        if denom == 0:
            continue
        dx = 100 * abs(plus_di - minus_di) / denom
        dx_list.append(dx)

    if len(dx_list) < period:
        return None

    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = (adx * (period - 1) + dx) / period

    return round(adx, 2)


def calc_bollinger(closes, period=20):
    if len(closes) < period:
        return None, None, None
    slice_ = closes[-period:]
    mid = sum(slice_) / period
    std = math.sqrt(sum((x - mid) ** 2 for x in slice_) / period)
    return mid, mid + 2 * std, mid - 2 * std


def bb_squeeze_intensity(closes, period=20):
    """
    Returns 0-1: how compressed BB is vs recent average.
    1 = maximum squeeze, 0 = fully expanded.
    """
    if len(closes) < period * 2:
        return 0
    mid, upper, lower = calc_bollinger(closes, period)
    if not mid or mid == 0:
        return 0
    current_width = (upper - lower) / mid

    prev_closes = closes[-period*2:-period]
    pm, pu, pl = calc_bollinger(prev_closes, period)
    if not pm or pm == 0:
        return 0
    prev_width = (pu - pl) / pm

    if prev_width == 0:
        return 0

    ratio = current_width / prev_width
    intensity = max(0, min(1, 1 - ratio))
    return round(intensity, 3)


def calc_volume_spike(candles, lookback=20):
    if len(candles) < lookback + 1:
        return 1.0
    vols = [c["volume"] for c in candles]
    avg  = sum(vols[-lookback-1:-1]) / lookback
    if avg == 0:
        return 1.0
    spike = vols[-1] / avg
    return round(spike, 3)


def calc_vwap(candles):
    slice_ = candles[-50:]
    total_pv = sum(((c["high"] + c["low"] + c["close"]) / 3) * c["volume"] for c in slice_)
    total_v  = sum(c["volume"] for c in slice_)
    return total_pv / total_v if total_v > 0 else None


def swing_levels(candles, lookback=50):
    candles = candles[-lookback:]
    highs, lows = [], []
    for i in range(2, len(candles) - 2):
        if candles[i]["high"] > candles[i-1]["high"] and candles[i]["high"] > candles[i+1]["high"]:
            highs.append(round(candles[i]["high"], 8))
        if candles[i]["low"] < candles[i-1]["low"] and candles[i]["low"] < candles[i+1]["low"]:
            lows.append(round(candles[i]["low"], 8))
    return highs[-3:], lows[-3:]


# ── BTC REGIME ────────────────────────────────────────────────────────────────

def get_btc_regime():
    print("📡  Checking BTC market regime …")
    c1h = get_klines("BTCUSDT", "60",  limit=100)
    c4h = get_klines("BTCUSDT", "240", limit=60)

    closes_1h = [c["close"] for c in c1h]
    closes_4h = [c["close"] for c in c4h]

    ema20_1h  = calc_ema(closes_1h, 20)
    ema50_1h  = calc_ema(closes_1h, 50)
    ema20_4h  = calc_ema(closes_4h, 20)
    ema50_4h  = calc_ema(closes_4h, 50)
    rsi_1h    = calc_rsi(closes_1h)
    adx_1h    = calc_adx(c1h)
    price     = closes_1h[-1]

    bull = 0
    bear = 0

    if ema20_1h and ema50_1h:
        if ema20_1h > ema50_1h: bull += 1
        else: bear += 1
    if ema20_4h and ema50_4h:
        if ema20_4h > ema50_4h: bull += 1
        else: bear += 1
    if rsi_1h:
        if rsi_1h > 52: bull += 1
        elif rsi_1h < 48: bear += 1
    if price and ema20_1h:
        if price > ema20_1h: bull += 1
        else: bear += 1

    def fmt(v): return round(v, 2) if v is not None else "N/A"

    trending = adx_1h and adx_1h > 20

    if not trending:
        regime = "CHOPPY"
    elif bull >= 3:
        regime = "BULLISH"
    elif bear >= 3:
        regime = "BEARISH"
    else:
        regime = "CHOPPY"

    print(f"    BTC: ${price:,.2f} | RSI 1h: {rsi_1h} | ADX 1h: {fmt(adx_1h)}")
    print(f"    EMA20/50 1h: {fmt(ema20_1h)}/{fmt(ema50_1h)} | 4h: {fmt(ema20_4h)}/{fmt(ema50_4h)}")
    print(f"    Bull: {bull}/4 | Bear: {bear}/4 | Trending: {trending}")
    print(f"    ➜  Regime: {regime}")

    return {
        "regime":     regime,
        "btc_price":  price,
        "rsi_1h":     rsi_1h,
        "adx_1h":     fmt(adx_1h),
        "ema20_1h":   fmt(ema20_1h),
        "ema50_1h":   fmt(ema50_1h),
        "ema20_4h":   fmt(ema20_4h),
        "ema50_4h":   fmt(ema50_4h),
        "trending":   trending,
    }


# ── GATE 1: LIQUIDITY ─────────────────────────────────────────────────────────

def gate1_liquidity(symbol, volume_24h):
    if volume_24h < MIN_VOLUME_24H:
        return False, "volume too low"
    try:
        ob = get_orderbook(symbol, limit=20)
        price = float(ob["a"][0][0]) if ob.get("a") else None
        if not price:
            return False, "no orderbook"

        bid_depth = sum(float(b[0]) * float(b[1]) for b in ob.get("b", [])[:10])
        ask_depth = sum(float(a[0]) * float(a[1]) for a in ob.get("a", [])[:10])

        if bid_depth < MIN_ORDERBOOK_DEPTH or ask_depth < MIN_ORDERBOOK_DEPTH:
            return False, f"thin book (bid ${bid_depth:.0f} ask ${ask_depth:.0f})"

        best_bid = float(ob["b"][0][0])
        best_ask = float(ob["a"][0][0])
        spread_pct = (best_ask - best_bid) / best_ask * 100
        if spread_pct > MAX_SPREAD_PCT:
            return False, f"wide spread {spread_pct:.3f}%"

        return True, "ok"
    except Exception as e:
        return False, str(e)


# ── GATE 2: VOLATILITY ────────────────────────────────────────────────────────

def gate2_volatility(atr, close):
    if not atr or not close:
        return False, "no ATR"
    atr_pct = atr / close * 100
    if atr_pct < MIN_ATR_PCT:
        return False, f"ATR too low ({atr_pct:.3f}%)"
    if atr_pct > MAX_ATR_PCT:
        return False, f"ATR too high ({atr_pct:.3f}%)"
    return True, round(atr_pct, 3)


# ── GATE 3: TREND CLARITY ─────────────────────────────────────────────────────

def gate3_trend(adx_15, adx_1h):
    if adx_15 is None or adx_1h is None:
        return False, "ADX unavailable"
    if adx_15 < MIN_ADX_15M:
        return False, f"ADX 15m too low ({adx_15})"
    if adx_1h < MIN_ADX_1H:
        return False, f"ADX 1h too low ({adx_1h})"
    return True, f"ADX 15m={adx_15} 1h={adx_1h}"


# ── COMPOSITE SCORE ───────────────────────────────────────────────────────────

def composite_score(adx_15, vol_spike, bb_intensity, rsi, adx_5m=None):
    """
    Normalized weighted score 0-1.
    ADX 0.25 | Volume spike 0.20 | BB squeeze 0.20 | RSI neutrality 0.15 | 5m momentum 0.20
    5m ADX is a bonus signal: contributes up to 0.20 when available.
    """
    # ADX: normalize 18-60 → 0-1 (adjusted for new lower threshold)
    adx_norm = min(max((adx_15 - 18) / 42, 0), 1) if adx_15 else 0

    # Volume spike: normalize 1-5x → 0-1
    vol_norm = min(max((vol_spike - 1) / 4, 0), 1) if vol_spike else 0

    # BB squeeze intensity already 0-1
    bb_norm = bb_intensity

    # RSI neutrality: closer to 50 = more room to move = better
    rsi_norm = max(0, 1 - abs(rsi - 50) / 50) if rsi else 0

    # 5m momentum: ADX on 5m adds short-term conviction; normalize 15-50 → 0-1
    adx_5m_norm = min(max((adx_5m - 15) / 35, 0), 1) if adx_5m else 0

    score = (
        adx_norm     * 0.25 +
        vol_norm     * 0.20 +
        bb_norm      * 0.20 +
        rsi_norm     * 0.15 +
        adx_5m_norm  * 0.20
    )
    return round(score, 4)


# ── ANALYZE COIN ──────────────────────────────────────────────────────────────

def analyze_coin(symbol):
    c15 = get_klines(symbol, "15", limit=120)
    c1h = get_klines(symbol, "60", limit=100)
    c5m = get_klines(symbol, "5",  limit=60)   # 5m for scoring bonus

    if len(c15) < 60 or len(c1h) < 30:
        return None

    closes_15 = [c["close"] for c in c15]
    closes_1h = [c["close"] for c in c1h]
    close = closes_15[-1]

    atr_15   = calc_atr(c15)
    adx_15   = calc_adx(c15)
    adx_1h   = calc_adx(c1h)
    adx_5m   = calc_adx(c5m)   # 5m ADX — scoring bonus only, not a gate
    rsi_15   = calc_rsi(closes_15)
    rsi_1h   = calc_rsi(closes_1h)
    ema9_15  = calc_ema(closes_15, 9)
    ema21_15 = calc_ema(closes_15, 21)
    ema20_1h = calc_ema(closes_1h, 20)
    ema50_1h = calc_ema(closes_1h, 50)
    vwap     = calc_vwap(c15)
    bb_mid, bb_upper, bb_lower = calc_bollinger(closes_15)
    bb_int   = bb_squeeze_intensity(closes_15)
    vol_spike = calc_volume_spike(c15)
    s_highs, s_lows = swing_levels(c15)

    # Gate 2: volatility
    ok, atr_result = gate2_volatility(atr_15, close)
    if not ok:
        log_skip(symbol, "gate2", atr_result)
        return None

    # Gate 3: trend clarity
    ok, adx_result = gate3_trend(adx_15, adx_1h)
    if not ok:
        log_skip(symbol, "gate3", adx_result)
        return None

    score = composite_score(adx_15, vol_spike, bb_int, rsi_15, adx_5m)

    return {
        "symbol":       symbol,
        "close":        close,
        "score":        score,
        # Trend
        "adx_15m":      adx_15,
        "adx_1h":       adx_1h,
        "adx_5m":       adx_5m,
        # Momentum
        "rsi_15m":      rsi_15,
        "rsi_1h":       rsi_1h,
        "ema9_15m":     round(ema9_15,  8) if ema9_15  else None,
        "ema21_15m":    round(ema21_15, 8) if ema21_15 else None,
        "ema20_1h":     round(ema20_1h, 8) if ema20_1h else None,
        "ema50_1h":     round(ema50_1h, 8) if ema50_1h else None,
        # Volatility
        "atr_15m":      round(atr_15, 8) if atr_15 else None,
        "atr_pct":      atr_result,
        # Volume
        "vol_spike":    vol_spike,
        # BB
        "bb_upper":     round(bb_upper, 8) if bb_upper else None,
        "bb_lower":     round(bb_lower, 8) if bb_lower else None,
        "bb_squeeze_intensity": bb_int,
        # VWAP
        "vwap_15m":     round(vwap, 8) if vwap else None,
        "above_vwap":   close > vwap if vwap else None,
        # Structure
        "swing_highs":  s_highs,
        "swing_lows":   s_lows,
    }


# ── MAIN ──────────────────────────────────────────────────────────────────────

def run():
    btc = get_btc_regime()
    print()

    if btc["regime"] == "CHOPPY":
        print("⚠️   BTC is CHOPPY — screening anyway, Gemini will decide.\n")
    else:
        print(f"✅  Regime: {btc['regime']}\n")

    print("🔍  Fetching tickers …")
    tickers = get_all_tickers()

    candidates = [
        t for t in tickers
        if t["symbol"].endswith("USDT")
        and float(t.get("turnover24h", 0)) >= MIN_VOLUME_24H
    ]
    print(f"    {len(tickers)} total → {len(candidates)} passed volume pre-filter")

    results = []
    gate1_fail = gate2_fail = gate3_fail = 0

    print(f"    Running 3-gate filter + scoring …\n")

    for t in candidates:
        symbol = t["symbol"]
        vol_24h = float(t.get("turnover24h", 0))
        try:
            ok, reason = gate1_liquidity(symbol, vol_24h)
            if not ok:
                gate1_fail += 1
                log_skip(symbol, "gate1", reason)
                continue

            coin = analyze_coin(symbol)
            if coin is None:
                # gate2/3 failures already logged inside analyze_coin
                gate3_fail += 1
                continue

            results.append(coin)
            time.sleep(0.1)
        except Exception:
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    top = results[:TOP_N]

    passed = len(results)
    print(f"  Gate results:")
    print(f"    Passed volume  : {len(candidates)}")
    print(f"    Passed Gate 1  : {len(candidates) - gate1_fail}")
    print(f"    Passed all gates: {passed}")
    print()

    output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "btc":       btc,
        "coins":     top,
    }

    with open("screener_output.json", "w") as f:
        json.dump(output, f, indent=2)

    if not top:
        print("⛔  No coins passed all gates. Market conditions unfavorable.\n")
        return []

    print(f"{'─'*80}")
    print(f"  {'Symbol':<14} {'Score':>6} {'ADX15':>6} {'ADX1h':>6} {'ADX5m':>6} {'RSI15':>6} {'RSI1h':>6} {'BBsqz':>6} {'ATR%':>6}")
    print(f"{'─'*80}")
    for c in top:
        print(
            f"  {c['symbol']:<14} {c['score']:>6.3f} "
            f"{str(c['adx_15m']):>6} {str(c['adx_1h']):>6} "
            f"{str(c.get('adx_5m', 'N/A')):>6} "
            f"{str(c['rsi_15m']):>6} {str(c['rsi_1h']):>6} "
            f"{c['bb_squeeze_intensity']:>6.3f} {str(c['atr_pct']):>5}%"
        )
    print(f"{'─'*80}")
    print(f"\n✅  Top {len(top)} coins saved to screener_output.json")
    print(f"📝  Gate skips appended to {SKIP_LOG}\n")

    return top


if __name__ == "__main__":
    run()

