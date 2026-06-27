"""
analysis.py — Shared market snapshot builder.

Fetches candles for a symbol across all relevant timeframes and computes
the full suite of technical indicators used by both the screener (for
scoring) and selector (for trade selection).

Usage:
    from analysis import build_snapshot
    snap = build_snapshot("SUIUSDT")
    # snap["close"], snap["rsi_15m"], snap["atr_15m"], snap["candles_15m"], ...
"""

import time
from core import exchange, indicators


def build_snapshot(symbol, c15=None):
    """
    Fetches 15m, 1h candles (and 5m if available) for `symbol` and returns
    a unified indicator dict.

    c15: optional pre-fetched 15m candle list. If provided, skips the 15m
         API call (saves one request and avoids redundant fetches in the screener).

    Raises RuntimeError (from exchange.get_klines) if API calls fail after retries.
    Returns None for any indicator that can't be computed from available data.

    Keys returned:
        close, open_15m, rsi_15m, rsi_1h,
        ema9_15m, ema21_15m, ema20_1h, ema50_1h,
        atr_15m, atr_pct,
        vwap_15m, above_vwap,
        bb_upper, bb_lower,
        bb_squeeze_intensity,
        vol_spike,
        swing_highs, swing_lows,
        adx_15m, adx_1h, adx_5m,
        candles_15m   ← raw candle list (15m OHLCV, used by pm for indicator context)
    """
    # ── 15m — primary timeframe ───────────────────────────────────────────────
    if c15 is None:
        c15 = exchange.get_klines(symbol, "15", limit=120)
        time.sleep(0.2)
    closes_15 = [c["close"] for c in c15]
    close     = closes_15[-1]
    open_15   = c15[-1]["open"]

    # ── 1h — trend confirmation ───────────────────────────────────────────────
    c1h       = exchange.get_klines(symbol, "60", limit=100)
    closes_1h = [c["close"] for c in c1h]

    time.sleep(0.2)

    # ── 5m — short-term momentum (optional; degrade gracefully if unavailable) ─
    try:
        c5m = exchange.get_klines(symbol, "5", limit=60)
    except Exception as e:
        print(f"  ⚠️  {symbol} 5m kline fetch failed (non-fatal): {e}")
        c5m = []

    # ── Indicators ────────────────────────────────────────────────────────────
    atr_15   = indicators.calc_atr(c15)
    atr_pct  = round(atr_15 / close * 100, 4) if atr_15 and close else None

    rsi_15   = indicators.calc_rsi(closes_15)
    rsi_1h   = indicators.calc_rsi(closes_1h)

    ema9_15  = indicators.calc_ema(closes_15, 9)
    ema21_15 = indicators.calc_ema(closes_15, 21)
    ema20_1h = indicators.calc_ema(closes_1h, 20)
    ema50_1h = indicators.calc_ema(closes_1h, 50)

    adx_15   = indicators.calc_adx(c15)
    adx_1h   = indicators.calc_adx(c1h)
    adx_5m   = indicators.calc_adx(c5m) if c5m else None

    vwap     = indicators.calc_vwap(c15)
    bb_mid, bb_upper, bb_lower = indicators.calc_bollinger(closes_15)
    bb_int   = indicators.bb_squeeze_intensity(closes_15)
    vol_spike = indicators.calc_volume_spike(c15)
    s_highs, s_lows = indicators.swing_levels(c15)

    def r(v, digits=8):
        return round(v, digits) if v is not None else None

    return {
        # Price
        "close":                close,
        "open_15m":             open_15,
        # RSI
        "rsi_15m":              rsi_15,
        "rsi_1h":               rsi_1h,
        # EMA
        "ema9_15m":             r(ema9_15),
        "ema21_15m":            r(ema21_15),
        "ema20_1h":             r(ema20_1h),
        "ema50_1h":             r(ema50_1h),
        # ATR
        "atr_15m":              r(atr_15),
        "atr_pct":              atr_pct,
        # ADX
        "adx_15m":              adx_15,
        "adx_1h":               adx_1h,
        "adx_5m":               adx_5m,
        # VWAP
        "vwap_15m":             r(vwap),
        "above_vwap":           (close > vwap) if vwap else None,
        # Bollinger
        "bb_upper":             r(bb_upper),
        "bb_lower":             r(bb_lower),
        "bb_squeeze_intensity": bb_int,
        # Volume
        "vol_spike":            vol_spike,
        # Structure
        "swing_highs":          s_highs,
        "swing_lows":           s_lows,
        # Raw candles (15m OHLCV — used by pm for indicator refresh)
        "candles_15m":          c15,
    }
