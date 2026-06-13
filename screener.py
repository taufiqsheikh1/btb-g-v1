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

import json
import time
import csv
import os
from datetime import datetime, timezone
import exchange
import indicators

# ── CONFIG ────────────────────────────────────────────────────────────────────
MIN_VOLUME_24H      = 30_000_000   # $30M
MIN_ORDERBOOK_DEPTH = 50_000       # $50K each side
MAX_SPREAD_PCT      = 0.05         # 0.05% of price
MIN_ATR_PCT         = 0.3          # minimum ATR as % of price
MAX_ATR_PCT         = 4.5          # raised from 3.0 — recovers high-momentum coins
MIN_ADX_15M         = 18           # relaxed from 25 — fewer coins killed by lagging ADX
MIN_ADX_1H          = 15           # relaxed from 20
TOP_N               = 5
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





# ── BTC REGIME ────────────────────────────────────────────────────────────────

def get_btc_regime():
    print("📡  Checking BTC market regime …")
    c1h = exchange.get_klines("BTCUSDT", "60",  limit=100)
    c4h = exchange.get_klines("BTCUSDT", "240", limit=60)

    closes_1h = [c["close"] for c in c1h]
    closes_4h = [c["close"] for c in c4h]

    ema20_1h  = indicators.calc_ema(closes_1h, 20)
    ema50_1h  = indicators.calc_ema(closes_1h, 50)
    ema20_4h  = indicators.calc_ema(closes_4h, 20)
    ema50_4h  = indicators.calc_ema(closes_4h, 50)
    rsi_1h    = indicators.calc_rsi(closes_1h)
    adx_1h    = indicators.calc_adx(c1h)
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
        ob = exchange.get_orderbook(symbol, limit=20)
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
        print(f"    ⚠️  {symbol} gate1 API error: {e}")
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
    Base weights (no 5m data): ADX 0.30 | Volume spike 0.25 | BB squeeze 0.25 | RSI neutrality 0.20
    With 5m ADX: weights scale down proportionally to make room for a 0.20 bonus, keeping total = 1.0.
    """
    # ADX: normalize 18-60 → 0-1
    adx_norm    = min(max((adx_15 - 18) / 42, 0), 1) if adx_15 else 0
    # Volume spike: normalize 1-5x → 0-1
    vol_norm    = min(max((vol_spike - 1) / 4, 0), 1) if vol_spike else 0
    # BB squeeze intensity already 0-1
    bb_norm     = bb_intensity
    # RSI neutrality: closer to 50 = more room to move = better
    rsi_norm    = max(0, 1 - abs(rsi - 50) / 50) if rsi else 0
    # 5m momentum: ADX on 5m adds short-term conviction; normalize 15-50 → 0-1
    adx_5m_norm = min(max((adx_5m - 15) / 35, 0), 1) if adx_5m else 0

    if adx_5m_norm > 0:
        # 5m data available: scale base weights to 0.80, add 5m at 0.20 → total = 1.0
        score = (
            adx_norm    * 0.24 +
            vol_norm    * 0.20 +
            bb_norm     * 0.20 +
            rsi_norm    * 0.16 +
            adx_5m_norm * 0.20
        )
    else:
        # No 5m data: distribute full weight across base signals → total = 1.0
        score = (
            adx_norm * 0.35 +
            vol_norm * 0.25 +
            bb_norm  * 0.25 +
            rsi_norm * 0.15
        )
    return round(score, 4)


# ── ANALYZE COIN ──────────────────────────────────────────────────────────────

def analyze_coin(symbol):
    # ── Fetch 15m first — needed for gate 2 (ATR) ─────────────────────────
    try:
        c15 = exchange.get_klines(symbol, "15", limit=120)
    except Exception as e:
        print(f"    ⚠️  {symbol} kline fetch failed (15m): {e}")
        return None, "api_error"

    if len(c15) < 60:
        return None, "insufficient_data"

    closes_15 = [c["close"] for c in c15]
    close     = closes_15[-1]
    atr_15    = indicators.calc_atr(c15)

    # Gate 2: volatility — bail before fetching 1h/5m if ATR is out of range
    ok, atr_result = gate2_volatility(atr_15, close)
    if not ok:
        log_skip(symbol, "gate2", atr_result)
        return None, "gate2"

    # ── Now fetch 1h (needed for gate 3 ADX) and 5m (scoring bonus) ───────
    try:
        c1h = exchange.get_klines(symbol, "60", limit=100)
    except Exception as e:
        print(f"    ⚠️  {symbol} kline fetch failed (1h): {e}")
        return None, "api_error"

    try:
        c5m = exchange.get_klines(symbol, "5", limit=60)
    except Exception as e:
        print(f"    ⚠️  {symbol} kline fetch failed (5m): {e}")
        c5m = []  # 5m is scoring-only — degrade gracefully rather than skip coin

    if len(c1h) < 30:
        return None, "insufficient_data"

    closes_1h = [c["close"] for c in c1h]

    adx_15   = indicators.calc_adx(c15)
    adx_1h   = indicators.calc_adx(c1h)

    # Gate 3: trend clarity
    ok, adx_result = gate3_trend(adx_15, adx_1h)
    if not ok:
        log_skip(symbol, "gate3", adx_result)
        return None, "gate3"

    # ── Passed all gates — compute remaining indicators for scoring/output ─
    adx_5m   = indicators.calc_adx(c5m)
    rsi_15   = indicators.calc_rsi(closes_15)
    rsi_1h   = indicators.calc_rsi(closes_1h)
    ema9_15  = indicators.calc_ema(closes_15, 9)
    ema21_15 = indicators.calc_ema(closes_15, 21)
    ema20_1h = indicators.calc_ema(closes_1h, 20)
    ema50_1h = indicators.calc_ema(closes_1h, 50)
    vwap     = indicators.calc_vwap(c15)
    bb_mid, bb_upper, bb_lower = indicators.calc_bollinger(closes_15)
    bb_int    = indicators.bb_squeeze_intensity(closes_15)
    vol_spike = indicators.calc_volume_spike(c15)
    s_highs, s_lows = indicators.swing_levels(c15)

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
    }, "passed"


# ── MAIN ──────────────────────────────────────────────────────────────────────

def run():
    btc = get_btc_regime()
    print()

    if btc["regime"] == "CHOPPY":
        print("⚠️   BTC is CHOPPY — screening anyway, Gemini will decide.\n")
    else:
        print(f"✅  Regime: {btc['regime']}\n")

    print("🔍  Fetching tickers …")
    tickers = exchange.get_all_tickers()

    candidates = [
        t for t in tickers
        if t["symbol"].endswith("USDT")
        and float(t.get("turnover24h", 0)) >= MIN_VOLUME_24H
    ]
    print(f"    {len(tickers)} total → {len(candidates)} passed volume pre-filter")

    results = []
    gate1_fail = gate2_fail = gate3_fail = gate_data_fail = 0
    passed_gate1 = 0

    print(f"    Running 3-gate filter + scoring …\n")

    for t in candidates:
        symbol = t["symbol"]
        vol_24h = float(t.get("turnover24h", 0))
        try:
            ok, reason = gate1_liquidity(symbol, vol_24h)
            if not ok:
                gate1_fail += 1
                log_skip(symbol, "gate1", reason)
                time.sleep(0.05)
                continue

            passed_gate1 += 1
            coin, fail_reason = analyze_coin(symbol)
            if coin is None:
                if fail_reason == "gate2":
                    gate2_fail += 1
                elif fail_reason == "gate3":
                    gate3_fail += 1
                else:
                    gate_data_fail += 1
                    log_skip(symbol, "data", fail_reason)
                time.sleep(0.05)
                continue

            results.append(coin)
            time.sleep(0.05)
        except Exception as e:
            print(f"    ❌  {symbol} unexpected error: {e}")
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    top = results[:TOP_N]

    passed = len(results)
    print(f"  Gate results:")
    print(f"    Passed volume  : {len(candidates)}")
    print(f"    Passed Gate 1  : {passed_gate1}")
    print(f"    Passed Gate 2  : {passed_gate1 - gate2_fail - gate_data_fail}")
    print(f"    Passed Gate 3  : {passed_gate1 - gate2_fail - gate_data_fail - gate3_fail}")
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

