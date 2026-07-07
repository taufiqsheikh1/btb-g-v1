# 30-Day Backtest Results — DOGEUSDT

**Date range**: 2026-06-07 16:13 → 2026-07-07 16:12
**Symbol**: DOGEUSDT
**Data**: 43,200 1m bars (30 days), 70,365 15m bars, 17,592 1h bars, 4,398 4h bars

---

## Summary

| Metric | Value |
|--------|-------|
| Starting balance | $100.00 |
| Final balance | $102.04 |
| Total PnL | +$2.04 (+2.04%) |
| Trading cycles | 113 |
| Win rate | 96.5% |
| TP_HIT | 112 (99.1%) |
| CYCLE_STOP | 1 (0.9%) |
| FORCED_CLOSE | 0 |
| Avg trade duration | 215 min (3.6 h) |
| Shortest trade | 4 min |
| Longest trade | 2,416 min (1.7 days) |
| Gridient involvement | 92 trades (81.4%) |
| Gridient rescues | 95.7% of deployed |
| Avg DCA tiers | 2.4 |
| Max drawdown | 27.3% |
| Avg drawdown | 0.8% |

---

## Monthly breakdown

| Month | Trades | Win% | TP_HIT | CYCLE_STOP | Grid | PnL | Start | End |
|-------|--------|------|--------|------------|------|-----|-------|-----|
| June 2026 | 110 | 96.4% | 109 | 1 | 90 | -$0.94 | $100.00 | $99.06 |
| July 2026 | 3 | 100% | 3 | 0 | 2 | +$2.98 | $99.06 | $102.04 |

---

## Weekly breakdown

| Week | Range | Cycles | Win% | TP | STOP | PnL | Balance |
|------|-------|--------|------|----|------|-----|---------|
| W23 | Jun 7 | 2 | 100% | 2 | 0 | +$0.32 | $100.32 |
| W24 | Jun 8–14 | 41 | 95.1% | 40 | 1 | -$18.73 | $81.59 |
| W25 | Jun 16–17 | 14 | 85.7% | 14 | 0 | +$0.84 | $82.43 |
| W26 | Jun 23–28 | 34 | 100% | 34 | 0 | +$11.96 | $94.39 |
| W27 | Jun 29–Jul 2 | 22 | 100% | 22 | 0 | +$7.65 | $102.04 |

---

## Drawdown distribution

| Range | Count | % |
|-------|-------|---|
| 0–2% | 102 | 90.3% |
| 2–5% | 8 | 7.1% |
| 5–10% | 1 | 0.9% |
| 10–20% | 1 | 0.9% |
| 20%+ (cycle stop) | 1 | 0.9% |

---

## Trade duration distribution

| Duration | Count | % |
|----------|-------|---|
| < 30 min | 30 | 26.5% |
| 30–120 min | 21 | 18.6% |
| 2–6 h | 22 | 19.5% |
| 6–12 h | 17 | 15.0% |
| 12–24 h | 12 | 10.6% |
| 24 h+ | 11 | 9.7% |

---

## PnL distribution (all trades)

| PnL bucket | Count | % |
|------------|-------|---|
| +$3+ | 2 | 1.8% |
| +$1–3 | 4 | 3.5% |
| +$0.10–1 | 26 | 23.0% |
| +$0.01–0.10 | 73 | 64.6% |
| -$0.01–0 | 4 | 3.5% |
| -$0.01–0.10 | 4 | 3.5% |
| -$0.10–1 | 1 | 0.9% |
| -$27.96 (cycle stop) | 1 | 0.9% |

The single CYCLE_STOP loss (-$27.96) exceeds all other trades' combined PnL. Without it: +$30.00 (+30%).

---

## Pattern analysis

### Why 96.5% win rate?

1. **Multi-day trend alignment**: SHORT in 4h BEARISH trend ensures Gridient DCAs are deployed in the direction of the larger move.
2. **Geometric DCA spacing**: 1.5× geometric progression caches deeper dips efficiently.
3. **No RSI gate on Gridient**: DCAs deploy unconditionally — the multi-day trend is the only filter.
4. **Hourly TP recalibration**: TPs track the blended entry price, ensuring exits even after multiple DCA fills.
5. **20% cycle stop**: allows Gridient up to ~1.7 days to rescue.

### The single CYCLE_STOP (trade #29)

- Entry: 2026-06-11 04:25 SHORT
- Exit: 2026-06-12 20:41 (2,416 min = 1.7 days)
- PnL: -$27.96
- Drawdown: 27.3%

**Root cause**: Multi-day trend reversed. The 4h EMA50/200 cross flipped from BEARISH to BULLISH while the position was open. The reversal risk score detected this (structure break + regime flip signals) but the Gridient kept adding on the wrong side of the new trend. The 20% cycle stop eventually triggered.

This is the fundamental risk of any single-direction trend-following strategy: when the macro trend flips, the entire position is on the wrong side.

### Trade frequency

- **113 trades in 30 days** = 3.8 trades/day
- **Bottleneck**: Gridient rescues block the position for hours-to-days. While a Gridient rescue is active, no new entries can occur.
- **Peak frequency**: July 2026 (last 2 days) achieved 10 trades in 16 hours (~15/day pace) during a high-volatility regime.
- **Gaps**: June 17–23 (6 days) — no trades because the 4h trend was unclear (ADX < 20 during trend transition).

---

## Config at time of run

```python
SYMBOL = "DOGEUSDT"
ORDER_SIZE_PCT = 1.0     # 1% of balance per trade
CYCLE_STOP_PCT = 20.0    # 20% equity drop triggers exit
MAX_DCA_TIERS = 3
GEO_RATIO = 1.5
ENTRY_MODE = "trend_scalp"
ENTRY_1M_RSI_DIP = 50    # LONG if RSI < 50 in bullish trend
ENTRY_1M_RSI_POP = 50    # SHORT if RSI > 50 in bearish trend
TP_ATR_DISTANCE = 1.0    # TP = entry ± 1 × 15m ATR
DCA_MIN_DISTANCE_ATR = 0.5
MIN_TP_PROFIT_ATR = 0.3
TP_PULLBACK_PCT = 5.0
COOLDOWN_MINUTES = 5
```

---

## Known issues

1. **Trend-flip black swan**: When the 4h trend reverses mid-position, Gridient adds in the wrong direction until the 20% stop fires. This single event dominates PnL.
2. **Low trade count**: ~4/day vs 20+ target. Gridient rescues take hours, blocking new entries.
3. **Only SHORT trades**: 113 SHORT, 0 LONG. The test period was predominantly 4h BEARISH. A mixed-trend period would produce LONG entries via `ENTRY_1M_RSI_DIP`.
4. **Bug: `_recalibrate_tps` returns early** when no existing TP orders exist (line 177-178). Mitigated by `_open_or_add` always creating an initial TP on every fill.
