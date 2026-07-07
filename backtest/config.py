"""
Backtest configuration.
"""

SYMBOL = "DOGEUSDT"
BTC_SYMBOL = "BTCUSDT"
STARTING_BALANCE = 100.0

MAKER_FEE = 0.0001
TAKER_FEE = 0.0006
MIN_NOTIONAL = 5.0

# Instrument filters for DOGE/USDT (Bybit defaults)
SOL_MIN_QTY = 1
SOL_QTY_STEP = 1
SOL_TICK_SIZE = 0.00001
SOL_MAX_LEVERAGE = 75

# Reuse live config for strategy parameters
import config as live_cfg  # noqa: E402

ORDER_SIZE_PCT = 1.0  # override: 1% of balance per trade (was 0.25%)
GEO_RATIO = float(getattr(live_cfg, "GEO_RATIO", 1.5))
CYCLE_STOP_PCT = 20.0  # override: allow Gridient room to rescue
MAX_DCA_TIERS = int(getattr(live_cfg, "MAX_DCA_TIERS", 3))
MAX_DCA_BUDGET_PCT = float(getattr(live_cfg, "MAX_DCA_BUDGET_PCT", 15.0))
TP_PULLBACK_PCT = float(getattr(live_cfg, "TP_PULLBACK_PCT", 15.0))
TP_ORDER_TYPE = getattr(live_cfg, "TP_ORDER_TYPE", "Limit")
MIN_ROM_PCT = float(getattr(live_cfg, "MIN_ROM_PCT", 20.0))
ROM_TARGET_PCT = float(getattr(live_cfg, "ROM_TARGET_PCT", 35.0))
TIER_UPGRADE_THRESHOLD = float(getattr(live_cfg, "TIER_UPGRADE_THRESHOLD", 1.5))

# TP override for pullback testing
TP_PULLBACK_PCT = 5.0

PULLBACK_ENTRY_ENABLED = False  # backtest uses simple entry only
MOMENTUM_ENTRY_ENABLED = False
RANGE_REVERSAL_ENABLED = False
COOLDOWN_CYCLES = int(getattr(live_cfg, "COOLDOWN_CYCLES", 2))
# ── Entry strategy ──────────────────────────────────────────────────────────
# Mode: "momentum" (current EMA9/21+VWAP), "pullback" (reversion to EMA/VWAP),
#       "rsi_dip" (RSI pullback in trend), "rsi_gate" (momentum + RSI filter),
#       "trend_scalp" (1m pullback in multi-day trend direction)
ENTRY_MODE = "trend_scalp"  # try: momentum, rsi_gate, pullback, rsi_dip, trend_scalp

# 4h multi-day trend filter — EMA50/200 + ADX > 20
ENTRY_4H_TREND_FILTER = True
ENTRY_4H_ADX_MIN = 20

# RSI gate — skip overbought/oversold entries
ENTRY_RSI_LONG_MAX = 62   # skip LONG if 15m RSI > this (overbought)
ENTRY_RSI_SHORT_MIN = 38  # skip SHORT if 15m RSI < this (oversold)

# 1h RSI gate — skip if intermediate trend is overextended (loose for 1m scalping)
ENTRY_1H_RSI_LONG_MAX = 80   # skip LONG if 1h RSI > this
ENTRY_1H_RSI_SHORT_MIN = 20  # skip SHORT if 1h RSI < this

# 4h price support — don't enter if price is on the wrong side of 4h EMA50
ENTRY_4H_PRICE_FILTER = True

# 4h price extension — skip if price is too far from 4h EMA50 (mean reversion risk)
ENTRY_4H_EXTENSION_PCT = 25.0  # skip LONG if price > 25% above 4h EMA50, SHORT if < 25% below

# 1h trend strength — skip if 1h EMA20 is too close to 1h EMA50 (0 = disabled)
ENTRY_1H_TREND_MIN_ATR = 0  # disabled for high-frequency 1m scalping

# Pullback entry — max distance from entry to trend MA (as % of ATR)
ENTRY_PULLBACK_MAX_ATR = 0.3
PULLBACK_MAX_WAIT_TICKS = 0

# ── Trend scalping (1m) ────────────────────────────────────────────────────
# Multi-day trend detection uses existing 4h/1h filters.
# 1m entry: RSI dip/pop in trend direction (no VWAP - too restrictive on 1m)
ENTRY_1M_RSI_DIP = 50        # enter LONG when 1m RSI < this (dip in uptrend)
ENTRY_1M_RSI_POP = 50        # enter SHORT when 1m RSI > this (pop in downtrend)
ENTRY_1M_TICK_TIMEOUT = 5    # cancel unfilled entry after N 1m bars (5 min)
COOLDOWN_MINUTES = 5         # short cooldown for high-frequency scalping
# TP is based on 15m ATR (entry.py uses 15m ATR in trend_scalp mode)
TP_ATR_DISTANCE = 1.0        # TP = entry + 1 × 15m ATR (~0.37% scalp target)
GEMINI_MODEL = ""
GEMINI_API_KEY = ""
BYBIT_API_KEY = ""
BYBIT_API_SECRET = ""
TESTNET = False
