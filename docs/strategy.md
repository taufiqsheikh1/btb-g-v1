# BTB-G Strategy

Fully autonomous trading strategy for Bybit Linear Perpetual markets. All decisions — coin selection, direction, entry mode, entry, take-profit, Gridient management, and emergency exit — are deterministic Python logic with zero AI calls during trading.

## Core design

Bybit's `get_closed_pnl` endpoint provides close-level PnL (including trade fees). `GET /v5/account/wallet-balance` provides `totalWalletBalance` (realized balance with funding fees), `totalEquity` (balance + unrealized PnL), and per-coin `cumRealisedPnl` that includes funding and fees natively. The dashboard snapshots wallet balances periodically so the equity curve reflects real account value, anchored to Bybit's wallet API.

The goal is near-100% cycle profitability through Gridient DCA recovery — the Gridient is a normal part of operation, not just a safety net.

---

## Entry pipeline

Every 5 minutes the bot scans all Bybit USDT perpetual pairs. Three entry modes are tried in priority order (A → B → C) per tick.

### Mode A: Momentum entry (preferred)

Enters at current close during active breakouts. No pullback wait — immediate fill. Tight 0.8× ATR TP.

| Condition | Threshold |
|---|---|
| Volume spike | ≥ 2.0× |
| ADX 15m | ≥ 25 |
| Candle body (open→close) | ≥ 0.3× ATR and in trade direction |
| RSI (LONG) | 55 – 72 |
| RSI (SHORT) | 28 – 45 |
| Price vs VWAP | Extending ≥ 0.1× ATR past VWAP |

### Mode B: Pullback entry

Limit-entry at VWAP/EMA21 midpoint — buys dips, sells rips.

- **Timeout:** unfilled after 2 ticks → next tick enters at current close
- **Trend-decay guard:** 15m ADX dropped > 3 points since screener snapshot → skip

State tracked in `logs/pullback_tracker.json`, auto-cleared on coin change or entry.

### Mode C: Range reversal (CHOPPY only)

BB mean-reversion when BTC is CHOPPY and neither momentum nor pullback qualifies.

| Condition | LONG | SHORT |
|---|---|---|
| Price proximity | Near BB lower (within 0.15× ATR) | Near BB upper (within 0.15× ATR) |
| RSI | < 38 | > 62 |
| TP target | VWAP midline | VWAP midline |

### Mode routing summary

```
tick → for each screener-ranked candidate:
         momentum? → Mode A
         pullback?  → Mode B
         reversal?  → Mode C (CHOPPY only)
         gates?     → 5 hard checks
         pass all?  → SELECT CANDIDATE
         fail?      → try next candidate
       → no candidate passes → skip tick
```

Chosen mode recorded in `decision.json` (`entry_mode` field).

---

## Screener

Four-stage pipeline reducing 600+ pairs to top 5 candidates with minimal API calls.

**Stage 0 — Ticker pre-filter (1 API call total)** — hard cuts on price, 24h volume ($30M min), OI ($5M min), price change (0.3%–20%). Survivors scored on volume, change %, OI, spread.

**Stage 1 — Gate 1: Liquidity (1 call per coin)** — live orderbook, ≥$50K depth each side, spread ≤ 0.05%.

**Stage 2 — Gate 2: Volatility (1 call per coin)** — 15m ATR 0.3%–4.5% of price.

**Stage 3 — Gate 3: Trend + composite score (2 calls per coin)** — ADX ≥ 18 on 15m and 1h. Composite: ADX 15m (24%), volume spike (20%), BB squeeze (20%), RSI neutrality (16%), ADX 5m (20%).

**Regime-directional bonus** — coins whose EMA9/21 stack and VWAP align with BTC regime get up to +0.10.

**Breakout bonus** — high-volume breakouts (vol spike >2.5×, EMA/VWAP aligned with regime) get +0.10, biasing toward Mode A candidates.

**Minimum score threshold** — if top coin < `MIN_SCREENER_SCORE` (0.30), entire cycle skipped.

**BTC macro-trend filter** — if BTC 1h ADX < `MIN_BTC_ADX` (18), screener returns empty.

---

## Capital allocation & leverage

### Position sizing

Designed for a $100 account with `ORDER_SIZE_PCT = 0.25` — $0.25 margin per trade.

- Each DCA tier uses the same fixed margin — the worst-case total deployed is $1.00 (initial + 3 DCA tiers).
- `MAX_DCA_BUDGET_PCT = 15` sets a hard cap ($15) as a ceiling, not a pool.
- 5% cycle stop provides 20× margin buffer.

**Blacklist:** BTC excluded via `BLACKLISTED_PAIRS` — its minimum order exceeds the notional at this sizing. BTC candles still fetched for regime analysis.

### Duration-tiered leverage

Leverage solves for return-on-margin targets based on how far the TP is from entry:

| Tier | ATR range | ROM target | Min ROM | Est. duration |
|------|-----------|-----------|---------|--------------|
| scalp | 0.5–1.5 ATR | 25% | 15% | ~15 min |
| short | 1.5–3.0 ATR | 35% | 20% | ~1 hour |
| swing | 3.0+ ATR | 50% | 30% | ~4 hours |

Shorter tiers preferred unless a longer tier's ROM-per-minute beats it by ≥ `TIER_UPGRADE_THRESHOLD` (1.5×).

```
raw_lev  = tier_rom_target / (move_pct × 100)
min_lev  = ceil($5.10 / order_size_usd)
lev      = max(raw_lev, min_lev)
lev      = min(lev, max_leverage)
lev      = max(floor(lev), 1)
```

### Notional minimum ($5.10) — two-step enforcement

1. **Leverage first** — raised to meet $5.10 minimum
2. **Margin as last resort** — only for wallets below ~$20

### Cross margin

Entire wallet backs each position. Liquidation effectively impossible at this sizing. The real risk is accumulated unrealized loss while holding — the cycle stop guard prevents permanent drain.

---

## Risk management

### Layer 1 — Entry quality gates

Five hard checks before any order is placed. Any single failure skips the trade:

1. **Candle body** — reject if current 15m candle > 0.7× ATR already extended in trade direction
2. **VWAP proximity** — reject if > 0.5× ATR from VWAP on wrong side
3. **RSI extreme** — reject LONG > 72, SHORT < 28
4. **Required volume** — reject if vol spike < 1.3×
5. **Structural proximity** — reject if > 0.4× ATR from nearest swing level

Profitability gate: safe TP (after 15% pullback) must return ≥ `MIN_ROM_PCT` even at max leverage.

### Confidence score (0–100)

Seven factors weighted: ADX (20), RSI (20), EMA stack (15), VWAP (15), volume spike (15), BB squeeze (10), 1h EMA (5). ADX points are context-aware — full points only if coin's EMA9/21 aligns with trade direction.

Counter-regime trades require confidence ≥ 70 instead of 55.

### SVWAP-based TP structure

Raw TP selected from: nearest recent swing level → BB band → 1.2× ATR fallback. Pulled back by `TP_PULLBACK_PCT`% to create safe TP.

---

## Gridient: DCA recovery

Gridient deploys DCA tiers at geometric ATR distances with embedded take-profits. Runs every 15 minutes while a position is open. Always cancels existing DCA orders and re-deploys fresh ones with current market data.

### Reversal risk scoring

0.0–1.0 score from four signals, computed every 5 minutes:

| Signal | Weight | Detection |
|---|---|---|
| Structure break | 0.40 | 3/4 closes beyond nearest swing level |
| Volume confirmation | 0.25 | Elevated volume (≥1.3×) on adverse move |
| Momentum alignment | 0.20 | RSI confirms adverse direction |
| Regime flip | 0.15 | BTC regime flipped against trade |

Risk scoring feeds Gridient scaling:
- **Low risk** → DCA compressed (tight tiers), TP expanded (full ATR)
- **High risk** → DCA expanded (wide tiers), TP compressed (fast exit)

If reversal risk jumps ≥ 0.30 between ticks, PM runs immediately (out of cycle).

### Geometric spacing

DCA and TP tiers follow `GEO_RATIO` (1.5) geometric progression, creating a fade-out effect:

```
spacing_multiplier = 1.0 + reversal_risk
tp_pullback_ratio  = reversal_risk × 0.40

tier_0_gap = ATR × 0.5 × spacing_multiplier × GEO_RATIO⁰
tier_1_gap = ATR × 0.5 × spacing_multiplier × GEO_RATIO¹
tier_2_gap = ATR × 0.5 × spacing_multiplier × GEO_RATIO²
```

Each DCA tier carries its own embedded TP at geometric ATR distance from that tier's entry (not the initial entry), pulled back by `tp_pullback_ratio`.

### Hourly TP recalibration

Once per hour, standalone TPs replaced from the **average entry price** of the whole position — one TP per filled unit.

### Layer 3 — Cycle stop guard

```
drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance × 100
if drop_pct >= CYCLE_STOP_PCT (5%):
    cancel all orders → market close → log cycle
```

5% account-level backstop against black-swan events.

### Post-cycle-stop cooldown

After a cycle stop, bot skips `COOLDOWN_CYCLES` ticks (default 2 = 10 minutes). Prevents re-entering hostile markets.

---

## Loop cadence

```
Every 5 minutes:
  ├── Position open?
  │     Yes → Compute reversal risk
  │           ├── Risk jumped ≥0.30? → Run pm.py NOW
  │           └── 15 min since last PM? → Run pm.py
  │
  └── No position → Full pipeline:
        [1/3] screener.py  → find best coin
        [2/3] selector.py  → mode routing (A→B→C), entry gates
        [3/3] order.py     → snapshot balance, place order
```

---

## Module responsibilities

| Module | Does | Never does |
|---|---|---|
| `core/exchange.py` | Every Bybit API call | Business logic |
| `core/indicators.py` | Pure math on price arrays | I/O |
| `core/screener.py` | Ranks coins by signal quality | Order placement |
| `core/risk_score.py` | Computes reversal risk for open positions | Trading decisions |
| `flow/selector.py` | Picks coin, direction, entry, safe TP, leverage | Re-fetching screener data |
| `flow/order.py` | Places entry order, snapshots balance | Screening |
| `flow/pm.py` | Manages open position; deploys geometric Gridient DCA grid, handles cycle stop | Entry decisions |

---

## Logs

| File | Written by | Contents |
|---|---|---|
| `screener_output.json` | screener | Top 5 coins with full indicator snapshots |
| `decision.json` | selector | Trade decision: symbol, direction, entry, TP, RoM, confidence, entry_mode |
| `last_order.json` | order | Order receipt + `cycle_start_balance` |
| `cycle_log.csv` | pm | Per-cycle: start balance, end balance, PnL, outcome, reversal_risk, risk_adjusted |
| `tick_log.csv` | looper | Every 5-min tick: action, details |
| `pm_history.csv` | pm | Every PM action: DCA placements, TP recals, exits |
| `heartbeat` | looper | Last-tick timestamp for death detection |
