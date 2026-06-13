"""
indicators.py — Shared module for technical analysis indicators.
"""

import math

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
