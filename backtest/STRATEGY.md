# Scalp+Gridient Strategy — Backtest Architecture

## Core concept

Enter a scalping position in the multi-day trend direction on 1-minute data. Take a quick profit at 15m ATR × 1.0 (~0.37%). If price reverses against the scalp, the **Gridient** — a geometric DCA rescue grid — deploys at ATR-spaced intervals, adds discounted units aligned with the trend, and exits all units with geometric take-profits when the trend resumes.

The Gridient is not a safety net. It is a normal part of every trade. 94.6% of trades involve Gridient deployment.

---

## Entry — `backtest/entry.py`

### Trend detection (3-layer stack)

| Layer | Timeframe | Indicators | Purpose |
|-------|-----------|-----------|---------|
| Macro | 4h | EMA50/200 + ADX ≥ 20 | Multi-day trend direction |
| Intermediate | 1h | EMA20/50 | Fallback trend when 4h ADX < 20 |
| Entry | 1m | RSI | Pullback/pop timing |

### Mode: `trend_scalp`

The only active entry mode. Logic in `_mode_trend_scalp()`:

1. **Trend direction**: 4h EMA50/200 + ADX ≥ 20. If ADX < 20 and `ENTRY_4H_TREND_FILTER` is on → no entry. If filter is off → fall back to 1h EMA20/50.
2. **Direction check**:
   - **BULLISH** trend + 1m RSI < `ENTRY_1M_RSI_DIP` (50) → enter LONG
   - **BEARISH** trend + 1m RSI > `ENTRY_1M_RSI_POP` (50) → enter SHORT
3. **TP**: 15m ATR × `TP_ATR_DISTANCE` (1.0), pulled back by `TP_PULLBACK_PCT` (5%) to create a safe TP.
4. **Leverage**: Duration-tiered — scalp (15 min / 25% ROM), short (1 h / 35%), swing (4 h / 50%). Shorter tiers preferred unless a longer tier's ROM-per-minute beats by 1.5×.

### Config values (current)

| Parameter | Value | Effect |
|-----------|-------|--------|
| `ENTRY_MODE` | `trend_scalp` | 1m entry only |
| `ENTRY_4H_TREND_FILTER` | True | 4h ADX must be ≥ 20 to define trend |
| `ENTRY_4H_ADX_MIN` | 20 | Minimum ADX for trend confirmation |
| `ENTRY_1M_RSI_DIP` | 50 | LONG when 1m RSI < 50 in bullish trend |
| `ENTRY_1M_RSI_POP` | 50 | SHORT when 1m RSI > 50 in bearish trend |
| `ENTRY_1M_TICK_TIMEOUT` | 5 | Cancel unfilled entry after 5 1m bars |
| `TP_ATR_DISTANCE` | 1.0 | TP = entry ± 1 × 15m ATR (~0.37%) |
| `TP_PULLBACK_PCT` | 5.0 | TP pulled back by 5% for safe fill |
| `ORDER_SIZE_PCT` | 1.0 | 1% of balance per trade |

---

## Gridient — `backtest/pm_runner.py`

### DCA grid (`_replace_grid`)

Runs every 15 minutes (or on risk-jump ≥ 0.30). Cancels existing DCA orders and re-deploys:

```
tier_gap = ATR × 0.5 × spacing_mult × GEO_RATIOⁿ

spacing_mult = 1.0 + reversal_risk         (expand DCA when risk increases)
GEO_RATIO    = 1.5                          (geometric progression)
```

Each DCA tier carries its own embedded TP:

```
dca_tp_distance = ATR × 0.3 × tp_spacing × GEO_RATIOⁿ
tp_spacing     = 1.0 + (1.0 - reversal_risk)   (compress TP when risk increases)
```

Max 3 DCA tiers (`MAX_DCA_TIERS`). Budget capped at 15% of equity (`MAX_DCA_BUDGET_PCT`).

### TP recalibration (`_recalibrate_tps`)

Once per hour, cancels existing TP orders and re-deploys from the position's average entry price. One TP per filled unit, geometric spacing. Ensures TPs track the blended entry price as DCA tiers fill.

### Reversal risk scaling

Risk score (0.0–1.0) from four signals computed every 1m bar:
- Structure break (0.40): 3/4 closes beyond nearest swing level
- Volume confirmation (0.25): Elevated volume ≥ 1.3× on adverse move
- Momentum alignment (0.20): RSI confirms adverse direction
- Regime flip (0.15): BTC regime flipped against trade

**Effect on Gridient:**
- Low risk → DCA tight, TP full ATR (normal recovery)
- High risk → DCA wide (catch deeper), TP tight (fast exit)

### Cycle stop guard

```
if equity_drop_pct >= CYCLE_STOP_PCT (20%):
    → cancel all orders → market close → log cycle
```

20% account-level backstop against black-swan trend reversals.

### No RSI gate on Gridient

The Gridient deploys unconditionally — no RSI filter blocks DCA deployment. The original strategy's DCA RSI gate was removed because the multi-day trend alignment is sufficient protection.

---

## Engine — `backtest/engine.py`

Bar-by-bar simulation at 1-minute resolution.

### Flow per bar

```
1. update mark price
2. process queued market orders (from cycle stop)
3. if no position:
     a. check cooldown (5 min after cycle stop)
     b. check pending entry fill
     c. if no pending → run entry logic
     d. place limit entry order
4. if position active:
     a. check fills (entry, DCA, TP orders)
     b. if position fully closed → log TP_HIT
     c. compute reversal risk
     d. if risk jumped ≥ 0.30 or 15 min elapsed → run PM
     e. if PM reports cycle stop → log CYCLE_STOP
5. snapshot equity → next bar
```

### Key features

| Feature | Detail |
|---------|--------|
| **Minute cooldown** | `COOLDOWN_MINUTES` (5) after cycle stop |
| **Entry timeout** | `ENTRY_1M_TICK_TIMEOUT` (5 bars) cancels unfilled entry |
| **PM cadence** | Every 15 min + immediate on risk jump ≥ 0.30 |
| **No force-close** | No max-position-duration exit. Gridient has unlimited time. |
| **Fee model** | Maker 0.01%, Taker 0.06% (Bybit VIP0) |

### Performance

43200 bars (30 days) processes in ~22s on mobile ARM. All klines preloaded into memory (SQLite bypass).

---

## Files

| File | Role |
|------|------|
| `engine.py` | Bar-by-bar simulation loop |
| `account.py` | SimAccount — orders, fills, balance, equity |
| `exchange_sim.py` | Drop-in for `core/exchange.py` |
| `entry.py` | 1m trend_scalp entry |
| `pm_runner.py` | Gridient DCA position manager |
| `reporter.py` | Equity curve, trade log, summary stats |
| `config.py` | Backtest settings |
| `run.py` | CLI entry point |
