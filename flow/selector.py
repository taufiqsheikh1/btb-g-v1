"""
selector.py — Algo trade selector.

Reads screener output, picks the best coin and direction using pure
deterministic logic, runs a battery of entry-quality gates, sizes
leverage to a fixed return-on-margin target, and writes decision.json
for order.py to consume.

No AI calls. No redundant exchange calls — this module reuses the
indicator snapshot the screener already computed for the winning coin
(same cycle, seconds old) instead of re-fetching candles. The only new
calls made here are: wallet balance, instrument info (once — its result
is carried forward in decision.json so order.py doesn't re-fetch it),
and a single orderbook call for direction when BTC regime is CHOPPY.

Decision logic:
  Coin       : top composite score from screener (already ranked, with
               blacklisted pairs excluded at the screener pre-filter)
  Direction  : BTC regime → BULLISH=LONG, BEARISH=SHORT,
               CHOPPY=orderbook imbalance tiebreak (or skipped entirely
               if SKIP_CHOPPY_REGIME is on)
  Entry      : current close (from the screener's snapshot)
  Raw TP     : nearest swing high/low beyond MIN_TP_ATR_MULT x ATR,
               falling back to BB band then 1.2x ATR
  Safe TP    : raw TP pulled TP_PULLBACK_PCT % closer to entry
               (protects against price reversing just before the level)
  Leverage   : solved to hit ROM_TARGET_PCT exactly on the safe-TP move,
               clamped to the symbol's max leverage
  Gates      : candle-body extension, RSI extreme, required volume spike,
               VWAP proximity, structural-level proximity, RoM floor,
               confidence floor -- any failure is a hard SKIP
  Confidence : 0-100 from 7 indicator alignment checks

Run standalone:
    python3 -m flow.selector
"""

import json
import math
import time
import os
from datetime import datetime, timezone
import config
from core import exchange
from paths import SCREENER_OUTPUT, DECISION, PULLBACK_TRACKER

# ── CONSTANTS ──────────────────────────────────────────────────────────────────

MIN_TP_ATR_MULT  = 0.8    # Raw TP must be at least this many ATRs from entry
MIN_RR           = 1.5    # Raw TP / ATR floor before confidence penalty
MIN_CONFIDENCE   = 55      # Confidence floor for normal (regime-aligned) trades
MIN_CONF_COUNTER = 70      # Confidence floor when direction fights BTC macro
MIN_ORDER_VALUE  = 5.1     # Bybit minimum notional per order in USD

# Entry-quality gate thresholds (see core/selector plan)
CANDLE_BODY_ATR_MULT  = 0.7    # Skip if current candle body already this many ATRs deep
RSI_OVERBOUGHT        = 72     # Skip LONG if RSI above this
RSI_OVERSOLD          = 28     # Skip SHORT if RSI below this
MIN_VOL_SPIKE         = 1.3    # Hard floor -- below this, volume doesn't confirm the move
VWAP_PROXIMITY_ATR    = 0.5    # Entry must be within this many ATRs of VWAP
STRUCT_PROXIMITY_ATR  = 0.4    # Entry must be within this many ATRs of a swing level

# ── DURATION TIERS ─────────────────────────────────────────────────────────────
# Each tier defines the expected trade duration and the ROM target that makes
# it worthwhile for that duration.  The selector scores every viable tier and
# picks the shortest one unless a longer tier's time-adjusted return is
# significantly better (TIER_UPGRADE_THRESHOLD).
#
#  name          : display label
#  rom_target    : desired ROM% for this tier (overrides ROM_TARGET_PCT if chosen)
#  min_rom       : minimum acceptable ROM% (overrides MIN_ROM_PCT if chosen)
#  atr_move_min  : safe-TP must be at least this many ATRs from entry to qualify
#  atr_move_max  : safe-TP must be at most this many ATRs from entry to qualify
#                  (None = no upper bound — swing tier has no ceiling)
#  est_minutes   : typical duration used to compute ROM-per-minute score
#
DURATION_TIERS = [
    {
        "name":        "scalp",
        "rom_target":  25.0,   # Lower ROM is fine — it arrives fast
        "min_rom":     15.0,
        "atr_move_min": 0.5,   # < ~0.5 ATR moves are noise, not scalps
        "atr_move_max": 1.5,   # Scalp lives within 1.5 ATRs
        "est_minutes":  15,    # One 15m candle
    },
    {
        "name":        "short",
        "rom_target":  35.0,
        "min_rom":     20.0,
        "atr_move_min": 1.5,
        "atr_move_max": 3.0,
        "est_minutes":  60,    # ~1 hour
    },
    {
        "name":        "swing",
        "rom_target":  50.0,
        "min_rom":     30.0,
        "atr_move_min": 3.0,
        "atr_move_max": None,  # No ceiling
        "est_minutes":  240,   # ~4 hours
    },
]

# How much better (in ROM-per-minute) a longer tier must be to displace a
# shorter one.  1.5 = longer tier must deliver 50% more ROM per minute.
TIER_UPGRADE_THRESHOLD = 1.5

# Read from config with safe fallbacks
TP_PULLBACK_PCT     = float(getattr(config, "TP_PULLBACK_PCT",     15.0))
MIN_ROM_PCT         = float(getattr(config, "MIN_ROM_PCT",         20.0))
ROM_TARGET_PCT      = float(getattr(config, "ROM_TARGET_PCT",      35.0))
SKIP_CHOPPY_REGIME  = bool(getattr(config, "SKIP_CHOPPY_REGIME",   False))
BLACKLISTED_PAIRS   = set(getattr(config, "BLACKLISTED_PAIRS",     ["BTCUSDT"]))

# ── Entry quality improvements ────────────────────────────────────────────────
PULLBACK_ENTRY_ENABLED     = bool(getattr(config, "PULLBACK_ENTRY_ENABLED", True))
ADX_DIRECTIONAL_CONFIDENCE = bool(getattr(config, "ADX_DIRECTIONAL_CONFIDENCE", True))

# Pullback entry: max distance (in ATR units) to place the limit order below/above current close
PULLBACK_MAX_ATR            = 0.3
# Pullback entry: if current close is within this ATR distance of VWAP/EMA21, don't pull back
PULLBACK_SKIP_NEAR_ATR      = 0.15
# Pullback entry: don't place limit below the nearest swing level minus this safety margin
PULLBACK_SWING_BUFFER_ATR   = 0.05

# TP recency: swing levels older than this many 15m candles are considered stale
TP_LEVEL_MAX_AGE_CANDLES    = 30
# TP recency: if a stale level is selected, pull the TP back extra (fraction of TP_PULLBACK_PCT)
TP_STALE_EXTRA_PULLBACK     = 0.50  # 50% more pullback beyond the normal pullback

# Directional confidence: ADX points when EMA9/21 stack fights the trade direction
CONF_ADX_STRONG_AGAINST     = 5    # ADX > 25 but EMA stack opposes direction
CONF_ADX_WEAK_AGAINST       = 3    # ADX 18-25 but EMA stack opposes direction

# ── v4: Multi-mode entry ──────────────────────────────────────────────────────
# Entry mode toggles (config.py — what the bot should try)
MOMENTUM_ENTRY_ENABLED  = bool(getattr(config, "MOMENTUM_ENTRY_ENABLED",  True))
PULLBACK_ENTRY_ENABLED  = bool(getattr(config, "PULLBACK_ENTRY_ENABLED",  True))
RANGE_REVERSAL_ENABLED  = bool(getattr(config, "RANGE_REVERSAL_ENABLED",  True))
PULLBACK_MAX_WAIT_TICKS = int(getattr(config, "PULLBACK_MAX_WAIT_TICKS", 2))

# Thresholds are hardcoded — the screener already scores coin quality.
# The bot derives when to enter from data it already computes.
__MOMENTUM_VOL_SPIKE_MIN       = 2.0
__MOMENTUM_ADX_MIN             = 25
__MOMENTUM_RSI_MIN_LONG        = 55
__MOMENTUM_RSI_MAX_LONG        = 72
__MOMENTUM_RSI_MAX_SHORT       = 45
__MOMENTUM_RSI_MIN_SHORT       = 28
__MOMENTUM_VWAP_ATR_MIN        = 0.1
__MOMENTUM_CANDLE_BODY_ATR_MIN = 0.3
__MOMENTUM_TP_ATR              = 0.8
__RANGE_REVERSAL_RSI_OVERSOLD   = 38
__RANGE_REVERSAL_RSI_OVERBOUGHT = 62
__RANGE_REVERSAL_BB_TOLERANCE   = 0.15


# ── DIRECTION ──────────────────────────────────────────────────────────────────

def _ob_direction(symbol):
    """Single orderbook call → LONG / SHORT / None (neutral)."""
    try:
        ob      = exchange.get_orderbook(symbol, limit=10)
        bid_vol = sum(float(b[1]) for b in ob.get("b", []))
        ask_vol = sum(float(a[1]) for a in ob.get("a", []))
        total   = bid_vol + ask_vol
        if total == 0:
            return None
        ratio = bid_vol / total
        if ratio > 0.54:
            return "LONG"
        if ratio < 0.46:
            return "SHORT"
        return None
    except Exception:
        return None


def resolve_direction(regime, symbol):
    """
    Returns (direction, source_note) or (None, note) if CHOPPY trading is
    disabled via config.
    BULLISH → LONG, BEARISH → SHORT, CHOPPY → orderbook or default LONG.
    """
    if regime == "BULLISH":
        return "LONG",  "BTC regime BULLISH"
    if regime == "BEARISH":
        return "SHORT", "BTC regime BEARISH"
    if SKIP_CHOPPY_REGIME:
        return None, "BTC regime CHOPPY -- skipped (SKIP_CHOPPY_REGIME enabled)"
    ob = _ob_direction(symbol)
    if ob:
        return ob, "orderbook imbalance (CHOPPY regime)"
    return "LONG", "default (neutral OB in CHOPPY regime)"


# ── ENTRY-QUALITY GATES ────────────────────────────────────────────────────────

def check_candle_body(direction, snap, atr):
    """
    Gate 1 -- reject if the current (still-forming) 15m candle is already
    a large momentum candle in the trade's direction. Buying/selling into
    an already-extended candle means chasing a move that may be done by
    the time the limit order fills.
    Returns (ok, reason).
    """
    open_, close = snap.get("open_15m"), snap.get("close")
    if open_ is None or not atr:
        return True, "candle body check skipped (no open_15m/atr)"
    body = abs(close - open_)
    if direction == "LONG" and close > open_ and body > atr * CANDLE_BODY_ATR_MULT:
        return False, f"current candle already extended {round(body/atr,2)}x ATR in LONG direction"
    if direction == "SHORT" and close < open_ and body > atr * CANDLE_BODY_ATR_MULT:
        return False, f"current candle already extended {round(body/atr,2)}x ATR in SHORT direction"
    return True, "candle body ok"


def check_rsi_extreme(direction, snap):
    """Gate 3 -- reject entries at RSI extremes (statistically likely to pause/reverse)."""
    rsi = snap.get("rsi_15m")
    if rsi is None:
        return True, "RSI unavailable -- check skipped"
    if direction == "LONG" and rsi > RSI_OVERBOUGHT:
        return False, f"RSI {rsi} overbought (> {RSI_OVERBOUGHT})"
    if direction == "SHORT" and rsi < RSI_OVERSOLD:
        return False, f"RSI {rsi} oversold (< {RSI_OVERSOLD})"
    return True, f"RSI {rsi} ok"


def check_volume_spike(snap):
    """Gate 6 -- require real participation behind the move, not just a score bonus."""
    vol = snap.get("vol_spike")
    if vol is None:
        return True, "volume spike unavailable -- check skipped"
    if vol < MIN_VOL_SPIKE:
        return False, f"volume spike {vol}x below required {MIN_VOL_SPIKE}x"
    return True, f"volume spike {vol}x ok"


def check_vwap_proximity(direction, entry, snap, atr):
    """
    Gate 2 -- reject if price is far from VWAP. Entries far from VWAP tend
    to be momentum chases that mean-revert before continuing.
    """
    vwap = snap.get("vwap_15m")
    if not vwap or not atr:
        return True, "VWAP proximity check skipped (no vwap/atr)"
    dist_atr = abs(entry - vwap) / atr
    if direction == "LONG" and entry > vwap and dist_atr > VWAP_PROXIMITY_ATR:
        return False, f"entry {round(dist_atr,2)}x ATR above VWAP -- momentum chase"
    if direction == "SHORT" and entry < vwap and dist_atr > VWAP_PROXIMITY_ATR:
        return False, f"entry {round(dist_atr,2)}x ATR below VWAP -- momentum chase"
    return True, f"entry {round(dist_atr,2)}x ATR from VWAP ok"


def check_structural_proximity(direction, entry, snap, atr):
    """
    Gate 5 -- reject if entry isn't anchored near a swing level. An entry
    sitting in open air between two levels lacks a structural reason to
    hold or continue.
    """
    if not atr:
        return True, "structural proximity check skipped (no atr)"
    levels = snap.get("swing_lows", []) if direction == "LONG" else snap.get("swing_highs", [])
    if not levels:
        return True, "no swing levels available -- check skipped"
    nearest = min(levels, key=lambda l: abs(entry - l))
    dist_atr = abs(entry - nearest) / atr
    if dist_atr > STRUCT_PROXIMITY_ATR:
        return False, (
            f"entry {round(dist_atr,2)}x ATR from nearest "
            f"{'swing low' if direction == 'LONG' else 'swing high'} -- no structural anchor"
        )
    return True, f"entry {round(dist_atr,2)}x ATR from structure ok"


# ── TP SELECTION ───────────────────────────────────────────────────────────────

def _is_swing_level_stale(level, candles_15m, atr):
    """
    Return True if `level` was last touched more than TP_LEVEL_MAX_AGE_CANDLES
    candles ago.  Levels from the distant past are less likely to act as real
    support/resistance today.
    """
    if not candles_15m or not atr:
        return True  # Can't verify → assume stale, fall through to BB/ATR
    tolerance = atr * 0.10
    newest_index = -1
    for i, c in enumerate(reversed(candles_15m)):
        if abs(c["high"] - level) < tolerance or abs(c["low"] - level) < tolerance:
            newest_index = i
            break
    if newest_index < 0:
        return True
    return newest_index > TP_LEVEL_MAX_AGE_CANDLES


def _filter_stale_levels(levels, candles_15m, atr):
    """Return only levels that are not stale (touched recently)."""
    if not levels:
        return []
    return [l for l in levels if not _is_swing_level_stale(l, candles_15m, atr)]


def _above(price, levels, min_dist):
    """Nearest level strictly above price + min_dist."""
    c = [l for l in levels if l > price + min_dist]
    return min(c) if c else None

def _below(price, levels, min_dist):
    """Nearest level strictly below price - min_dist."""
    c = [l for l in levels if l < price - min_dist]
    return max(c) if c else None


def select_raw_tp(entry, direction, snap):
    """
    Returns (raw_tp, source_label).
    Priority: swing level → BB band → 1.2x ATR fallback.
    Swing levels older than TP_LEVEL_MAX_AGE_CANDLES candles are filtered out.
    """
    atr      = snap.get("atr_15m") or (entry * 0.005)
    min_dist = atr * MIN_TP_ATR_MULT
    candles  = snap.get("candles_15m", [])

    if direction == "LONG":
        fresh_highs = _filter_stale_levels(snap.get("swing_highs", []), candles, atr)
        tp = _above(entry, fresh_highs, min_dist)
        if tp:
            return tp, f"swing high {tp}"
        bb = snap.get("bb_upper")
        if bb and bb > entry + min_dist:
            return bb, f"BB upper {bb}"
        tp = round(entry + atr * 1.2, 8)
        return tp, f"ATR x1.2 fallback"
    else:
        fresh_lows = _filter_stale_levels(snap.get("swing_lows", []), candles, atr)
        tp = _below(entry, fresh_lows, min_dist)
        if tp:
            return tp, f"swing low {tp}"
        bb = snap.get("bb_lower")
        if bb and bb < entry - min_dist:
            return bb, f"BB lower {bb}"
        tp = round(entry - atr * 1.2, 8)
        return tp, f"ATR x1.2 fallback"


def apply_tp_pullback(entry, raw_tp, direction):
    """
    Pull the TP TP_PULLBACK_PCT % of the way back toward entry.
    This gives price room to reverse slightly before the structural level
    without the trade missing its exit.

    Example: entry=1000, raw_tp=1020 (2% move), pullback=15%
      safe_tp = 1020 - (1020-1000) x 0.15 = 1020 - 3 = 1017
    """
    move  = abs(raw_tp - entry)
    pull  = move * (TP_PULLBACK_PCT / 100.0)
    if direction == "LONG":
        return round(entry + move - pull, 8)
    else:
        return round(entry - move + pull, 8)


# ── PULLBACK ENTRY ─────────────────────────────────────────────────────────────

def compute_pullback_entry(direction, snap, atr):
    """
    Compute a limit entry price that targets a pullback toward fair value
    instead of entering at the current close.

    For LONG: target the midpoint between VWAP and EMA21, clamped to [close - 0.3 ATR,
              nearest swing low + 0.05 ATR].  Only applied when both VWAP and EMA21
              are below the current close (i.e. price is extended, waiting on a dip).
    For SHORT: mirror above (target above close, clamped to nearest swing high).

    Returns (entry_price, source_label).  If pullback isn't applicable (VWAP/EMA
    missing or already near current price), returns the current close unchanged.
    """
    close = snap.get("close")
    vwap  = snap.get("vwap_15m")
    e21   = snap.get("ema21_15m")
    if not vwap or not e21 or not atr:
        return close, "current close (no VWAP/EMA data)"

    if direction == "LONG":
        if vwap >= close or e21 >= close:
            return close, "current close (VWAP/EMA21 above price, no dip to buy)"
        mid = (vwap + e21) / 2
        if (close - mid) < atr * PULLBACK_SKIP_NEAR_ATR:
            return close, "current close (already near VWAP/EMA)"
        target = max(mid, close - atr * PULLBACK_MAX_ATR)
        lows = snap.get("swing_lows", [])
        if lows:
            nearest_low = max(l for l in lows if l < close) if any(l < close for l in lows) else None
            if nearest_low:
                floor = nearest_low + atr * PULLBACK_SWING_BUFFER_ATR
                target = max(target, floor)
        if target >= close:
            return close, "current close (pullback target above entry)"
        return round(target, 8), f"pullback ${target:.6f} (VWAP/EMA dip)"
    else:
        if vwap <= close or e21 <= close:
            return close, "current close (VWAP/EMA21 below price, no rip to sell)"
        mid = (vwap + e21) / 2
        if (mid - close) < atr * PULLBACK_SKIP_NEAR_ATR:
            return close, "current close (already near VWAP/EMA)"
        target = min(mid, close + atr * PULLBACK_MAX_ATR)
        highs = snap.get("swing_highs", [])
        if highs:
            nearest_high = min(h for h in highs if h > close) if any(h > close for h in highs) else None
            if nearest_high:
                ceiling = nearest_high - atr * PULLBACK_SWING_BUFFER_ATR
                target = min(target, ceiling)
        if target <= close:
            return close, "current close (pullback target below entry)"
        return round(target, 8), f"pullback ${target:.6f} (VWAP/EMA rip)"


# ── MOMENTUM ENTRY (v4) ────────────────────────────────────────────────────────

def compute_momentum_entry(direction, snap, atr):
    close  = snap.get("close")
    vwap   = snap.get("vwap_15m")
    rsi    = snap.get("rsi_15m")
    vol    = snap.get("vol_spike")
    adx    = snap.get("adx_15m")
    open_  = snap.get("open_15m")

    if not all([close, vwap, rsi is not None, vol is not None, adx is not None, open_ is not None]):
        return None, "missing indicator data for momentum check"

    if vol < __MOMENTUM_VOL_SPIKE_MIN:
        return None, f"vol spike {vol}x < {__MOMENTUM_VOL_SPIKE_MIN}x"
    if adx < __MOMENTUM_ADX_MIN:
        return None, f"ADX {adx} < {__MOMENTUM_ADX_MIN}"

    body = abs(close - open_)
    if body < atr * __MOMENTUM_CANDLE_BODY_ATR_MIN:
        return None, f"candle body {round(body/atr,2)}x ATR < {__MOMENTUM_CANDLE_BODY_ATR_MIN}x"

    if direction == "LONG":
        if close < open_:
            return None, "candle body not bullish"
        if rsi > __MOMENTUM_RSI_MAX_LONG:
            return None, f"RSI {rsi} > {__MOMENTUM_RSI_MAX_LONG} (overbought)"
        if rsi < __MOMENTUM_RSI_MIN_LONG:
            return None, f"RSI {rsi} < {__MOMENTUM_RSI_MIN_LONG} (weak momentum)"
        vwap_dist = (close - vwap) / atr
        if vwap_dist < __MOMENTUM_VWAP_ATR_MIN:
            return None, f"price only {round(vwap_dist,2)}x ATR above VWAP (need {__MOMENTUM_VWAP_ATR_MIN}x)"
        return close, f"momentum @ ${close:.6f} ({round(vwap_dist,2)}x ATR above VWAP, vol {vol}x)"
    else:
        if close > open_:
            return None, "candle body not bearish"
        if rsi < __MOMENTUM_RSI_MIN_SHORT:
            return None, f"RSI {rsi} < {__MOMENTUM_RSI_MIN_SHORT} (oversold)"
        if rsi > __MOMENTUM_RSI_MAX_SHORT:
            return None, f"RSI {rsi} > {__MOMENTUM_RSI_MAX_SHORT} (weak momentum)"
        vwap_dist = (vwap - close) / atr
        if vwap_dist < __MOMENTUM_VWAP_ATR_MIN:
            return None, f"price only {round(vwap_dist,2)}x ATR below VWAP (need {__MOMENTUM_VWAP_ATR_MIN}x)"
        return close, f"momentum @ ${close:.6f} ({round(vwap_dist,2)}x ATR below VWAP, vol {vol}x)"


# ── RANGE REVERSAL ENTRY (v4) ──────────────────────────────────────────────────

def compute_range_reversal_entry(direction, snap, atr):
    close    = snap.get("close")
    bb_lower = snap.get("bb_lower")
    bb_upper = snap.get("bb_upper")
    vwap     = snap.get("vwap_15m")
    rsi      = snap.get("rsi_15m")

    if not all([close, bb_lower, bb_upper, vwap, rsi is not None]):
        return None, "missing indicator data for reversal check"

    tolerance = atr * _RANGE_REVERSAL_BB_TOLERANCE

    if direction == "LONG":
        if close > bb_lower + tolerance:
            return None, f"price not near BB lower (dist {round((close - bb_lower) / atr, 2)}x ATR)"
        if rsi > _RANGE_REVERSAL_RSI_OVERSOLD:
            return None, f"RSI {rsi} > {_RANGE_REVERSAL_RSI_OVERSOLD} (not oversold)"
        if close >= vwap:
            return None, "price already above VWAP (missed the reversal)"
        return close, f"reversal LONG @ ${close:.6f} (near BB lower, RSI {rsi})"
    else:
        if close < bb_upper - tolerance:
            return None, f"price not near BB upper (dist {round((bb_upper - close) / atr, 2)}x ATR)"
        if rsi < _RANGE_REVERSAL_RSI_OVERBOUGHT:
            return None, f"RSI {rsi} < {_RANGE_REVERSAL_RSI_OVERBOUGHT} (not overbought)"
        if close <= vwap:
            return None, "price already below VWAP (missed the reversal)"
        return close, f"reversal SHORT @ ${close:.6f} (near BB upper, RSI {rsi})"


# ── PULLBACK TIMEOUT TRACKING (v4) ─────────────────────────────────────────────

def _load_pullback_tracker():
    try:
        with open(PULLBACK_TRACKER) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"symbol": None, "started_at": 0, "screener_adx": None}


def _save_pullback_tracker(symbol, adx):
    state = {"symbol": symbol, "started_at": time.time(), "screener_adx": adx}
    with open(PULLBACK_TRACKER, "w") as f:
        json.dump(state, f)


def _clear_pullback_tracker():
    try:
        os.remove(PULLBACK_TRACKER)
    except FileNotFoundError:
        pass


# ── CONFIDENCE ─────────────────────────────────────────────────────────────────

def score_confidence(direction, snap):
    """
    0-100 from 7 indicator alignment checks.

    Points:
      ADX 15m > 25          20 pts  (10 pts if 18-25)
        — When ADX_DIRECTIONAL_CONFIDENCE is enabled, full points only if
          the coin's EMA9/21 stack also supports the trade direction.
          Strong ADX against the direction = only 5 pts (3 weak).
      RSI momentum aligned  20 pts  (10 pts partial)
      EMA9/21 stack         15 pts
      Price vs VWAP         15 pts
      Volume spike > 1.5x   15 pts  (8 pts if 1.2-1.5x)
      BB squeeze > 0.3      10 pts  (5 pts if 0.1-0.3)
      1h EMA stack           5 pts
    Max = 100
    """
    s = 0

    # ── ADX (directional when enabled) ───────────────────────────────────
    adx = snap.get("adx_15m")
    e9  = snap.get("ema9_15m")
    e21 = snap.get("ema21_15m")
    ema_aligned = (e9 and e21 and
                   ((direction == "LONG" and e9 > e21) or
                    (direction == "SHORT" and e9 < e21)))

    if ADX_DIRECTIONAL_CONFIDENCE:
        if adx and adx > 25:
            s += 20 if ema_aligned else CONF_ADX_STRONG_AGAINST
        elif adx and adx > 18:
            s += 10 if ema_aligned else CONF_ADX_WEAK_AGAINST
    else:
        if adx and adx > 25:   s += 20
        elif adx and adx > 18: s += 10

    rsi = snap.get("rsi_15m")
    if rsi:
        if   direction == "LONG"  and rsi > 50: s += 20
        elif direction == "SHORT" and rsi < 50: s += 20
        elif direction == "LONG"  and rsi > 45: s += 10
        elif direction == "SHORT" and rsi < 55: s += 10

    if e9 and e21:
        if   direction == "LONG"  and e9 > e21: s += 15
        elif direction == "SHORT" and e9 < e21: s += 15

    above = snap.get("above_vwap")
    if above is not None:
        if   direction == "LONG"  and above:     s += 15
        elif direction == "SHORT" and not above: s += 15

    vol = snap.get("vol_spike")
    if vol and vol > 1.5:   s += 15
    elif vol and vol > 1.2: s += 8

    bbi = snap.get("bb_squeeze_intensity", 0)
    if bbi > 0.3:   s += 10
    elif bbi > 0.1: s += 5

    e20h = snap.get("ema20_1h")
    e50h = snap.get("ema50_1h")
    if e20h and e50h:
        if   direction == "LONG"  and e20h > e50h: s += 5
        elif direction == "SHORT" and e20h < e50h: s += 5

    return min(s, 100)


# ── LEVERAGE + MARGIN ──────────────────────────────────────────────────────────

def resolve_leverage(move_pct, max_leverage, order_size_usd):
    """
    Solve leverage to hit ROM_TARGET_PCT on the anticipated safe-TP move.

      leverage = ROM_TARGET_PCT / (move_pct x 100)

    Smaller moves need more leverage to be worth the same return; larger
    moves need less. Clamped to [1, symbol max leverage]. Also bumped up
    if needed so order notional clears Bybit's minimum.

    Returns (leverage, achieved_rom_pct, clamped_low, clamped_high).
    """
    if move_pct <= 0:
        return 1, 0.0, False, False

    raw_leverage = ROM_TARGET_PCT / (move_pct * 100)

    # Ensure notional clears the exchange minimum regardless of target ROM.
    min_needed_for_notional = math.ceil(MIN_ORDER_VALUE / order_size_usd) if order_size_usd > 0 else 1

    leverage = max(raw_leverage, min_needed_for_notional)

    clamped_low  = leverage < 1
    leverage     = max(leverage, 1)
    clamped_high = leverage > max_leverage
    leverage     = min(leverage, max_leverage)

    leverage = int(math.floor(leverage)) if leverage >= 1 else 1
    leverage = max(leverage, 1)

    achieved_rom = round(move_pct * leverage * 100, 2)
    return leverage, achieved_rom, clamped_low, clamped_high


def resolve_margin_override(leverage, order_size_usd, wallet_balance):
    """
    If even at the (possibly clamped) leverage the order value is still
    below Bybit's minimum notional, raise margin to compensate.
    Returns (order_size_usd, was_overridden).
    """
    order_value = leverage * order_size_usd
    if order_value >= MIN_ORDER_VALUE:
        return order_size_usd, False

    new_margin = round(MIN_ORDER_VALUE / leverage, 4)
    pct = round(new_margin / wallet_balance * 100, 4) if wallet_balance > 0 else 0
    print(f"    ⚠️  Order value ${round(order_value,2)} below ${MIN_ORDER_VALUE} minimum at "
          f"{leverage}x. Raising margin to ${new_margin} ({pct}% of balance).")
    return new_margin, True


# ── DURATION TIER SELECTION ────────────────────────────────────────────────────

def classify_duration_tier(move_pct, atr, entry, snap, max_leverage, order_size_usd):
    """
    Determine the best duration tier for this trade opportunity.

    Approach:
      1. For each tier, check whether the safe-TP ATR distance falls inside its
         range.  A move can straddle tiers (e.g. 1.6 ATRs qualifies for both
         'short' and, marginally, 'scalp') so we collect *all* tiers that fit.
      2. Compute leverage and achieved ROM for each qualifying tier using that
         tier's rom_target.
      3. Filter out tiers whose achieved ROM is below their min_rom, or where
         leverage would need to exceed max_leverage to reach min_rom.
      4. Score each viable tier: ROM-per-minute = achieved_rom / est_minutes.
      5. Start with the shortest (scalp) tier.  Only upgrade to the next tier
         if its ROM-per-minute is >= TIER_UPGRADE_THRESHOLD × current best.

    Returns (chosen_tier, tier_rom_target, leverage, achieved_rom, tier_analysis)
    where tier_analysis is a list of dicts for logging.
    """
    atr_distance = abs(move_pct * entry) / atr if atr > 0 else 0

    analysis = []
    viable   = []

    for tier in DURATION_TIERS:
        lo = tier["atr_move_min"]
        hi = tier["atr_move_max"]

        in_range = atr_distance >= lo and (hi is None or atr_distance < hi)

        if not in_range:
            analysis.append({**tier, "status": f"out of range ({round(atr_distance,2)} ATRs, window [{lo}, {hi or '∞'}))"}
            )
            continue

        # Solve leverage for this tier's ROM target
        if move_pct <= 0:
            analysis.append({**tier, "status": "move_pct=0, skipped"})
            continue

        raw_lev  = tier["rom_target"] / (move_pct * 100)
        min_lev  = math.ceil(MIN_ORDER_VALUE / order_size_usd) if order_size_usd > 0 else 1
        lev      = max(raw_lev, min_lev)
        clamped  = lev > max_leverage
        lev      = min(lev, max_leverage)
        lev      = max(int(math.floor(lev)), 1)
        achieved = round(move_pct * lev * 100, 2)

        rom_per_min = round(achieved / tier["est_minutes"], 4)

        entry_rec = {
            **tier,
            "atr_distance":  round(atr_distance, 2),
            "leverage":      lev,
            "achieved_rom":  achieved,
            "rom_per_min":   rom_per_min,
            "lev_clamped":   clamped,
        }

        if achieved < tier["min_rom"]:
            entry_rec["status"] = f"rom {achieved}% below min {tier['min_rom']}%"
            analysis.append(entry_rec)
            continue

        entry_rec["status"] = "viable"
        analysis.append(entry_rec)
        viable.append(entry_rec)

    if not viable:
        # No tier fits — fall back to the global ROM_TARGET_PCT settings
        return None, ROM_TARGET_PCT, None, None, analysis

    # Sort viable tiers shortest-first (already ordered in DURATION_TIERS but
    # re-sort defensively in case viable subset changed the order).
    viable.sort(key=lambda t: t["est_minutes"])

    chosen = viable[0]  # Start with scalp preference

    for candidate in viable[1:]:
        improvement = candidate["rom_per_min"] / chosen["rom_per_min"] if chosen["rom_per_min"] > 0 else 0
        if improvement >= TIER_UPGRADE_THRESHOLD:
            print(f"    ↑ Upgrading {chosen['name']} → {candidate['name']} "
                  f"({round(improvement,2)}× ROM/min improvement, "
                  f"threshold {TIER_UPGRADE_THRESHOLD}×)")
            chosen = candidate
        else:
            print(f"    ✋ Keeping {chosen['name']} over {candidate['name']} "
                  f"({round(improvement,2)}× ROM/min, need {TIER_UPGRADE_THRESHOLD}×)")

    return chosen, chosen["rom_target"], chosen["leverage"], chosen["achieved_rom"], analysis


# ── MAIN ───────────────────────────────────────────────────────────────────────

def run():
    # ── Load screener output ───────────────────────────────────────────────────────
    try:
        with open(SCREENER_OUTPUT) as f:
            data = json.load(f)
    except FileNotFoundError:
        print("❌  screener_output.json not found. Run the screener first.")
        return None

    btc    = data["btc"]
    coins  = data["coins"]
    regime = btc["regime"]

    if not coins:
        reason = "Screener returned no candidates."
        print(f"⛔  {reason}")
        _write_skip(None, None, None, None, None, None, reason)
        return None

    # ── Coin: top screener score (blacklist already excluded upstream, but ─────────
    # guard here too in case screener_output.json is stale/hand-edited) ────────────
    coins = [c for c in coins if c["symbol"] not in BLACKLISTED_PAIRS]
    if not coins:
        reason = "All screener candidates are blacklisted pairs."
        print(f"⛔  {reason}")
        _write_skip(None, None, None, None, None, None, reason)
        return None

    # ── Multi-candidate fallback (v5) ─────────────────────────────────────────────
    # Try candidates in screener-ranked order.  The screener already computed full
    # indicator snapshots for each — falling back costs zero extra API calls.
    prior_skips = []
    pb_tracker  = _load_pullback_tracker()

    entry_mode  = None
    entry       = None
    entry_src   = None
    direction   = None
    dir_src     = None

    for rank, snap in enumerate(coins, 1):
        symbol = snap["symbol"]
        close  = snap.get("close")
        atr    = snap.get("atr_15m") or (close * 0.005)

        print(f"\n{'─'*50}")
        print(f"  #{rank}  {symbol}  (score {snap['score']})")
        print(f"      ADX15={snap.get('adx_15m')}  RSI={snap.get('rsi_15m')}  "
              f"Vol={snap.get('vol_spike')}  BBsqz={snap.get('bb_squeeze_intensity')}")

        # ── Direction ──────────────────────────────────────────────────────────
        cand_dir, cand_dir_src = resolve_direction(regime, symbol)
        if cand_dir is None:
            print(f"  ⛔  {cand_dir_src}")
            prior_skips.append({"symbol": symbol, "rank": rank, "score": snap["score"],
                                "reason": cand_dir_src, "stage": "direction"})
            continue
        print(f"  Direction: {cand_dir}  ({cand_dir_src})")

        # ── Pullback tracker — reset when switching coins ───────────────────────
        if pb_tracker.get("symbol") and pb_tracker["symbol"] != symbol:
            _clear_pullback_tracker()
            pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}

        pullback_skip = False
        if pb_tracker.get("symbol") == symbol:
            since = time.time() - pb_tracker["started_at"]
            if since < PULLBACK_MAX_WAIT_TICKS * 300:
                pullback_skip = True
            else:
                _clear_pullback_tracker()
                pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}

        # ── Entry mode routing ──────────────────────────────────────────────────
        cand_mode      = None
        cand_entry     = None
        cand_entry_src = None

        # A: Momentum
        if MOMENTUM_ENTRY_ENABLED:
            e, s = compute_momentum_entry(cand_dir, snap, atr)
            if e is not None:
                cand_mode      = "momentum"
                cand_entry     = e
                cand_entry_src = s
                _clear_pullback_tracker()
                pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}

        # B: Pullback
        if cand_mode is None and PULLBACK_ENTRY_ENABLED:
            if pullback_skip:
                cand_mode      = "pullback_skip"
                cand_entry     = close
                cand_entry_src = "current close (pullback waiting — skip this tick)"
                _clear_pullback_tracker()
                pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}
            else:
                e, s = compute_pullback_entry(cand_dir, snap, atr)
                cand_mode      = "pullback"
                cand_entry     = e
                cand_entry_src = s
                if e != close:
                    _save_pullback_tracker(symbol, snap.get("adx_15m"))
                    pb_tracker = {"symbol": symbol, "started_at": time.time(),
                                  "screener_adx": snap.get("adx_15m")}
                else:
                    _clear_pullback_tracker()
                    pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}

        # C: Range reversal
        if cand_mode is None and RANGE_REVERSAL_ENABLED and regime == "CHOPPY":
            e, s = compute_range_reversal_entry(cand_dir, snap, atr)
            if e is not None:
                cand_mode      = "reversal"
                cand_entry     = e
                cand_entry_src = s

        if cand_mode is None:
            print(f"  ⛔  No entry mode qualified")
            prior_skips.append({"symbol": symbol, "rank": rank, "score": snap["score"],
                                "reason": "no entry mode qualified", "stage": "entry_mode"})
            continue

        print(f"  📥  Mode: {cand_mode.upper()} — {cand_entry_src}")

        # ── Entry-quality gates ─────────────────────────────────────────────────
        gates = [
            ("candle body",          check_candle_body(cand_dir, snap, atr)),
            ("RSI extreme",          check_rsi_extreme(cand_dir, snap)),
            ("volume spike",         check_volume_spike(snap)),
            ("VWAP proximity",       check_vwap_proximity(cand_dir, cand_entry, snap, atr)),
            ("structural proximity", check_structural_proximity(cand_dir, cand_entry, snap, atr)),
        ]
        print(f"  🚦  Gates:")
        gate_failed = False
        for gate_name, (ok, reason) in gates:
            print(f"      {'✅' if ok else '⛔'}  {gate_name}: {reason}")
            if not ok:
                prior_skips.append({"symbol": symbol, "rank": rank, "score": snap["score"],
                                    "reason": f"{gate_name}: {reason}", "stage": "gate"})
                gate_failed = True
                break

        if not gate_failed:
            # Winner — carry candidate state forward
            entry_mode   = cand_mode
            entry        = cand_entry
            entry_src    = cand_entry_src
            direction    = cand_dir
            dir_src      = cand_dir_src
            best         = snap
            winner_rank  = rank
            print(f"\n  ✅  SELECTED — candidate #{rank}: {symbol}  "
                  f"(mode: {entry_mode.upper()})")
            break
        else:
            # Gate failed — reset pullback tracker for next candidate
            _clear_pullback_tracker()
            pb_tracker = {"symbol": None, "started_at": 0, "screener_adx": None}

    # ── All candidates exhausted without a winner ───────────────────────────────
    if entry_mode is None:
        reason = (f"All {len(coins)} candidates failed modes/gates (fallback exhausted). "
                  f"Prior skips: {'; '.join(s['reason'][:60] for s in prior_skips)}")
        print(f"\n⛔  {reason}")
        _write_skip(None, None, None, None, None, None, reason,
                    candidate_rank=None, prior_skips=prior_skips)
        return None

    # ── Winning candidate — restore context for remainder of pipeline ───────────
    symbol = best["symbol"]
    close  = best["close"]
    atr    = best.get("atr_15m") or (close * 0.005)
    snap   = best
    counter_regime = (
        (regime == "BEARISH" and direction == "LONG") or
        (regime == "BULLISH" and direction == "SHORT")
    )
    print(f"  ✅  Direction: {direction}  ({dir_src})")
    if counter_regime:
        print(f"    ⚠️  Counter-regime trade -- confidence threshold raised to {MIN_CONF_COUNTER}.")

    # Winning coin data already validated — no need to print header again
    print(f"\n🚦  Entry-quality gates (all passed — candidate #{winner_rank}):")
    for gate_name in ["candle body", "RSI extreme", "volume spike", "VWAP proximity", "structural proximity"]:
        print(f"    ✅  {gate_name}")

    # ── Raw TP ─────────────────────────────────────────────────────────────────────
    if entry_mode == "momentum":
        momentum_dist = atr * __MOMENTUM_TP_ATR
        if direction == "LONG":
            raw_tp = round(entry + momentum_dist, 8)
        else:
            raw_tp = round(entry - momentum_dist, 8)
        tp_src = f"momentum TP ({__MOMENTUM_TP_ATR}x ATR)"
    elif entry_mode == "reversal":
        vwap_val = snap.get("vwap_15m", close)
        raw_tp   = round(vwap_val, 8)
        tp_src   = f"VWAP {round(vwap_val, 6)} (range reversal mean-reversion)"
    else:
        raw_tp, tp_src = select_raw_tp(entry, direction, snap)

    # Direction guard
    if not ((direction == "LONG" and raw_tp > entry) or
            (direction == "SHORT" and raw_tp < entry)):
        raw_tp = round(entry + atr * 1.2 if direction == "LONG" else entry - atr * 1.2, 8)
        tp_src = "ATR x1.2 (direction guard fallback)"
        print(f"    ⚠️  Raw TP direction invalid -- fallback: {raw_tp}")

    # ── Safe TP (pull back from structural level) ──────────────────────────────────
    safe_tp  = apply_tp_pullback(entry, raw_tp, direction)
    pull_usd = abs(raw_tp - safe_tp)
    print(f"\n📐  Raw TP : {raw_tp}  ({tp_src})")
    print(f"    Safe TP: {safe_tp}  ({TP_PULLBACK_PCT}% pullback = {round(pull_usd, 6)} away from level)")

    move_pct = abs(safe_tp - entry) / entry
    est_rr   = round(abs(safe_tp - entry) / atr, 2) if atr else 0

    # ── Wallet + sizing ────────────────────────────────────────────────────────────
    size_pct       = float(getattr(config, "ORDER_SIZE_PCT", 0.25))
    balance_info   = exchange.get_wallet_balance_usdt()
    wallet_balance = balance_info["total_wallet_balance"]
    order_size_usd = round(wallet_balance * size_pct / 100, 4)
    print(f"\n💰  Wallet: ${wallet_balance}  |  Margin: ${order_size_usd} ({size_pct}%)")

    # ── Duration tier selection + leverage ────────────────────────────────────────
    instrument_info = exchange.get_instrument_info(symbol)
    max_leverage    = instrument_info["max_leverage"]

    print(f"\n⏱️   Duration tier analysis (move = {round(move_pct*100,4)}%, "
          f"ATR dist = {round(abs(move_pct * entry) / atr, 2) if atr else '?'}×):")

    chosen_tier, tier_rom_target, tier_leverage, tier_rom, tier_analysis = \
        classify_duration_tier(move_pct, atr, entry, snap, max_leverage, order_size_usd)

    for t in tier_analysis:
        icon = "✅" if t.get("status") == "viable" else "⬜"
        print(f"    {icon}  [{t['name']:6s}]  ATR range [{t['atr_move_min']}, "
              f"{t['atr_move_max'] or '∞'}]  "
              f"ROM/min={t.get('rom_per_min','—')}  status={t['status']}")

    if chosen_tier is not None:
        # Use tier-specific leverage and ROM already computed
        leverage     = tier_leverage
        rom_pct      = tier_rom
        clamped_high = chosen_tier.get("lev_clamped", False)
        rom_target   = tier_rom_target
        print(f"\n    ✅  Chosen tier : {chosen_tier['name'].upper()}  "
              f"| leverage={leverage}x  ROM={rom_pct}%  "
              f"(target {tier_rom_target}%)")
    else:
        # Fallback: no tier matched — use global ROM_TARGET_PCT
        print(f"\n    ⚠️  No tier matched — falling back to global ROM_TARGET_PCT={ROM_TARGET_PCT}%")
        leverage, rom_pct, clamped_low, clamped_high = resolve_leverage(
            move_pct, max_leverage, order_size_usd
        )
        rom_target = ROM_TARGET_PCT

    if clamped_high:
        print(f"    ⚠️  Target leverage exceeds {symbol} max ({max_leverage}x) -- clamped.")

    order_size_usd, overridden = resolve_margin_override(leverage, order_size_usd, wallet_balance)
    order_value = round(leverage * order_size_usd, 2)

    print(f"🧮  Leverage: {leverage}x  (target RoM {rom_target}%)  |  "
          f"Move: {round(move_pct*100,4)}%  |  Achieved RoM: {rom_pct}%  |  "
          f"Order value: ${order_value}" + ("  (margin overridden)" if overridden else ""))

    # ── Profitability gate ─────────────────────────────────────────────────────────
    effective_min_rom = chosen_tier["min_rom"] if chosen_tier else MIN_ROM_PCT
    if rom_pct < effective_min_rom:
        reason = (
            f"RoM {rom_pct}% at max available leverage ({leverage}x) is below "
            f"minimum {effective_min_rom}% (tier: {chosen_tier['name'] if chosen_tier else 'fallback'}). "
            f"Not worth the risk."
        )
        print(f"\n⛔  {reason}")
        _write_skip(symbol, direction, entry, safe_tp, leverage, rom_pct, reason)
        return None

    # ── Confidence ─────────────────────────────────────────────────────────────────
    confidence = score_confidence(direction, snap)
    min_conf   = MIN_CONF_COUNTER if counter_regime else MIN_CONFIDENCE

    if est_rr < MIN_RR:
        print(f"    ⚠️  Est RR {est_rr}x below {MIN_RR}x floor -- penalising confidence -15.")
        confidence = max(0, confidence - 15)

    if confidence < min_conf:
        reason = f"Confidence {confidence}/100 below threshold {min_conf}/100."
        print(f"\n⛔  {reason}")
        _write_skip(symbol, direction, entry, safe_tp, leverage, rom_pct, reason)
        return None

    # ── Build and write decision ───────────────────────────────────────────────────
    decision = {
        "timestamp":          datetime.now(timezone.utc).isoformat(),
        "symbol":             symbol,
        "direction":          direction,
        "entry":              entry,
        "entry_source":       entry_src,
        "tp":                 safe_tp,
        "raw_tp":             raw_tp,
        "tp_source":          tp_src,
        "tp_pullback_pct":    TP_PULLBACK_PCT,
        "sl":                 0.0,
        "leverage":           leverage,
        "rom_target_pct":     rom_target,
        "leverage_clamped":   clamped_high,
        "margin_size_usd":    order_size_usd,
        "margin_overridden":  overridden,
        "order_value_usd":    order_value,
        "rom_pct":            rom_pct,
        "move_pct":           round(move_pct * 100, 4),
        "estimated_rr":       est_rr,
        "confidence":         confidence,
        "min_confidence":     min_conf,
        "btc_regime":         regime,
        "counter_regime":     counter_regime,
        "screener_score":     best["score"],
        "selection_method":   "algo",
        "verdict":            "TRADE",
        "candidate_rank":     winner_rank,
        "prior_skips":        prior_skips,
        # Duration tier
        "duration_tier":      chosen_tier["name"] if chosen_tier else "fallback",
        "tier_est_minutes":   chosen_tier["est_minutes"] if chosen_tier else None,
        "rom_per_min":        chosen_tier.get("rom_per_min") if chosen_tier else None,
        # Entry mode (v4) — momentum / pullback / reversal / pullback_skip
        "entry_mode":         entry_mode,
        # Carried forward so order.py / pm.py don't re-fetch what we already have
        "instrument_info":    instrument_info,
        "atr_15m":            atr,
        "swing_highs":        snap.get("swing_highs", []),
        "swing_lows":         snap.get("swing_lows", []),
    }

    with open(DECISION, "w") as f:
        json.dump(decision, f, indent=2)

    # ── Summary ────────────────────────────────────────────────────────────────────
    print(f"\n{'═'*54}")
    print(f"  ✅  TRADE DECISION")
    print(f"{'═'*54}")
    print(f"  Symbol     : {symbol}")
    print(f"  Direction  : {direction}  ({dir_src})")
    print(f"  Entry      : {entry}  ({entry_src})")
    print(f"  Mode       : {entry_mode.upper()}")
    print(f"  Raw TP     : {raw_tp}  ({tp_src})")
    print(f"  Safe TP    : {safe_tp}  ({TP_PULLBACK_PCT}% pullback applied)")
    print(f"  Tier       : {chosen_tier['name'].upper() if chosen_tier else 'FALLBACK'}  "
          f"(~{chosen_tier['est_minutes'] if chosen_tier else '?'} min)")
    print(f"  Leverage   : {leverage}x  (target RoM {rom_target}%)"
          + ("  (margin overridden)" if overridden else ""))
    print(f"  RoM        : {rom_pct}%  (gate: >={effective_min_rom}%)")
    print(f"  ROM/min    : {chosen_tier.get('rom_per_min') if chosen_tier else '—'}")
    print(f"  Est RR     : {est_rr}x")
    print(f"  Confidence : {confidence}/100  (threshold: {min_conf})")
    if counter_regime:
        print(f"  ⚠️  Counter-regime trade")
    print(f"{'═'*54}")
    print(f"\n✅  Saved → logs/decision.json\n")
    return decision


def _write_skip(symbol, direction, entry, tp, leverage, rom_pct, reason,
                candidate_rank=None, prior_skips=None):
    """Write a SKIP decision so order.py knows not to trade."""
    decision = {
        "timestamp":        datetime.now(timezone.utc).isoformat(),
        "verdict":          "SKIP",
        "reason":           reason,
        "symbol":           symbol,
        "direction":        direction,
        "entry":            entry,
        "tp":               tp,
        "leverage":         leverage,
        "rom_pct":          rom_pct,
        "selection_method": "algo",
        "candidate_rank":   candidate_rank,
        "prior_skips":      prior_skips or [],
    }
    with open(DECISION, "w") as f:
        json.dump(decision, f, indent=2)


if __name__ == "__main__":
    run()
