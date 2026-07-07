"""
entry.py — Multi-timeframe trend entry for backtesting.

Three layers stacked from highest to lowest timeframe:
  4h EMA50/200 + ADX   →  macro trend (weeks-months)
  1h EMA20/50          →  intermediate trend (days)
  15m                  →  entry timing (hours)

Multiple entry modes available via ENTRY_MODE config:
  "momentum" — EMA9/21 crossover + VWAP (original)
  "rsi_gate" — momentum + RSI filter (skip overbought/oversold)
  "pullback" — pullback to EMA21/VWAP within trend
  "rsi_dip"  — RSI pullback in trend direction
"""

import math
from core import indicators
from backtest import config as cfg

DURATION_TIERS = [
    {"name": "scalp",  "rom_target": 25.0, "min_rom": 15.0,
     "atr_move_min": 0.5, "atr_move_max": 1.5, "est_minutes": 15},
    {"name": "short",  "rom_target": 35.0, "min_rom": 20.0,
     "atr_move_min": 1.5, "atr_move_max": 3.0, "est_minutes": 60},
    {"name": "swing",  "rom_target": 50.0, "min_rom": 30.0,
     "atr_move_min": 3.0, "atr_move_max": None, "est_minutes": 240},
]
TIER_UPGRADE_THRESHOLD = 1.5
MIN_ORDER_VALUE = 5.1
MAX_LEVERAGE = 20

_MIN_4H = 210
_MIN_1H = 50
_MIN_15M = 50


def run(candles_15m, order_size_usd, candles_1h=None, candles_4h=None, candles_btc_1h=None, candles_1m=None):
    # trend_scalp uses 1m candles instead of 15m for entry timing
    use_1m = cfg.ENTRY_MODE == "trend_scalp"
    primary_candles = candles_1m if use_1m else candles_15m

    if use_1m and (not candles_1m or len(candles_1m) < 20):
        return None
    if not use_1m and len(candles_15m) < _MIN_15M:
        return None

    # --- 4h macro trend ---
    h4_trend = None
    if cfg.ENTRY_4H_TREND_FILTER and candles_4h and len(candles_4h) >= _MIN_4H:
        closes_4h = [c["close"] for c in candles_4h]
        ema50_4h = indicators.calc_ema(closes_4h, 50)
        ema200_4h = indicators.calc_ema(closes_4h, 200)
        adx_4h = indicators.calc_adx(candles_4h)
        if None not in (ema50_4h, ema200_4h, adx_4h):
            if adx_4h >= cfg.ENTRY_4H_ADX_MIN:
                h4_trend = "BULLISH" if ema50_4h > ema200_4h else "BEARISH"

    # --- 1h intermediate trend ---
    if not candles_1h or len(candles_1h) < _MIN_1H:
        return None

    closes_1h = [c["close"] for c in candles_1h]
    ema20_1h = indicators.calc_ema(closes_1h, 20)
    ema50_1h = indicators.calc_ema(closes_1h, 50)
    if ema20_1h is None or ema50_1h is None:
        return None

    h1_trend = "BULLISH" if ema20_1h > ema50_1h else "BEARISH"

    # 1h RSI gate — skip if intermediate trend is overextended
    if not use_1m:
        rsi_1h = indicators.calc_rsi(closes_1h)
        if rsi_1h is not None:
            if h1_trend == "BULLISH" and rsi_1h > cfg.ENTRY_1H_RSI_LONG_MAX:
                return None
            if h1_trend == "BEARISH" and rsi_1h < cfg.ENTRY_1H_RSI_SHORT_MIN:
                return None

    # 1h trend strength — skip if EMA20 is too close to EMA50 (weakening trend)
    if not use_1m and cfg.ENTRY_1H_TREND_MIN_ATR:
        atr_1h = indicators.calc_atr(candles_1h)
        if atr_1h is not None and atr_1h > 0:
            ema_distance = abs(ema20_1h - ema50_1h)
            if ema_distance < cfg.ENTRY_1H_TREND_MIN_ATR * atr_1h:
                return None

    # 4h price support — don't enter if recent price is on the wrong side of 4h EMA50
    if not use_1m and cfg.ENTRY_4H_PRICE_FILTER and h4_trend is not None:
        closes_4h_local = [c["close"] for c in candles_4h]
        ema50_4h_local = indicators.calc_ema(closes_4h_local, 50)
        last_4h_close = closes_4h_local[-1]
        if ema50_4h_local is not None:
            if h1_trend == "BULLISH" and last_4h_close < ema50_4h_local:
                return None
            if h1_trend == "BEARISH" and last_4h_close > ema50_4h_local:
                return None

    # --- BTC regime filter — don't trade against BTC ---
    if not use_1m and candles_btc_1h and len(candles_btc_1h) >= _MIN_1H:
        btc_closes = [c["close"] for c in candles_btc_1h]
        btc_ema20 = indicators.calc_ema(btc_closes, 20)
        btc_ema50 = indicators.calc_ema(btc_closes, 50)
        btc_rsi = indicators.calc_rsi(btc_closes)
        btc_adx = indicators.calc_adx(candles_btc_1h)
        if None not in (btc_ema20, btc_ema50, btc_rsi, btc_adx):
            btc_price = btc_closes[-1]
            btc_bull = sum([
                btc_ema20 > btc_ema50,
                btc_rsi > 52,
                btc_price > btc_ema20,
            ])
            btc_bear = sum([
                btc_ema20 < btc_ema50,
                btc_rsi < 48,
                btc_price < btc_ema20,
            ])
            btc_regime = "BULLISH" if btc_bull >= 2 else "BEARISH" if btc_bear >= 2 else None
            if btc_regime is not None:
                if h1_trend == "BULLISH" and btc_regime == "BEARISH":
                    return None
                if h1_trend == "BEARISH" and btc_regime == "BULLISH":
                    return None

    # --- Primary time frame indicators ---
    closes = [c["close"] for c in primary_candles]
    entry_price = closes[-1]

    ema9 = indicators.calc_ema(closes, 9)
    vwap = indicators.calc_vwap(primary_candles)
    atr = indicators.calc_atr(primary_candles) or (entry_price * 0.005)
    rsi = indicators.calc_rsi(closes)

    if not use_1m:
        ema21 = indicators.calc_ema(closes, 21)
        if None in (ema9, ema21, vwap, atr) or atr <= 0:
            return None
    elif None in (ema9, vwap, atr) or atr <= 0:
        return None

    # 4h price extension — skip if price is too far from 4h EMA50 (not for trend_scalp)
    if not use_1m and cfg.ENTRY_4H_EXTENSION_PCT and h4_trend is not None:
        closes_4h_ext = [c["close"] for c in candles_4h]
        ema50_4h_ext = indicators.calc_ema(closes_4h_ext, 50)
        if ema50_4h_ext is not None and ema50_4h_ext > 0:
            pct_from_ema = abs(entry_price - ema50_4h_ext) / ema50_4h_ext * 100
            if pct_from_ema > cfg.ENTRY_4H_EXTENSION_PCT:
                return None

    # --- Determine direction via selected entry mode ---
    mode = cfg.ENTRY_MODE
    direction = None

    if mode == "trend_scalp":
        direction = _mode_trend_scalp(h4_trend, h1_trend, entry_price, rsi)
    elif mode == "momentum":
        direction = _mode_momentum(h1_trend, h4_trend, ema9, ema21, entry_price, vwap)
    elif mode == "rsi_gate":
        direction = _mode_momentum(h1_trend, h4_trend, ema9, ema21, entry_price, vwap)
        direction = _apply_rsi_gate(direction, rsi)
    elif mode == "pullback":
        direction = _mode_pullback(h1_trend, h4_trend, ema9, ema21, entry_price, vwap, atr)
    elif mode == "rsi_dip":
        direction = _mode_rsi_dip(h1_trend, h4_trend, ema9, ema21, entry_price, rsi)
    else:
        direction = _mode_momentum(h1_trend, h4_trend, ema9, ema21, entry_price, vwap)

    if direction is None:
        return None

    # --- TP and leverage ---
    atr_dist = getattr(cfg, "TP_ATR_DISTANCE", 1.2)
    tp_pullback = getattr(cfg, "TP_PULLBACK_PCT", 15.0)
    # trend_scalp: use 15m ATR so TP is wide enough to survive micro-noise
    if use_1m and candles_15m and len(candles_15m) >= 14:
        tp_atr = indicators.calc_atr(candles_15m) or atr
    else:
        tp_atr = atr
    tp_distance = tp_atr * atr_dist
    pullback = tp_distance * tp_pullback / 100.0

    if direction == "LONG":
        raw_tp = entry_price + tp_distance
        tp = round(raw_tp - pullback, 4)
    else:
        raw_tp = entry_price - tp_distance
        tp = round(raw_tp + pullback, 4)

    if direction == "LONG" and tp <= entry_price:
        tp = entry_price + atr * 0.5
    elif direction == "SHORT" and tp >= entry_price:
        tp = entry_price - atr * 0.5

    move_pct = abs(tp - entry_price) / entry_price
    leverage, rom_pct, tier_name = _resolve_leverage(move_pct, order_size_usd)

    return {
        "symbol": cfg.SYMBOL,
        "direction": direction,
        "entry": round(entry_price, 4),
        "tp": round(tp, 4),
        "raw_tp": round(raw_tp, 4),
        "leverage": leverage,
        "margin_size_usd": order_size_usd,
        "move_pct": round(move_pct * 100, 4),
        "rom_pct": rom_pct,
        "duration_tier": tier_name,
        "valid": True,
    }


def _resolve_trend(h1_trend, h4_trend, desired):
    """Check if h1_trend matches desired, and h4_trend doesn't block it.
    When ENTRY_4H_TREND_FILTER is on, h4_trend must be set (ADX high enough)."""
    if h1_trend != desired:
        return False
    if cfg.ENTRY_4H_TREND_FILTER and h4_trend is None:
        return False
    if h4_trend is not None and h4_trend != desired:
        return False
    return True


def _mode_momentum(h1_trend, h4_trend, ema9, ema21, price, vwap):
    """Original: EMA9/21 crossover + price vs VWAP."""
    m15_bullish = ema9 > ema21 and price > vwap
    m15_bearish = ema9 < ema21 and price < vwap

    if _resolve_trend(h1_trend, h4_trend, "BULLISH") and m15_bullish:
        return "LONG"
    if _resolve_trend(h1_trend, h4_trend, "BEARISH") and m15_bearish:
        return "SHORT"
    return None


def _apply_rsi_gate(direction, rsi):
    """Filter out overbought LONGs and oversold SHORTs."""
    if direction is None or rsi is None:
        return direction
    if direction == "LONG" and rsi > cfg.ENTRY_RSI_LONG_MAX:
        return None
    if direction == "SHORT" and rsi < cfg.ENTRY_RSI_SHORT_MIN:
        return None
    return direction


def _mode_pullback(h1_trend, h4_trend, ema9, ema21, price, vwap, atr):
    """
    Enter on pullback to VWAP while trend structure remains intact.

    LONG: EMA9 > EMA21 (uptrend alive), price dipped to/below VWAP,
          and is within ENTRY_PULLBACK_MAX_ATR × ATR of VWAP.
    SHORT: mirror image.
    """
    max_dist = atr * cfg.ENTRY_PULLBACK_MAX_ATR

    if _resolve_trend(h1_trend, h4_trend, "BULLISH"):
        if ema9 > ema21 and price <= vwap + max_dist and price >= vwap - max_dist:
            return "LONG"

    if _resolve_trend(h1_trend, h4_trend, "BEARISH"):
        if ema9 < ema21 and price >= vwap - max_dist and price <= vwap + max_dist:
            return "SHORT"

    return None


def _mode_rsi_dip(h1_trend, h4_trend, ema9, ema21, price, rsi):
    """
    Enter when RSI dips into pullback zone within an intact trend.

    LONG: EMA9 > EMA21 (trend alive), RSI between 30-50 (dipped from overbought).
    SHORT: EMA9 < EMA21, RSI between 50-70 (popped from oversold).
    """
    if rsi is None:
        return None

    if _resolve_trend(h1_trend, h4_trend, "BULLISH"):
        if ema9 > ema21 and 30 <= rsi <= 50:
            return "LONG"

    if _resolve_trend(h1_trend, h4_trend, "BEARISH"):
        if ema9 < ema21 and 50 <= rsi <= 70:
            return "SHORT"

    return None


def _mode_trend_scalp(h4_trend, h1_trend, entry_price, rsi):
    """
    Enter on 1-minute pullback in multi-day trend direction.

    Multi-day trend direction is determined by 4h EMA50/200 + ADX (h4_trend).
    If 4h trend is unclear (ADX < 20), fall back to 1h EMA20/50 trend.

    LONG: Trend is bullish → enter when 1m RSI dips below threshold
          (pullback within uptrend). No h1/h4 agreement required.
    SHORT: mirror image.
    """
    if rsi is None:
        return None

    # Determine direction: 4h trend primary, 1h fallback
    if h4_trend is not None:
        trend_dir = h4_trend
    elif cfg.ENTRY_4H_TREND_FILTER:
        return None  # 4h filter on but no ADX confirmation
    else:
        trend_dir = h1_trend

    if trend_dir is None:
        return None

    if trend_dir == "BULLISH" and rsi < cfg.ENTRY_1M_RSI_DIP:
        return "LONG"

    if trend_dir == "BEARISH" and rsi > cfg.ENTRY_1M_RSI_POP:
        return "SHORT"

    return None


def _resolve_leverage(move_pct, order_size_usd):
    atr_distance = getattr(cfg, "TP_ATR_DISTANCE", 1.2)

    viable = []
    for tier in DURATION_TIERS:
        lo = tier["atr_move_min"]
        hi = tier["atr_move_max"]
        if not (atr_distance >= lo and (hi is None or atr_distance < hi)):
            continue

        raw_lev = tier["rom_target"] / (move_pct * 100)
        min_lev = math.ceil(MIN_ORDER_VALUE / order_size_usd) if order_size_usd > 0 else 1
        lev = max(raw_lev, min_lev)
        lev = min(lev, MAX_LEVERAGE)
        lev = max(int(math.floor(lev)), 1)
        achieved = round(move_pct * lev * 100, 2)

        if achieved < tier["min_rom"]:
            continue

        viable.append({
            **tier,
            "leverage": lev,
            "achieved_rom": achieved,
            "rom_per_min": round(achieved / tier["est_minutes"], 4),
        })

    if not viable:
        raw_lev = 25.0 / (move_pct * 100) if move_pct > 0 else MAX_LEVERAGE
        min_lev = math.ceil(MIN_ORDER_VALUE / order_size_usd) if order_size_usd > 0 else 1
        lev = max(raw_lev, min_lev)
        lev = min(lev, MAX_LEVERAGE)
        lev = max(int(math.floor(lev)), 1)
        achieved = round(move_pct * lev * 100, 2)
        return lev, achieved, "fallback"

    viable.sort(key=lambda t: t["est_minutes"])
    chosen = viable[0]

    for candidate in viable[1:]:
        improvement = candidate["rom_per_min"] / chosen["rom_per_min"] if chosen["rom_per_min"] > 0 else 0
        if improvement >= TIER_UPGRADE_THRESHOLD:
            chosen = candidate

    return chosen["leverage"], chosen["achieved_rom"], chosen["name"]
