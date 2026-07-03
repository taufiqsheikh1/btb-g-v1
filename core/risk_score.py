"""
risk_score.py — Reversal risk score for open positions.

Computes a 0.0–1.0 score indicating how likely the current position
is about to reverse.  Used by pm.py to dynamically adjust grid spacing
and TP placement: higher risk → wider DCA spacing (Gridient), sooner exits.

Two entry points:
  - calculate_reversal_risk(candles, position_state, indicators_data)
    Pure computation — no I/O.  Takes data already fetched by the caller.

  - fetch_and_compute_risk()
    Full pipeline for the looper.  Fetches exchange data, computes score.
    Returns (score, signals, position_summary) or (None, {}, None).
"""

import json
import time
from core import exchange, indicators
from paths import DECISION


# ── Public API: pure computation ─────────────────────────────────────────────

def calculate_reversal_risk(candles, position_state, indicators_data):
    """
    Pure computation — no I/O.

    Args:
        candles: list of 15m OHLCV dicts (chronological, latest last).
        position_state: dict with keys:
            - side: "Buy" or "Sell"
            - entry_price: float
            - mark_price: float (current price)
            - btc_regime_at_entry: str or None
        indicators_data: dict with keys:
            - atr: float
            - rsi: float
            - vol_spike: float
            - swing_highs: list[float]
            - swing_lows: list[float]
            - current_btc_regime: str or None

    Returns:
        (score: float 0.0–1.0, signals: dict[str, str])
    """
    score = 0.0
    signals = {}

    ok, detail = _structure_break(candles, position_state, indicators_data)
    if ok:
        score += 0.40
    signals["structure_break"] = detail

    ok, detail = _volume_confirm(candles, position_state, indicators_data)
    if ok:
        score += 0.25
    signals["volume"] = detail

    ok, detail = _momentum_confirm(candles, position_state, indicators_data)
    if ok:
        score += 0.20
    signals["momentum"] = detail

    ok, detail = _regime_flip(position_state, indicators_data)
    if ok:
        score += 0.15
    signals["regime"] = detail

    return min(score, 1.0), signals


# ── Public API: full fetch + compute (for looper.py) ─────────────────────────

def fetch_and_compute_risk():
    """
    Full pipeline: fetch position from exchange, latest candles, BTC regime,
    compute indicators, and return reversal risk score.

    Returns:
        (score_0_to_1, signals_dict, position_summary_dict)
        or (None, {}, None) on failure.
    """
    # 1. Get active position
    try:
        positions = exchange.get_positions()
    except Exception as e:
        print(f"  ⚠️  risk_score: cannot fetch positions: {e}")
        return None, {}, None

    if not positions:
        return None, {}, None

    pos = positions[0]
    symbol = pos.get("symbol")
    side = pos.get("side")
    entry_price = float(pos.get("avgPrice") or pos.get("entryPrice") or 0)
    mark_price = float(pos.get("markPrice") or 0)

    if not symbol or not side or entry_price <= 0:
        return None, {}, None

    # 2. Fetch 15m candles
    try:
        c15 = exchange.get_klines(symbol, "15", limit=60)
        time.sleep(0.15)
    except Exception as e:
        print(f"  ⚠️  risk_score: cannot fetch {symbol} candles: {e}")
        return None, {}, None

    # 3. Compute indicators
    closes = [c["close"] for c in c15]
    atr = indicators.calc_atr(c15) or (mark_price * 0.005)
    rsi = indicators.calc_rsi(closes)
    vol_spike = indicators.calc_volume_spike(c15)
    s_highs, s_lows = indicators.swing_levels(c15)

    # 4. Get BTC regime
    current_regime = _fetch_btc_regime()

    # 5. Get entry regime from decision.json
    entry_regime = None
    try:
        with open(DECISION) as f:
            d = json.load(f)
        entry_regime = d.get("btc_regime")
    except Exception:
        pass

    position_state = {
        "side": side,
        "entry_price": entry_price,
        "mark_price": mark_price,
        "btc_regime_at_entry": entry_regime,
    }

    indicators_data = {
        "atr": atr,
        "rsi": rsi,
        "vol_spike": vol_spike,
        "swing_highs": s_highs,
        "swing_lows": s_lows,
        "current_btc_regime": current_regime,
    }

    score, signals = calculate_reversal_risk(c15, position_state, indicators_data)

    position_summary = {
        "symbol": symbol,
        "side": side,
        "entry_price": entry_price,
        "mark_price": mark_price,
        "atr": atr,
    }

    return score, signals, position_summary


# ── Sub-signal checks ────────────────────────────────────────────────────────

def _structure_break(candles, pos, ind):
    """+0.40: price broke nearest swing level and held."""
    if len(candles) < 4:
        return False, "insufficient candles"
    side = pos.get("side", "Buy")
    mark = pos.get("mark_price") or candles[-1]["close"]
    closes = [c["close"] for c in candles[-4:]]

    if side == "Buy":
        lows = ind.get("swing_lows", [])
        relevant = [l for l in lows if l < mark]
        if not relevant:
            return False, "no swing lows below mark"
        nearest = max(relevant)
        below = sum(1 for c in closes if c < nearest)
        if below >= 3:
            return True, f"close {below}/4 below swing low {round(nearest,6)}"
        return False, f"close {below}/4 below swing low {round(nearest,6)}"
    else:
        highs = ind.get("swing_highs", [])
        relevant = [h for h in highs if h > mark]
        if not relevant:
            return False, "no swing highs above mark"
        nearest = min(relevant)
        above = sum(1 for c in closes if c > nearest)
        if above >= 3:
            return True, f"close {above}/4 above swing high {round(nearest,6)}"
        return False, f"close {above}/4 above swing high {round(nearest,6)}"


def _volume_confirm(candles, pos, ind):
    """+0.25: volume confirms adverse move."""
    vol = ind.get("vol_spike", 1.0)
    if vol >= 1.3:
        return True, f"vol_spike {vol}x"
    return False, f"vol_spike {vol}x < 1.3x"


def _momentum_confirm(candles, pos, ind):
    """+0.20: RSI aligns with adverse price move (no divergence)."""
    if len(candles) < 6:
        return False, "insufficient candles"
    rsi = ind.get("rsi", 50)
    side = pos.get("side", "Buy")
    closes = [c["close"] for c in candles[-5:]]

    if side == "Buy":
        declining = closes[-1] < closes[0]
        if not declining:
            return False, "price not declining"
        if rsi < 45:
            return True, f"RSI {rsi} confirms decline"
        return False, f"RSI {rsi} diverges from decline"
    else:
        rising = closes[-1] > closes[0]
        if not rising:
            return False, "price not rising"
        if rsi > 55:
            return True, f"RSI {rsi} confirms rise"
        return False, f"RSI {rsi} diverges from rise"


def _regime_flip(pos, ind):
    """+0.15: BTC regime flipped against the trade direction."""
    entry_regime = pos.get("btc_regime_at_entry")
    current_regime = ind.get("current_btc_regime")
    if not entry_regime or not current_regime:
        return False, "regime data unavailable"
    if entry_regime == current_regime:
        return False, f"regime stable ({entry_regime})"
    side = pos.get("side", "Buy")
    if side == "Buy" and current_regime == "BEARISH":
        return True, f"flipped {entry_regime}→{current_regime} against LONG"
    if side == "Sell" and current_regime == "BULLISH":
        return True, f"flipped {entry_regime}→{current_regime} against SHORT"
    return False, f"flipped {entry_regime}→{current_regime} (neutral for {side})"


# ── BTC regime fetch (lightweight, for risk computation only) ────────────────

def _fetch_btc_regime():
    """
    Determine current BTC regime using 1h candles only (lighter than the
    screener's version which also fetches 4h).  Returns "BULLISH", "BEARISH",
    "CHOPPY", or None on failure.
    """
    try:
        c1h = exchange.get_klines("BTCUSDT", "60", limit=100)
        closes = [c["close"] for c in c1h]
        ema20 = indicators.calc_ema(closes, 20)
        ema50 = indicators.calc_ema(closes, 50)
        rsi = indicators.calc_rsi(closes)
        adx = indicators.calc_adx(c1h)
    except Exception:
        return None

    if None in (ema20, ema50, rsi, adx):
        return None

    price = closes[-1]
    bull = bear = 0
    if ema20 > ema50:
        bull += 1
    else:
        bear += 1
    if rsi > 52:
        bull += 1
    elif rsi < 48:
        bear += 1
    if price > ema20:
        bull += 1
    else:
        bear += 1

    if adx <= 20:
        return "CHOPPY"
    if bull >= 2:
        return "BULLISH"
    if bear >= 2:
        return "BEARISH"
    return "CHOPPY"
