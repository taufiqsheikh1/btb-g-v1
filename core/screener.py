"""
screener.py — Reliable multi-gate screener for scalping

Pre-filter: Ticker-based scoring (volume, 24h change, OI, spread) — zero extra API calls.
            Eliminates dead, extended, and illiquid coins before any orderbook or kline call.
Gate 1:     Liquidity (orderbook depth, spread confirmation)
Gate 2:     Volatility window (ATR%)
Gate 3:     Trend clarity (ADX on 15m + 1h)
Score:      Normalized composite (ADX, volume spike, BB squeeze, RSI neutrality, 5m momentum)

Outputs screener_output.json + appends to gate_skip_log.csv

Run standalone:
    python3 -m core.screener
"""

import json
import math
import time
import csv
import os
from datetime import datetime, timezone
import config
from core import exchange, indicators, analysis
from paths import SCREENER_OUTPUT, GATE_SKIP_LOG

# ── CONFIG ────────────────────────────────────────────────────────────────────

# Pre-filter (ticker-based, free — uses get_all_tickers data only)
MIN_VOLUME_24H          = 30_000_000   # $30M minimum 24h turnover
MIN_OI_VALUE            = 5_000_000    # $5M minimum open interest value
MAX_CHANGE_PCT          = 20.0         # Hard cut: ±20% 24h change (crash/pump)
MIN_CHANGE_PCT          = 0.3          # Hard cut: under 0.3% = dead/ranging
MIN_PRICE               = 0.000_01     # Hard cut: dust coins

# Pairs that are never tradeable, regardless of score. BTC is used for regime
# analysis (see get_btc_regime) but its min order size is too large for this
# bot's micro position sizing, so it's excluded from candidate selection here.
BLACKLISTED_PAIRS       = set(getattr(config, "BLACKLISTED_PAIRS", ["BTCUSDT"]))

# ── Entry-quality config from config.py ────────────────────────────────────────
MIN_SCREENER_SCORE      = float(getattr(config, "MIN_SCREENER_SCORE", 0.30))
REGIME_BONUS_ENABLED    = bool(getattr(config, "REGIME_BONUS_ENABLED", True))
MIN_BTC_ADX             = float(getattr(config, "MIN_BTC_ADX", 18.0))

# Regime bonus weight: added to composite score when the coin's short-term
# trend aligns with BTC regime direction.  Two sub-components worth 0.05 each.
REGIME_BONUS_MAX = 0.10
BREAKOUT_BONUS_MAX = 0.10

# Gate 1 (orderbook — called only for pre-filter survivors)
MIN_ORDERBOOK_DEPTH     = 50_000       # $50K each side
MAX_SPREAD_PCT          = 0.05         # 0.05% of price

# Gate 2 (klines)
MIN_ATR_PCT             = 0.3
MAX_ATR_PCT             = 4.5

# Gate 3 (trend)
MIN_ADX_15M             = 18
MIN_ADX_1H              = 15

TOP_N                   = 5
SKIP_LOG                = GATE_SKIP_LOG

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

_BTC_CACHE_TTL = 300  # 5 minutes
_btc_cache = {"ts": 0.0, "data": None}

def get_btc_regime():
    now = time.time()
    if now - _btc_cache["ts"] < _BTC_CACHE_TTL and _btc_cache["data"] is not None:
        print("📡  BTC regime (cached)")
        return _btc_cache["data"]

    print("📡  Checking BTC market regime (fresh) …")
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

    result = {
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
    _btc_cache["ts"] = now
    _btc_cache["data"] = result
    return result


# ── PRE-FILTER: TICKER SCORING ────────────────────────────────────────────────

def _log_norm(value, floor):
    """
    Log-normalise a value against a floor minimum.
    Returns 0-1. Used for volume and OI so that BTC/ETH don't dominate linearly.
    """
    if not value or value <= floor:
        return 0.0
    return min(math.log(value / floor) / math.log(1000), 1.0)


def _change_score(change_pct):
    """
    Bell-curve score for 24h absolute price change percentage.
    Peak score (1.0) at 5–10% move.
    Scores taper off below 3% (low momentum) and above 15% (overextended).
    Hard cut at <0.3% or >20% is applied before this function is called.
    """
    abs_change = abs(change_pct)
    if abs_change < 3.0:
        # Low momentum zone: 0.3–3% → score 0.0–0.5
        return (abs_change - 0.3) / 2.7 * 0.5
    elif abs_change <= 10.0:
        # Sweet spot: 3–10% → score 0.5–1.0
        return 0.5 + (abs_change - 3.0) / 7.0 * 0.5
    elif abs_change <= 15.0:
        # Cooling off: 10–15% → score 1.0–0.5
        return 1.0 - (abs_change - 10.0) / 5.0 * 0.5
    else:
        # Overextended: 15–20% → score 0.5–0.0
        return 0.5 - (abs_change - 15.0) / 5.0 * 0.5


def ticker_prefilter(tickers):
    """
    Scores all USDT linear tickers using only get_all_tickers data (zero extra API calls).

    Hard cuts (coin eliminated entirely):
      - Symbol does not end in USDT
      - Symbol is in BLACKLISTED_PAIRS (e.g. BTCUSDT — min order size too
        large for this bot's micro position sizing)
      - Price < MIN_PRICE (dust)
      - 24h turnover < MIN_VOLUME_24H
      - OI value < MIN_OI_VALUE
      - |24h change| < MIN_CHANGE_PCT (dead/ranging)
      - |24h change| > MAX_CHANGE_PCT (crash/pump)
      - No valid bid1/ask1 prices

    Scoring weights (sum = 1.0):
      35% — 24h volume (log-normalised against $30M floor)
      35% — 24h change % (bell curve, peak at 5-10%)
      20% — open interest value (log-normalised against $5M floor)
      10% — spread tightness from bid1/ask1 (tighter = higher score)

    Returns sorted list of (ticker_dict, pre_score) tuples, best first.
    """
    scored = []

    for t in tickers:
        symbol = t.get("symbol", "")
        if not symbol.endswith("USDT"):
            continue
        if symbol in BLACKLISTED_PAIRS:
            continue

        # ── Hard cuts ────────────────────────────────────────────────────────
        try:
            price      = float(t.get("lastPrice", 0) or 0)
            turnover   = float(t.get("turnover24h", 0) or 0)
            oi_value   = float(t.get("openInterestValue", 0) or 0)
            change_pct = float(t.get("price24hPcnt", 0) or 0) * 100
            bid1       = float(t.get("bid1Price", 0) or 0)
            ask1       = float(t.get("ask1Price", 0) or 0)
        except (ValueError, TypeError):
            continue

        if price < MIN_PRICE:
            continue
        if turnover < MIN_VOLUME_24H:
            continue
        if oi_value < MIN_OI_VALUE:
            continue
        if abs(change_pct) < MIN_CHANGE_PCT:
            continue
        if abs(change_pct) > MAX_CHANGE_PCT:
            continue
        if bid1 <= 0 or ask1 <= 0 or ask1 <= bid1:
            continue

        # ── Scoring ──────────────────────────────────────────────────────────
        vol_score    = _log_norm(turnover, MIN_VOLUME_24H)
        change_score = _change_score(change_pct)
        oi_score     = _log_norm(oi_value, MIN_OI_VALUE)
        spread_pct   = (ask1 - bid1) / ask1 * 100
        # Spread: 0% → 1.0, MAX_SPREAD_PCT → 0.0, beyond cap → 0.0
        spread_score = max(0.0, 1.0 - spread_pct / MAX_SPREAD_PCT)

        pre_score = (
            vol_score    * 0.35 +
            change_score * 0.35 +
            oi_score     * 0.20 +
            spread_score * 0.10
        )

        scored.append((t, round(pre_score, 4)))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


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

        best_bid   = float(ob["b"][0][0])
        best_ask   = float(ob["a"][0][0])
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

def _detect_breakout(vol_spike, ema9, ema21, above_vwap, regime):
    if vol_spike is None or vol_spike < 2.5:
        return None
    if ema9 is None or ema21 is None or above_vwap is None:
        return None
    if regime == "BULLISH" and ema9 > ema21 and above_vwap:
        return "LONG"
    if regime == "BEARISH" and ema9 < ema21 and not above_vwap:
        return "SHORT"
    return None


def composite_score(adx_15, vol_spike, bb_intensity, rsi, adx_5m=None,
                    regime="CHOPPY", ema9=None, ema21=None, above_vwap=None):
    """
    Normalized weighted score 0-1.
    Base weights (no 5m data): ADX 0.30 | Volume spike 0.25 | BB squeeze 0.25 | RSI neutrality 0.20
    With 5m ADX: weights scale down proportionally to make room for a 0.20 bonus, keeping total = 1.0.

    When REGIME_BONUS_ENABLED is True, an extra bonus is added for coins whose
    short-term trend (EMA9/21 stack + VWAP position) aligns with the BTC regime
    direction.  This favours coins already moving the way the bot will trade.
    """
    adx_norm    = min(max((adx_15 - 18) / 42, 0), 1) if adx_15 else 0
    vol_norm    = min(max((vol_spike - 1) / 4, 0), 1) if vol_spike else 0
    bb_norm     = bb_intensity
    rsi_norm    = max(0, 1 - abs(rsi - 50) / 50) if rsi else 0
    adx_5m_norm = min(max((adx_5m - 15) / 35, 0), 1) if adx_5m else 0

    if adx_5m_norm > 0:
        score = (
            adx_norm    * 0.24 +
            vol_norm    * 0.20 +
            bb_norm     * 0.20 +
            rsi_norm    * 0.16 +
            adx_5m_norm * 0.20
        )
    else:
        score = (
            adx_norm * 0.35 +
            vol_norm * 0.25 +
            bb_norm  * 0.25 +
            rsi_norm * 0.15
        )

    # ── Regime-directional bonus ────────────────────────────────────────────
    if REGIME_BONUS_ENABLED and regime != "CHOPPY":
        bonus = 0.0
        ema_ok = ema9 is not None and ema21 is not None
        vwap_ok = above_vwap is not None

        if regime == "BULLISH":
            if ema_ok and ema9 > ema21:
                bonus += 0.05
            if vwap_ok and above_vwap:
                bonus += 0.05
        elif regime == "BEARISH":
            if ema_ok and ema9 < ema21:
                bonus += 0.05
            if vwap_ok and not above_vwap:
                bonus += 0.05

        score += min(bonus, REGIME_BONUS_MAX)

    # ── Breakout bonus (v4) ──────────────────────────────────────────────
    breakout = _detect_breakout(vol_spike, ema9, ema21, above_vwap, regime)
    if breakout:
        score += BREAKOUT_BONUS_MAX

    return round(score, 4)


# ── ANALYZE COIN ──────────────────────────────────────────────────────────────

def analyze_coin(symbol, regime="CHOPPY"):
    # ── Fetch 15m first — needed for gate 2 (ATR) ─────────────────────────
    time.sleep(0.2)   # pace after gate1 orderbook call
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

    # Gate 2: volatility — bail before fetching more data if ATR is out of range
    ok, atr_result = gate2_volatility(atr_15, close)
    if not ok:
        log_skip(symbol, "gate2", atr_result)
        return None, "gate2"

    # Pace before firing two more kline calls inside build_snapshot (15m already fetched)
    time.sleep(0.3)

    # ── Gate 2 passed — fetch remaining timeframes and run full snapshot ───
    # Pass c15 so build_snapshot doesn't re-fetch the 15m candles we already have
    try:
        snap = analysis.build_snapshot(symbol, c15=c15)
    except Exception as e:
        print(f"    ⚠️  {symbol} snapshot failed: {e}")
        return None, "api_error"

    # Gate 3: trend clarity
    ok, adx_result = gate3_trend(snap["adx_15m"], snap["adx_1h"])
    if not ok:
        log_skip(symbol, "gate3", adx_result)
        return None, "gate3"

    score = composite_score(snap["adx_15m"], snap["vol_spike"],
                            snap["bb_squeeze_intensity"], snap["rsi_15m"],
                            snap["adx_5m"],
                            regime=regime,
                            ema9=snap.get("ema9_15m"),
                            ema21=snap.get("ema21_15m"),
                            above_vwap=snap.get("above_vwap"))

    return {
        "symbol":       symbol,
        "close":        snap["close"],
        "open_15m":     snap["open_15m"],
        "score":        score,
        # Trend
        "adx_15m":      snap["adx_15m"],
        "adx_1h":       snap["adx_1h"],
        "adx_5m":       snap["adx_5m"],
        # Momentum
        "rsi_15m":      snap["rsi_15m"],
        "rsi_1h":       snap["rsi_1h"],
        "ema9_15m":     snap["ema9_15m"],
        "ema21_15m":    snap["ema21_15m"],
        "ema20_1h":     snap["ema20_1h"],
        "ema50_1h":     snap["ema50_1h"],
        # Volatility
        "atr_15m":      snap["atr_15m"],
        "atr_pct":      atr_result,
        # Volume
        "vol_spike":    snap["vol_spike"],
        # BB
        "bb_upper":     snap["bb_upper"],
        "bb_lower":     snap["bb_lower"],
        "bb_squeeze_intensity": snap["bb_squeeze_intensity"],
        # VWAP
        "vwap_15m":     snap["vwap_15m"],
        "above_vwap":   snap["above_vwap"],
        # Structure
        "swing_highs":  snap["swing_highs"],
        "swing_lows":   snap["swing_lows"],
        # Raw candles — carried through so selector.py can reuse this exact
        # snapshot instead of re-fetching klines for the winning coin.
        "candles_15m":  snap["candles_15m"],
        # Breakout detection (v4) — carried for momentum entry mode routing
        "breakout_dir": _detect_breakout(snap["vol_spike"], snap.get("ema9_15m"),
                                          snap.get("ema21_15m"), snap.get("above_vwap"),
                                          regime),
    }, "passed"


# ── MAIN ──────────────────────────────────────────────────────────────────────

def run():
    btc = get_btc_regime()
    print()

    # ── BTC regime quality: skip cycle if BTC itself has no trend ────────
    if MIN_BTC_ADX > 0 and btc.get("adx_1h") not in (None, "N/A"):
        try:
            btc_adx = float(btc["adx_1h"])
            if btc_adx < MIN_BTC_ADX:
                print(f"⛔  BTC ADX 1h = {btc_adx} < {MIN_BTC_ADX} — "
                      f"no macro trend, skipping cycle.\n")
                output = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "btc": btc,
                    "coins": [],
                    "skipped_reason": f"BTC ADX {btc_adx} below {MIN_BTC_ADX}",
                }
                with open(SCREENER_OUTPUT, "w") as f:
                    json.dump(output, f, indent=2)
                return []
        except (ValueError, TypeError):
            pass  # N/A or unparseable — proceed

    if btc["regime"] == "CHOPPY":
        print("⚠️   BTC is CHOPPY — screening anyway, Gemini will decide.\n")
    else:
        print(f"✅  Regime: {btc['regime']}\n")

    print("🔍  Fetching tickers …")
    tickers = exchange.get_all_tickers()

    # ── Ticker pre-filter + scoring (zero extra API calls) ────────────────
    prescored = ticker_prefilter(tickers)
    print(f"    {len(tickers)} total → {len(prescored)} passed pre-filter "
          f"(volume, OI, change, spread, dust)\n")

    if not prescored:
        print("⛔  No coins survived pre-filter. Market conditions unusual.\n")
        return []

    # Show top pre-filter candidates for transparency
    print(f"    Top pre-filter candidates:")
    for t, ps in prescored[:10]:
        sym        = t["symbol"]
        chg        = float(t.get("price24hPcnt", 0) or 0) * 100
        vol        = float(t.get("turnover24h", 0) or 0) / 1_000_000
        oi         = float(t.get("openInterestValue", 0) or 0) / 1_000_000
        bid1       = float(t.get("bid1Price", 0) or 0)
        ask1       = float(t.get("ask1Price", 0) or 0)
        spread_pct = (ask1 - bid1) / ask1 * 100 if ask1 > 0 else 0
        print(f"      {sym:<14} pre={ps:.3f}  chg={chg:+.1f}%  "
              f"vol=${vol:.0f}M  oi=${oi:.0f}M  spread={spread_pct:.3f}%")
    print()

    results = []
    gate1_fail = gate2_fail = gate3_fail = gate_data_fail = 0
    passed_gate1 = 0

    print(f"    Running 3-gate filter + scoring …\n")

    for t, pre_score in prescored:
        symbol  = t["symbol"]
        vol_24h = float(t.get("turnover24h", 0))
        try:
            ok, reason = gate1_liquidity(symbol, vol_24h)
            if not ok:
                gate1_fail += 1
                log_skip(symbol, "gate1", reason)
                time.sleep(0.4)
                continue

            passed_gate1 += 1
            coin, fail_reason = analyze_coin(symbol, btc["regime"])
            if coin is None:
                if fail_reason == "gate2":
                    gate2_fail += 1
                elif fail_reason == "gate3":
                    gate3_fail += 1
                else:
                    gate_data_fail += 1
                    log_skip(symbol, "data", fail_reason)
                time.sleep(0.4)
                continue

            results.append(coin)
            time.sleep(0.4)
        except Exception as e:
            print(f"    ❌  {symbol} unexpected error: {e}")
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    top = results[:TOP_N]

    # ── Minimum score filter: if the top coin is below the floor, skip ────
    if top and top[0]["score"] < MIN_SCREENER_SCORE:
        print(f"\n⛔  Top coin score {top[0]['score']} below minimum "
              f"{MIN_SCREENER_SCORE} — skipping cycle (no quality candidates).")
        top = []

    passed = len(results)
    print(f"  Gate results:")
    print(f"    Passed pre-filter  : {len(prescored)}")
    print(f"    Passed Gate 1      : {passed_gate1}")
    print(f"    Passed Gate 2      : {passed_gate1 - gate2_fail - gate_data_fail}")
    print(f"    Passed Gate 3      : {passed_gate1 - gate2_fail - gate_data_fail - gate3_fail}")
    print(f"    Passed all gates   : {passed}")
    print()

    output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "btc":       btc,
        "coins":     top,
    }

    with open(SCREENER_OUTPUT, "w") as f:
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
    print(f"📝  Gate skips appended to gate_skip_log.csv\n")

    return top


if __name__ == "__main__":
    run()
