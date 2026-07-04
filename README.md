# BTB-G v4 — Autonomous Multi-Mode Algo Scalping Bot

BTB-G v4 is a fully autonomous cryptocurrency scalping bot for Bybit Linear Perpetual markets. All trading decisions — coin selection, direction, entry mode, entry, take-profit, Gridient management, and emergency exit — are made by deterministic Python logic with zero AI calls during trading.

(v4 introduces three entry modes tried in priority order each tick — momentum continuation, pullback dip-buying, and range mean-reversion — along with breakout-weighted screener scoring and tightened reversal risk detection. The goal is 18+ cycles/day with high cycle profitability via Gridient recovery.)

---

## Strategy overview

### The core idea

Every 5 minutes the bot scans all Bybit USDT perpetual pairs, identifies the single highest-quality trending coin that is moving in harmony with BTC's macro direction, and enters a small leveraged position via one of three entry modes:

- **Momentum (Mode A)** — Enters at current close during active breakouts (vol >2×, ADX >25, expanding candle, price extending past VWAP). Catches continuation moves the fastest. Tight 0.8× ATR TP. Preferred mode.
- **Pullback (Mode B)** — Buys dips in uptrends, sells rips in downtrends at the VWAP/EMA21 midpoint. Classic limit-entry for quality fills. Timed out after 2 ticks if unfilled.
- **Reversal (Mode C)** — BB mean-reversion in CHOPPY regime. Buys near BB lower when oversold, sells near BB upper when overbought. TP at VWAP midline.

Modes are tried in priority order (A → B → C) each tick. A take-profit order is placed. If the trade goes right, the TP fills and the cycle ends. If it doesn't, Gridient takes over — deploying DCA tiers at geometric ATR distances that recover profitably when the trend resumes.

**The goal is simple: get the entry right so often that Gridient rarely needs to do its job.**

---

## Capital allocation and position sizing

### Account size and margin per trade

The bot is designed for a **$100 account** with `ORDER_SIZE_PCT = 0.25`. This means each trade risks **$0.25 of margin** — 0.25% of the wallet per cycle.

This is intentionally tiny. Here's why it matters:

- **Gridient DCA affordability.** Each DCA tier uses the **same fixed margin** as the initial entry (`order_size_usd`). On a $100 account with 0.25% sizing, that's $0.25 per tier. With `MAX_DCA_TIERS = 3`, the worst-case total deployed is $1.00 (initial entry + 3 DCA tiers). The `MAX_DCA_BUDGET_PCT = 15` sets a hard cap ($15) that the cumulative total must never exceed — the budget is not dynamically split across tiers; it is a safety ceiling that, at current sizing, is never close to being reached. As the account grows, both the per-tier margin and the budget cap scale with it.
- **Cycle stop room.** With a 5% cycle stop (`CYCLE_STOP_PCT = 5.0`), the account can absorb a $5 adverse swing before the emergency exit fires. That's 20× the initial margin — a wide buffer relative to the position size.
- **Compounding stays intact.** Because each loss is so small in absolute terms, a bad cycle doesn't materially impair the account's ability to run the next cycle at the same capacity.
- **Wallet scaling.** The bot adjusts automatically for smaller wallets — leverage is raised first to meet Bybit's $5.10 minimum notional, and margin is only increased as a last resort for wallets below ~$20. See [Notional minimum enforcement](#notional-minimum-510--two-step-enforcement) for a wallet-size comparison table.

### Why BTC is blacklisted

BTC's minimum order quantity on Bybit exceeds the notional value of a $0.25 margin position at any reasonable leverage. It is excluded via `BLACKLISTED_PAIRS` in `config.py` (defaults to `["BTCUSDT"]`), enforced at two points: the screener's ticker pre-filter (so it's never even scored as a candidate) and a defensive re-check in the selector (in case `screener_output.json` is stale or hand-edited). BTC candles are still fetched for regime analysis (BULLISH/BEARISH/CHOPPY) — it's just never selected as a trade itself. Add more symbols to the list if other pairs have the same minimum-size problem.

---

## Leverage: duration-tiered, return-targeted

Leverage is not fixed. The selector classifies each trade into one of three duration tiers based on how far the safe TP is from entry (measured in ATR units), then computes leverage to deliver at least that tier's ROM target on the anticipated move.

### Duration tiers

| Tier | ATR range | ROM target | Min ROM | Est. duration | Priority |
|------|-----------|-----------|---------|--------------|----------|
| **scalp** | 0.5 – 1.5 ATR | 25% | 15% | ~15 min | Preferred |
| **short** | 1.5 – 3.0 ATR | 35% | 20% | ~1 hour | Fallback |
| **swing** | 3.0+ ATR | 50% | 30% | ~4 hours | Last resort |

The bot always prefers the shortest viable tier. The scalp tier is the default. A longer tier is only chosen if its **ROM-per-minute** (achieved ROM ÷ estimated duration) beats the shorter tier's by at least `TIER_UPGRADE_THRESHOLD` (default 1.5×). This means a swing trade must deliver 50% more return per minute than the scalp to displace it.

The full leverage computation (inside `classify_duration_tier`) is:

```
raw_lev  = tier_rom_target / (move_pct × 100)   // ① solve for ROM target
min_lev  = ceil($5.10 / order_size_usd)          // ② floor: leverage to clear min notional
lev      = max(raw_lev, min_lev)                 // ③ the higher of ① and ②
lev      = min(lev, max_leverage)                // ④ clamp to symbol's max
lev      = max(floor(lev), 1)                    // ⑤ floor to integer, minimum 1×
achieved = round(move_pct × lev × 100, 2)        // ⑥ actual ROM delivered
rom_per_min = achieved / tier_est_minutes
```

Step ② is the notional floor — it guarantees `order_size_usd × lev ≥ $5.10`. Step ⑤ means that if the safe-TP move is so large that even 1× leverage exceeds the ROM target, leverage stays at 1× and the bot takes the market's bounty.

**Example (scalp — ROM-driven leverage):** Safe TP is 0.9% from entry (1.0 ATR), $100 wallet:
```
raw_lev = 25 / 0.9 = 27.8   →   min_lev = ceil(5.10/0.25) = 21
lev = 27×                    →   achieved ROM = 0.9% × 27 × 100 = 24.3%
rom_per_min = 24.3 / 15 = 1.62
```
ROM target drives the leverage; min_lev (21) is lower and doesn't interfere.

**Example (short — notional floor inflates leverage):** Safe TP is 2.0% from entry (2.0 ATR):
```
raw_lev = 35 / 2.0 = 17.5   →   min_lev = ceil(5.10/0.25) = 21
lev = 21×                    →   achieved ROM = 2.0% × 21 × 100 = 42%
rom_per_min = 42 / 60 = 0.70
```
Here the large move needs only 17× leverage to hit 35% ROM, but `min_lev` (21) is higher — leverage is raised to 21× to clear the $5.10 notional minimum, and achieved ROM jumps to 42% as a side effect.

If no tier matches (move too small for even the scalp minimum, or achieved ROM below the tier's `min_rom`), the selector falls back to the global `ROM_TARGET_PCT` setting.

`TIER_UPGRADE_THRESHOLD` is configurable: raise toward 2.0+ to stay in scalp mode more aggressively; lower toward 1.2 to allow more swing entries when they offer meaningfully better time-adjusted returns.

The chosen tier name, estimated duration, and ROM-per-minute are written to `decision.json` for every trade so you can audit which tier was selected and why.

### Notional minimum ($5.10) — two-step enforcement

Bybit requires every order to have a notional value of at least $5.10. The bot enforces this in two stages:

1. **Leverage first.** Step ② (above) raises leverage where needed. For a $100 wallet with $0.25 margin, `min_lev` is only 21× — most trades already exceed that from their ROM target, so this rarely activates.

2. **Margin as last resort.** If even the symbol's max leverage can't get `order_size_usd × max_leverage ≥ $5.10`, the `resolve_margin_override` function raises margin just enough to clear it. This only happens for very small wallets:

| Wallet | margin (0.25%) | Value at 100× | Clears $5.10? | Solution |
|--------|---------------|--------------|-------------|----------|
| $100 | $0.250 | $25.00 | ✅ | leverage (step ② ignored, 27× already clears it) |
| $50  | $0.125 | $12.50 | ✅ | leverage (step ②: `min_lev=41`, bumps from 27× to 41×) |
| $30  | $0.075 | $7.50  | ✅ | leverage (step ②: `min_lev=68`, bumps from 27× to 68×) |
| $20  | $0.050 | $5.00  | ❌ | margin raised to $0.051 (0.255% of wallet) |
| $10  | $0.025 | $2.50  | ❌ | margin raised to $0.051 (0.510% of wallet) |

At $10 the override doubles the effective per-unit risk from 0.25% to 0.51% of wallet. The bot remains functional but drifts from the configured capital-per-trade target.

### Leverage and liquidation on cross margin

The bot operates on **cross margin**. This is a deliberate choice:

- The entire wallet backs each position.
- Margin per trade is a fraction of the wallet (≤0.25%). Even at max leverage, an individual unit's notional is tiny — $5–$25 for most wallets — making liquidation effectively impossible in normal market conditions.
- Cross margin eliminates the per-position liquidation risk of isolated margin. The cycle stop guard is the real floor, not a liquidation price.

**The risk on cross margin is not liquidation. It is accumulated unrealised loss while the position is held open.** If the coin moves sharply against the entry and the DCA grid fills, capital is tied up waiting for recovery. The cycle stop guard prevents this from becoming a permanent drain.

---

## Risk management

### Layer 1 — Entry quality (primary defence)

The most important risk control is **not entering bad trades in the first place**. The screener and selector work together to enforce this:

- 4-stage screener filters 600+ pairs down to the top 5 on trend clarity, liquidity, volatility, and momentum alignment. Blacklisted pairs (see above) are excluded before scoring even starts. **v4: breakout bonus** (+0.10 to screener score) for coins meeting momentum-entry criteria, biasing the screener toward Mode A candidates.
- The selector runs five hard entry-quality gates before any TP or leverage math happens. Any single failure skips the trade outright — these are deliberately strict, not scored. **Mode-specific additions:** Momentum mode requires its own breakout gates (vol >2×, ADX >25, expanding candle in trade direction, price extending past VWAP, RSI within trend band) — stricter than the general gates, applied before the shared gates.
- The selector runs five hard entry-quality gates before any TP or leverage math happens. Any single failure skips the trade outright — these are deliberately strict, not scored:
  1. **Candle body confirmation** — rejects if the current 15m candle is already a large momentum candle (> 0.7× ATR body) in the trade's direction. Prevents buying/selling into a move that's likely already over by the time the order fills.
  2. **VWAP proximity** — rejects if entry is more than 0.5× ATR from VWAP on the wrong side. Far-from-VWAP entries tend to be momentum chases that mean-revert before continuing.
  3. **RSI extreme** — rejects LONG above RSI 72 or SHORT below RSI 28. Entries at RSI extremes are statistically likely to pause or reverse before reaching TP.
  4. **Required volume spike** — rejects if volume spike is below 1.3×, regardless of how well the trade scores elsewhere. A move without participation lacks conviction.
  5. **Structural proximity** — rejects if entry is more than 0.4× ATR from the nearest swing level. An entry with no nearby support/resistance is "in open air" with no structural reason to hold or continue.
- The selector then applies a profitability gate: if the safe TP (after a 15% pullback from the structural level) cannot return at least `MIN_ROM_PCT` on margin even at the symbol's max leverage, the trade is skipped entirely. **Fees:** Bybit's taker fee (0.055%) plus maker TP exit (0.02%) totals ~0.075% of notional round-trip in the worst case. At 25% achieved ROM on a $0.25 margin trade, fees consume ~8% of gross profit. Maker-only entry (Modes B and C) reduces this to ~5%. See [Per-cycle economics](#per-cycle-economics-real-numbers-100-account) for the full fee breakdown.
- A 7-factor confidence score (ADX, RSI, EMA stack, VWAP, volume spike, BB squeeze, 1h EMA) must clear a threshold before any order is placed.
- Counter-regime trades (e.g. LONG when BTC is BEARISH) require a higher confidence score (70 vs 55).
- BTC regime CHOPPY can optionally be skipped entirely (`SKIP_CHOPPY_REGIME = True`) instead of falling back to the orderbook-imbalance tiebreak — CHOPPY entries tend to be the lowest quality since there's no clear macro direction to lean on.

**Every gate that fires is a trade that didn't need Gridient.** This is the real profitability driver.

### Layer 2 — Gridient (secondary defence)

Gridient (Grid + Gradient) is the DCA recovery system. Every 15 minutes while a position is open, the Position Manager deploys DCA limit orders at geometric ATR distances below the mark (long) or above (short). When the trade goes against entry, these orders average down the cost basis. As price recovers, the staggered TP ladder exits the position layer by layer.

Each DCA order carries its own embedded take-profit positioned at a geometric ATR distance, and all geometry scales dynamically with a continuously computed reversal risk factor.

Key parameters:
- `MAX_DCA_TIERS = 3` — maximum DCA tiers deployed
- `MAX_DCA_BUDGET_PCT = 15` — hard cap as % of current wallet balance (recomputed each PM cycle, measured in margin value without leverage). This is a ceiling, not a pool — each tier consumes the same fixed `order_size_usd` margin, and placement stops if the cumulative total would exceed this cap.
- `GEO_RATIO = 1.5` — geometric progression ratio (each tier is 1.5× further than the previous)

**Designed to be used rarely.** When Gridient fires frequently, entry quality has degraded — the screener thresholds or confidence floor should be reviewed.

#### Reversal risk scoring

Every 5 minutes while a position is open, `core/risk_score.py` computes a **reversal risk score** (0.0–1.0) from four signals (v4: structure break requires 3/4 closes below level to fire, up from 2/4 — reducing false positives on healthy pullbacks):

| Signal | Weight | What it detects |
|--------|--------|----------------|
| Structure break | 0.40 | Price closed and held beyond the nearest swing level |
| Volume confirmation | 0.25 | Elevated volume (≥1.3×) on the adverse move |
| Momentum alignment | 0.20 | RSI confirms the adverse direction (no divergence) |
| Regime flip | 0.15 | BTC regime flipped against the trade direction since entry |

The score feeds into the PM to scale the grid:

| Risk level | DCA spacing (grid) | TP placement |
|---|---|---|
| **Low** | Compressed — tight tiers, close to mark | Expanded — full ATR distance TP, max profit |
| **High** | Expanded — wide tiers, far from mark | Compressed — pulled back toward entry, fast exit |

#### Geometric spacing (the fade-out)

DCA and TP tiers follow a geometric progression. Each successive tier is `GEO_RATIO` × further than the previous, creating a fade-out effect — tight near the current price, spreading out with distance. At ratio 1.0 spacing is linear (equal gaps). At 1.5+ the first tier is closest, subsequent tiers fan out like a gradient.

- **DCA tier spacing** — base distance scales with reversal risk (`spacing_multiplier = 1.0 + reversal_risk`):
  ```
  tier_0_gap  = ATR × 0.5 × spacing_multiplier × GEO_RATIO⁰
  tier_1_gap  = ATR × 0.5 × spacing_multiplier × GEO_RATIO¹
  tier_2_gap  = ATR × 0.5 × spacing_multiplier × GEO_RATIO²
  cumulative  = tier_0 + tier_1 + tier_2
  ```
  At high risk, every gap is wider and deeper tiers fan out proportionally further.
- **TP pullback** — take-profits are pulled back from their geometric ATR distance toward the DCA entry (`tp_pullback_ratio = reversal_risk × 0.40`, up to 40%). Higher risk → TPs fill on smaller bounces → faster exits.

**Embedded TP per DCA tier:** Every DCA limit order carries its own take-profit at a geometric ATR distance above/below that tier's own entry price (not the initial entry). This creates a staggered ladder: the nearest tier's TP is closest to the mark (smallest bounce needed), and deeper tiers' TPs require larger recoveries.

**Hourly TP recalibration from average entry:** Once per hour, all standalone TP orders are replaced with fresh ones placed at geometric ATR distances from the **average entry price** of the whole position — one TP per filled unit, sized by the unit's margin at the target price. This ensures all units have exit targets reflecting the current Gridient conditions regardless of which DCA price each unit entered at.

If the reversal risk **jumps by ≥0.30** between consecutive 5-minute ticks, the PM runs immediately (out of cycle) rather than waiting for its normal 15-minute cadence.

The risk score is computed from data the bot already fetches (candles, indicators, BTC regime) — no additional API calls. The score and its sub-signals are logged to `pm_history.csv` on every PM action and to `cycle_log.csv` on every cycle end.

### Layer 3 — Cycle stop guard (last resort)

At the start of every PM cycle, the bot compares current wallet equity against `cycle_start_balance` (snapshotted before the entry order was placed).

```
drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance × 100
if drop_pct >= CYCLE_STOP_PCT (5%):
    cancel all orders → market close → log cycle
```

`current_equity` includes unrealised PnL in real time (Bybit's `total_wallet_balance`). A 5% stop means the account can absorb a **$5 loss** before the emergency exit fires. At $0.25 initial margin and $1.00 total deployed across 4 units, hitting this stop requires a severe, sustained adverse move with all DCA tiers filled and still going wrong.

**This stop is the backstop against rare black-swan events, not a normal exit mechanism.** If it fires more than once every 20–30 cycles, entry quality needs to be fixed.

---

## Gridient: DCA recovery

The PM runs Gridient — the DCA recovery system. At low reversal risk, filled tiers exit at full geometric TP, contributing profit to the cycle rather than just breaking even.

A healthy bot pattern:
```
Screener → Mode A/B/C → Order placed → TP fills → Cycle ends cleanly
```

But when Gridient fires, on a screener-selected trending coin, the pullback is usually temporary. The v4 risk score keeps structure-break signals conservative (3/4 closes required), so healthy dips stay in "low risk" territory. Low risk means full geometric TP distances on DCA tiers — each filled tier exits at profit when the trend resumes, contributing additional gains to the cycle.

How to measure this: track `cycle_log.csv`. The majority of outcomes should be profitable regardless of whether the TP was hit cleanly or Gridient managed the exit. The ratio of profitable cycles to total cycles is the primary health metric.

---

## Post-cycle-stop cooldown (v3)

After a CYCLE_STOP emergency exit, the bot writes a `cooldown.json` file and **skips the next `COOLDOWN_CYCLES` 5-minute ticks** before it can place another trade. Default is 2 cycles (10 minutes of mandatory silence).

This exists for one reason: a market that just triggered a cycle stop is likely still hostile. Jumping straight back in is revenge trading. The cooldown forces a pause — by the time it expires, the next screener run will see fresh candles and a potentially different market structure.

The cooldown file lives at `logs/cooldown.json` and is automatically cleaned up when it expires. If a cycle stop fires, you'll see `🧊  Cooldown set` in the PM output and `🧊  Cooldown from CYCLE_STOP` in subsequent looper ticks.

Set `COOLDOWN_CYCLES = 0` in config to disable this feature entirely.

---

## How the strategy works — step by step

**Opening a trade:** Every 5 minutes the bot scans all USDT perpetual pairs, scores them through a 4-gate pipeline, and picks the top candidate (blacklisted pairs excluded). The selector then routes through three entry modes in priority order:

1. **Momentum (Mode A)** — Checked first. If the coin has strong breakout characteristics (volume >2×, ADX >25, candle body expanding in trade direction, price extending past VWAP), enter at current close. Tight 0.8× ATR TP. No pullback waiting — highest throughput.

2. **Pullback (Mode B)** — If momentum doesn't qualify. Place a limit order at the VWAP/EMA21 midpoint below current price (LONG) or above (SHORT). If unfilled after 2 ticks (10 min), the next tick skips pullback and enters at current close. A trend-decay check skips pullback if ADX has dropped since the screener snapshot.

3. **Reversal (Mode C)** — If neither momentum nor pullback qualifies AND BTC is CHOPPY. Buy near BB lower band when RSI < 38 (LONG) or sell near BB upper when RSI > 62 (SHORT). TP at VWAP midline — mean-reversion target.

**When the trade goes right:** Price reaches the safe TP. The order fills automatically. Cycle ends cleanly. The bot waits for the next screener cycle.

**When the trade goes wrong:** Price moves against the entry. No stop-loss fires on the individual position. Instead, Gridient takes over — the Position Manager deploys DCA limit orders at geometric ATR distances below (or above for shorts) the current market price, each with its own embedded TP, all scaled dynamically by reversal risk (v4: tightened structure break requires 3/4 closes for a signal). At low risk (healthy pullback), TPs are placed at full geometric distance for profit recovery. At high risk (trend breaking), TPs compress for fast exit. The grid averages down the cost basis, and because trending coins rarely go one way forever, the staggered TP ladder exits profitably layer by layer on the bounce.

**Emergency exit:** At the start of every PM cycle, if wallet equity has dropped more than `CYCLE_STOP_PCT` (5%) below `cycle_start_balance`, the bot cancels all orders and closes at market price immediately.

---

## Project structure

```
btb-g-v2/
│
├── core/
│   ├── throttle.py       ← Token-bucket rate limiter (8 req/s default)
│   ├── exchange.py       ← All Bybit interaction: session, data, order, throttled
│   ├── indicators.py     ← Pure TA math: ATR, RSI, ADX, EMA, BB, VWAP, swing levels
│   ├── analysis.py       ← Builds multi-timeframe indicator snapshot for one symbol
│   ├── screener.py       ← Ticker pre-filter + 3-gate scoring pipeline
│   ├── risk_score.py     ← Reversal risk score (0–1) for open positions
│   └── gemini.py         ← Gemini API client (reserved, not used in trading)
│
├── flow/
│   ├── selector.py       ← Algo trade selector: coin → direction → entry → safe TP → decision
│   ├── order.py          ← Entry order: snapshots balance, syncs leverage, places limit + TP
│   ├── pm.py             ← Position manager: cycle stop, DCA grid, hourly TP recalibration
│   └── pnl.py            ← Fetch and display closed trade history
│
├── dash/                 ← Web performance dashboard (Flask + Chart.js)
│   ├── app.py            ← Flask server: stats + bot control (start/stop/once)
│   ├── db.py             ← SQLite helpers
│   ├── pnl.py            ← CLI incremental PnL fetcher
│   └── static/
│       ├── index.html    ← Dashboard UI with bot control strip
│       ├── live.html     ← Live monitoring page
│       ├── main.js       ← Chart rendering, control strip, data binding
│       └── style.css     ← Styles
│
├── logs/
│   ├── screener_output.json   ← Screener → selector
│   ├── decision.json          ← Selector → order
│   ├── last_order.json        ← Order → pm (includes cycle_start_balance)
│   ├── gate_skip_log.csv      ← Screener gate rejections
│   ├── pm_history.csv         ← Every PM action with prices and reasons
│   ├── pm_state.json          ← Persisted PM state (grid age, last TP run)
│   ├── cycle_log.csv          ← Per-cycle outcome: start balance, end balance, PnL
│   ├── tick_log.csv           ← Every 5-minute tick: what happened and why
│   └── heartbeat              ← Last-tick timestamp (detect bot death)
│
├── scripts/
│   └── summary.py             ← Monitoring: tick counts, cycle stats, heartbeat check
│
├── paths.py              ← All file path constants in one place
├── config.py             ← Your credentials and settings (never commit)
├── config.py.example     ← Template
├── looper.py             ← Autonomous loop entry point
└── main.py               ← Interactive CLI
```

---

## Module responsibilities

| Module | What it does | What it never does |
|---|---|---|
| `core/exchange.py` | Every Bybit API call | Business logic |
| `core/indicators.py` | Pure math on price arrays | I/O of any kind |
| `core/analysis.py` | Fetches candles, returns indicator snapshot | Trading decisions |
| `core/screener.py` | Ranks coins by signal quality, excludes blacklisted pairs | Order placement |
| `core/risk_score.py` | Computes reversal risk (structure break, volume, momentum, regime) for open positions | Trading decisions or order placement |
| `flow/selector.py` | Picks coin, direction, entry, safe TP, leverage; calls exchange only for wallet balance, instrument info, and (CHOPPY-only) orderbook — never re-fetches candles already computed by the screener | Re-fetching data the screener already has |
| `flow/order.py` | Places the entry order, reuses instrument info from `decision.json` when available | Screening or selection |
| `flow/pm.py` | Manages open position; deploys geometric Gridient DCA grid every 15 min, recalibrates TPs hourly from average entry, handles cycle stop | Entry decisions |

---

## Setup

### Requirements

```bash
pip install requests pybit
```

Optional (dashboard only):
```bash
pip install flask
```

### Configure

```bash
cp config.py.example config.py
```

Edit `config.py`:

```python
# Bybit API
BYBIT_API_KEY    = "your_key"
BYBIT_API_SECRET = "your_secret"

# Position sizing — $100 account model
ORDER_SIZE_PCT   = 0.25    # Margin per trade as % of wallet (0.25 = $0.25 on $100)

# Profitability gate
MIN_ROM_PCT      = 20.0    # Minimum return-on-margin % after TP pullback to enter
TP_PULLBACK_PCT  = 15.0    # Pull TP this % closer to entry before checking MIN_ROM_PCT

# Duration tier selection
# ROM targets, min ROMs, and ATR ranges are defined in DURATION_TIERS inside selector.py.
# This threshold controls how much better (in ROM/min) a longer tier must be to displace scalp.
TIER_UPGRADE_THRESHOLD = 1.5   # 1.5 = longer tier needs 50% more ROM/min to win

# ── v3: Screener quality controls ──────────────────────
MIN_SCREENER_SCORE = 0.30  # Minimum composite score for a coin to be tradeable.
                            # If the top coin scores below this, the cycle is skipped.
REGIME_BONUS_ENABLED = True  # Boost screener scores for coins moving in BTC's direction.
                             # BULLISH regime → coins with EMA9>EMA21 + price>VWAP get a bonus.
MIN_BTC_ADX    = 18         # Skip the cycle if BTC 1h ADX is below this.  Set to 0 to disable.

# ── v3: Pullback entry ─────────────────────────────────
PULLBACK_ENTRY_ENABLED = True  # Place limit orders at VWAP/EMA21 midpoint instead of
                                # entering at current close. Buys dips, sells rips.

# ── v3: Directional confidence ─────────────────────────
ADX_DIRECTIONAL_CONFIDENCE = True  # ADX only gives full confidence points when the
                                    # coin's EMA9/21 stack supports the trade direction.

# ── v3: Post-cycle-stop cooldown ───────────────────────
COOLDOWN_CYCLES = 2  # Skip this many 5-min cycles after a CYCLE_STOP emergency exit.

# ── v4: Entry modes ────────────────────────────────────────────────
# Up to three entry modes tried in priority order (A → B → C) each tick.
# Toggle any to False to disable — the bot adapts to what's enabled.
MOMENTUM_ENTRY_ENABLED  = True    # Mode A: enter at current close during breakouts
PULLBACK_ENTRY_ENABLED  = True    # Mode B: VWAP/EMA21 limit orders (buys dips, sells rips)
RANGE_REVERSAL_ENABLED  = True    # Mode C: BB mean-reversion in CHOPPY regime
PULLBACK_MAX_WAIT_TICKS = 2       # Cancel unfilled pullback after N ticks (×5 min)

# Pair blacklist — never selected as a candidate, still used for regime analysis
BLACKLISTED_PAIRS = ["BTCUSDT"]

# CHOPPY regime handling
SKIP_CHOPPY_REGIME = False # True = skip the cycle entirely in CHOPPY BTC regime
                            # instead of falling back to orderbook imbalance

# Cycle stop-loss
CYCLE_STOP_PCT   = 5.0     # Exit everything if equity drops this % from cycle start

# Gridient grid
MAX_DCA_TIERS      = 3     # Max DCA tiers
MAX_DCA_BUDGET_PCT = 15.0  # Max total margin deployed to DCA tiers as % of wallet balance

# Gridient geometric spacing
GEO_RATIO          = 1.5   # Geometric progression ratio for DCA/TP tier spacing.
                           # Each tier is GEO_RATIO × further than the previous.
                           # 1.5 = 50% wider per tier (fade-out). 2.0 = double per tier.

# Order settings
TP_ORDER_TYPE    = "Limit" # "Limit" or "Market"

# Paper trading vs live
TESTNET          = True
```

Set `TESTNET = False` only when ready to trade live.

---

## Running

### Looper (recommended)

```bash
python3 looper.py
```

Runs forever, wall-clock aligned to 5-minute ticks. Stop with `Ctrl+C`.

**Dev mode — run immediately:**

```bash
python3 looper.py --now
```

The `--now` (or `-n`) flag skips the initial wall-clock wait and runs the first entry pipeline tick immediately. Subsequent ticks follow the normal 5-minute wall-clock schedule. Useful for development and testing when you don't want to wait for the next round minute.

### Interactive CLI

```bash
python3 main.py
```

Options: run pipeline once, start looper, view PnL history, display monitoring summary.

### Individual stages (for testing)

```bash
python3 -m core.screener      # Scan market → logs/screener_output.json
python3 -m flow.selector      # Select trade → logs/decision.json
python3 -m flow.order         # Place entry  → logs/last_order.json
python3 -m flow.pm            # Run PM once
python3 -m flow.pnl           # Fetch PnL history
python3 -m core.risk_score    # Compute reversal risk for open position (test)
python3 scripts/summary.py         # All-time monitoring summary
python3 scripts/summary.py --today # Today only
```

---

## Loop cadence

```
Every 5 minutes:
  ├── Position open?
  │     Yes → Compute reversal risk (risk_score.py, v4 tightened: 3/4 closes)
  │           ├── Risk jumped ≥0.30 since last tick?
  │           │     Yes → Run pm.py NOW (out-of-cycle)
  │           │
  │           └── Has 15 minutes passed since last PM run?
  │                 Yes → Run pm.py (normal cadence, asymmetric Gridient scaling)
  │                 No  → Wait
  │
  └── No position → Run full pipeline:
        [1/3] screener.py   → find best coin (v4: breakout bonus +0.10)
        [2/3] selector.py   → mode routing (A → B → C), entry-quality gates
        [3/3] order.py      → snapshot balance, place order
```

---

## Screener

Four-stage pipeline that reduces 600+ pairs to the top 5 candidates using the minimum API calls at each stage. **v3 adds regime-directional scoring, a minimum-quality floor, and a BTC macro-trend filter** so the bot only trades when conditions are actually favourable.

**Stage 0 — Ticker pre-filter (1 API call total)**
Single `get_all_tickers` call. Hard cuts on price, 24h volume ($30M min), open interest ($5M min), and price change (0.3%–20%). Surviving coins scored on volume, change %, OI, and spread.

**Stage 1 — Gate 1: Liquidity (1 call per coin)**
Live orderbook. Minimum $50K depth each side, spread ≤ 0.05%.

**Stage 2 — Gate 2: Volatility (1 call per coin)**
15m ATR must be 0.3%–4.5% of price. Eliminates dead movers and chaotic coins cheaply before fetching 1h data.

**Stage 3 — Gate 3: Trend + composite score (2 calls per coin)**
ADX ≥ 18 on 15m and 1h. Composite score weights: ADX 15m (24%), volume spike (20%), BB squeeze (20%), RSI neutrality (16%), ADX 5m (20%).

**v3: Regime-directional bonus** — When `REGIME_BONUS_ENABLED` is enabled, coins whose EMA9/21 stack and VWAP position align with the BTC regime direction receive a bonus of up to +0.10 on their composite score. BULLISH regime: coins with EMA9 > EMA21 (bullish) and price > VWAP get the boost. BEARISH regime: coins with EMA9 < EMA21 (bearish) and price < VWAP get the boost. CHOPPY regime: no bonus (direction is ambiguous). This means the screener actively prefers coins already moving the way the bot will trade, rather than just picking the strongest mover regardless of direction.

**v4: Breakout bonus** — Coins with high-volume breakouts (vol spike >2.5×, EMA9/21 stack and VWAP position aligned with regime direction) receive an additional +0.10 to their composite score. This biases the screener toward coins suitable for momentum entry (Mode A), increasing the probability that the top-ranked coin can be entered immediately at current close rather than requiring a pullback wait.

**v3: Minimum score threshold** — If the top-ranked coin's composite score is below `MIN_SCREENER_SCORE` (default 0.30), the entire cycle is skipped. No trade in weak conditions is better than a 50/50 dice roll.

**v3: BTC macro-trend filter** — If BTC's 1h ADX is below `MIN_BTC_ADX` (default 18), the screener returns empty immediately. No macro trend in the market leader means altcoin direction is unreliable — the bot sits out rather than guessing.

Top 5 scores saved to `screener_output.json`.

---

## Trade selection (selector.py)

**Coin (v5):** Top composite score from screener — tries candidates in ranked order. If the #1 coin fails any entry-quality gate or can't qualify for an entry mode, the selector falls back to #2, #3, and so on through all screener candidates. The first coin to pass all checks is selected. This costs zero extra API calls since the screener already computed full indicator snapshots for every candidate. If all candidates fail, the tick is skipped with a detailed `prior_skips` log showing which gates killed each coin. Blacklisted pairs are filtered again here as a defensive check in case `screener_output.json` is stale.

**No redundant data fetching:** the screener already computes a full indicator snapshot (candles, ATR, RSI, VWAP, swing levels, etc.) for its top 5 candidates and writes it into `screener_output.json`. The selector reuses that exact snapshot for the winning coin instead of calling the exchange again for the same klines — the data is seconds old, so re-fetching would just be a duplicate API call for an unchanged answer.

**Direction:**

| BTC Regime | Direction |
|---|---|
| BULLISH | LONG (locked) |
| BEARISH | SHORT (locked) |
| CHOPPY | Live orderbook: bid-heavy → LONG, ask-heavy → SHORT, neutral → LONG. Or skipped entirely if `SKIP_CHOPPY_REGIME = True`. |

### Entry mode routing (v4)

Every tick, the selector tries three entry modes in priority order. The first mode that qualifies is used. If none qualifies, the cycle is skipped.

#### Mode A: Momentum entry (preferred)

Enters at current close when the coin is in an active breakout. No pullback wait — immediate fill.

| Condition | Threshold |
|---|---|
| Volume spike | ≥ `MOMENTUM_VOL_SPIKE_MIN` (2.0×) |
| ADX 15m | ≥ `MOMENTUM_ADX_MIN` (25) |
| Candle body (open→close) | ≥ `MOMENTUM_CANDLE_BODY_ATR_MIN` × ATR (0.3×) and in trade direction |
| RSI (LONG) | `MOMENTUM_RSI_MIN_LONG` (55) — `MOMENTUM_RSI_MAX_LONG` (72) |
| RSI (SHORT) | `MOMENTUM_RSI_MIN_SHORT` (28) — `MOMENTUM_RSI_MAX_SHORT` (45) |
| Price vs VWAP | Extending ≥ `MOMENTUM_VWAP_ATR_MIN` × ATR (0.1×) past VWAP |

TP is set at `MOMENTUM_TP_ATR` × ATR (0.8×) — tight and fast. These entries capture continuation moves that the pullback system systematically misses.

#### Mode B: Pullback entry

Classic limit-entry at VWAP/EMA21 midpoint — buys dips, sells rips. The existing v3 logic is preserved and improved:

- **Timeout:** If a pullback limit was placed last tick and hasn't filled after `PULLBACK_MAX_WAIT_TICKS` (2) ticks, the next tick skips pullback and enters at current close instead. Prevents capacity waste on unfilled orders.
- **Trend-decay guard:** If 15m ADX has dropped > `PULLBACK_TREND_DECAY_ADX_MAX` (3) points since the screener snapshot, the pullback is skipped — the retracement may be a trend break, not a healthy dip.

Pullback state is tracked in `logs/pullback_tracker.json` and auto-cleared when the top coin changes or entry is taken.

#### Mode C: Range reversal (CHOPPY only)

When BTC is CHOPPY and neither momentum nor pullback qualifies, the bot trades BB mean-reversions instead of sitting idle:

| Condition | LONG | SHORT |
|---|---|---|
| Price proximity | Near BB lower (within 0.15× ATR) | Near BB upper (within 0.15× ATR) |
| RSI | < `RANGE_REVERSAL_RSI_OVERSOLD` (38) | > `RANGE_REVERSAL_RSI_OVERBOUGHT` (62) |
| TP target | VWAP midline | VWAP midline |

These are small-range, high-probability reversions that fill idle ticks and contribute additional cycles without risking trend-direction entries in unclear regimes.

#### Mode routing summary

```
tick → for each screener-ranked candidate:
         momentum? → Mode A  (fastest fills, best quality)
         pullback?  → Mode B  (dip buy, timeout-guarded)
         reversal?  → Mode C  (CHOPPY only, mean-reversion)
         gates?     → 5 hard quality checks (candle body, RSI, volume, VWAP, structure)
         pass all?  → SELECT CANDIDATE
         fail?      → try next candidate
      → no candidate passes → skip tick
```

The chosen mode is recorded in `decision.json` (`entry_mode` field).

| Gate | Rule |
|---|---|
| Candle body | Skip if current 15m candle body > `0.7× ATR` and already extended in the trade's direction |
| VWAP proximity | Skip if entry is more than `0.5× ATR` from VWAP on the wrong side |
| RSI extreme | Skip LONG if RSI > 72, skip SHORT if RSI < 28 |
| Volume spike | Skip if volume spike < `1.3×` — required, not just scored |
| Structural proximity | Skip if entry is more than `0.4× ATR` from the nearest swing level |

**v3: Raw TP with recency filtering —** The TP selection is unchanged in its priority chain (swing level → BB band → ATR fallback), but swing levels older than 30 15m candles (~7.5 hours) are now filtered out as stale. A swing level from 50 candles ago may not represent the current market structure — the bot falls through to BB or ATR targets instead of anchoring a trade to an irrelevant level.

1. Nearest **recent** swing high (LONG) or swing low (SHORT)
2. Bollinger Band upper/lower
3. `1.2× ATR` fallback

**Safe TP:** Raw TP pulled `TP_PULLBACK_PCT`% back toward entry.

```
Example: entry=1000, raw TP=1020, pullback=15%
  move = 20
  pull = 20 × 0.15 = 3
  safe TP = 1020 - 3 = 1017
```

**Duration tier selection + leverage:** After the safe TP is set, the selector classifies the trade into the shortest viable duration tier based on how many ATRs the safe-TP move covers, then computes leverage and checks the tier's `min_rom` floor. See [Leverage: duration-tiered, return-targeted](#leverage-duration-tiered-return-targeted) for the full computation (raw_lev, min_lev, clamping, floor) and examples. A longer tier only displaces a shorter one if its ROM-per-minute is at least `TIER_UPGRADE_THRESHOLD`× better. If no tier matches, the selector falls back to the global `ROM_TARGET_PCT`.

**Profitability gate:**
```
rom_pct = move_pct × leverage × 100
if rom_pct < tier_min_rom → SKIP
```

**Confidence score (0–100):**

When `ADX_DIRECTIONAL_CONFIDENCE` is enabled (v3 default), ADX points are context-aware — strong trend strength only counts for full points if the coin's own EMA9/21 stack also supports the trade direction:

| Check | Points (aligned) | Points (against direction) |
|---|---|---|
| ADX 15m > 25 | 20 | 5 |
| ADX 15m 18–25 | 10 | 3 |
| RSI aligned with direction | 20 (10 partial) | same |
| EMA9 > EMA21 (LONG) or < (SHORT) | 15 | — |
| Price on correct side of VWAP | 15 | — |
| Volume spike > 1.5× | 15 (8 if 1.2–1.5×) | same |
| BB squeeze intensity > 0.3 | 10 (5 if 0.1–0.3) | same |
| 1h EMA stack aligned | 5 | same |

If estimated RR < 1.5, confidence is penalised −15 points.
Counter-regime trades require confidence ≥ 70 instead of 55.

**Carried forward to `decision.json`:** instrument info (min_qty, qty_step, max_leverage) fetched once here is written into the decision so `order.py` doesn't need to fetch it again for the same symbol.

---

## Order placement (order.py)

1. Snapshots wallet equity → `cycle_start_balance` (the reference for the cycle stop guard)
2. Syncs leverage to Bybit
3. Reuses instrument filters (min_qty, qty_step, tick_size) from `decision.json` if the selector already fetched them; falls back to a fresh fetch only if missing
4. Calculates quantity: `qty = (order_size_usd × leverage) / entry`, rounded and floored
5. Places entry limit order with embedded partial TP
6. Writes `last_order.json` including `cycle_start_balance`

---

## Position management (pm.py)

Runs up to every 15 minutes while a position is open (can be triggered early by a reversal risk jump).

### Gridient: dynamic risk scaling (applied every PM cycle)

If `reversal_risk > 0` was computed by the looper, `pm.py` applies:

```
spacing_multiplier = 1.0 + reversal_risk    # Gridient: DCA expands at high risk
tp_pullback_ratio  = reversal_risk × 0.40   # Gridient: TP compresses at high risk
```

These scale all DCA and TP geometry — higher risk means wider DCA spacing (avoid piling in) and sooner exits (pulled-back TPs).

### Cycle stop guard (runs first, every PM cycle)

```python
drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance × 100
if drop_pct >= CYCLE_STOP_PCT:
    cancel all orders → market close → log cycle
```

`current_equity` is `total_wallet_balance` from Bybit — includes unrealised PnL in real time.

### DCA grid (every PM cycle — always replaced)

The PM **always** cancels existing open DCA limit orders and deploys fresh ones every cycle. No HOLD vs REPLACE decision: Gridient parameters change every 15 minutes, so the grid is always re-computed with the latest reversal risk.

**Geometric Gridient placement (all spacing scaled by `spacing_multiplier`):**
1. Compute DCA budget: `current_equity × MAX_DCA_BUDGET_PCT / 100` (recomputed fresh each cycle)
2. Cancel all existing DCA orders
3. Compute 3 DCA prices at geometric ATR distances from the current mark price:
   ```
   tier_0_distance = ATR × 0.5 × spacing_multiplier × GEO_RATIO⁰
   tier_1_distance = ATR × 0.5 × spacing_multiplier × GEO_RATIO¹  (added cumulatively)
   tier_2_distance = ATR × 0.5 × spacing_multiplier × GEO_RATIO²  (added cumulatively)
   ```
4. For each DCA price, compute the embedded TP at the same geometric ATR distance above/below the DCA price, pulled back by `tp_pullback_ratio`
5. **Place each tier with its paired embedded TP.** Every tier uses the **same fixed margin** (`order_size_usd`) as the initial entry — the budget is never subdivided. Placement stops if the cumulative total would exceed the budget ceiling, but with 3 tiers at $0.25 each this cap ($15 on a $100 account) is effectively unreachable.
6. Each tier's quantity is computed as `notional = max(order_size_usd × leverage, $5.10)` divided by the tier's entry price, rounded to the instrument's step size.

### Hourly TP recalibration

Fires when ≥ 60 minutes since last run AND position notional ≥ 2 units. Cancels all existing standalone reduce-only TP orders and places new ones at geometric ATR distances from the **average entry price**, one TP per filled unit. Each TP is sized by the unit's margin at the target price, and pulled back by the current Gridient pullback ratio.

---

## Logs and artifacts

| File | Written by | Read by | Contents |
|---|---|---|---|
| `screener_output.json` | screener | selector | Top 5 coins with full indicator snapshot, including raw candles, breakout detection, and breakout_dir — reused by the selector instead of being re-fetched |
| `decision.json` | selector | order, pm | Trade decision: symbol, direction, entry, safe TP, raw TP, RoM, confidence, verdict, duration tier, ROM-per-minute, entry_mode, candidate_rank, prior_skips (v5: which candidates were tried and why they failed), instrument info (reused by order.py) |
| `last_order.json` | order | pm | Order receipt + `cycle_start_balance` |
| `pullback_tracker.json` | selector | selector | Pullback timeout state: symbol, timestamp, screener ADX snapshot. Auto-cleared on coin change or entry. |
| `gate_skip_log.csv` | screener | — | Every coin rejected at each gate |
| `pm_history.csv` | pm | — | Every PM action: DCA placements, TP recals, exits + reversal_risk, risk_signals |
| `pm_state.json` | pm | pm | Persisted state: last TP run timestamp |
| `cycle_log.csv` | pm | dashboard | Per-cycle: start balance, end balance, PnL USD, PnL %, outcome, reversal_risk, risk_adjusted |
| `tick_log.csv` | looper | summary | Every 5-min tick: has_position, action (TRADE_PLACED, SCREENER_EMPTY, SELECTOR_SKIP, ORDER_FAILED, COOLDOWN, PM_RAN, PM_SKIPPED, etc.), details |
| `heartbeat` | looper | summary / human | Last-tick UTC timestamp. Stale (>7 min) = bot died or frozen. |

**Key metric to watch:** In `cycle_log.csv`, the ratio of `TP_HIT` to `CYCLE_STOP` outcomes is your primary signal of entry quality. A healthy bot sees `CYCLE_STOP` rarely.

### Monitoring (via summary script and heartbeat)

The **summary script** aggregates all log files into a single report:

```bash
python3 scripts/summary.py         # All-time stats
python3 scripts/summary.py --today # Today only
python3 scripts/summary.py --today --detail  # Today + per-cycle breakdown
```

Example output:

```
══════════════════════════════════════════════════
  🤖  BTB-G Monitoring Summary (2026-07-03)
══════════════════════════════════════════════════

  📊  Tick Activity
  Total ticks logged   :   288
    Entry pipeline     :   250
    Position open (PM) :    38

  🎯  Entry Pipeline
  TRADE_PLACED         :    18
  SCREENER_EMPTY       :    45
  SELECTOR_SKIP        :   180
  ORDER_FAILED         :     2
  COOLDOWN             :     5

  💰  Cycle Outcomes
  Total cycles         :    18
  TP_HIT               :    15  (83%)
  Gridient involved    :     3
  CYCLE_STOP           :     0
  Total PnL            : +$1.2345

  💓  Heartbeat
  OK (12s ago, last tick 2026-07-03 14:30:00 UTC)
```

**What this tells you:**

- **TRADE_PLACED count** — trades entered per day. Compare to the 12–20 target.
- **SELECTOR_SKIP** — high numbers mean the market isn't producing quality setups. Normal; the bot should skip most ticks.
- **SCREENER_EMPTY** — BTC ADX too low, CHOPPY with skip enabled, or blanket market unfavourable.
- **TP_HIT vs Gridient ratio** — how often Gridient was needed. A healthy bot shows mostly TP_HIT.
- **CYCLE_STOP** — should be zero or near-zero in normal market conditions.
- **Total PnL** — cumulative profit from all completed cycles.

Also available from the interactive CLI (`python3 main.py`, option 4).

#### Detecting a dead bot (Termux background kills)

The looper writes a **heartbeat file** (`logs/heartbeat`) at the start of every tick. A fresh heartbeat means the bot is alive:

```bash
cat logs/heartbeat                    # Last tick timestamp
stat -c %Y logs/heartbeat             # Unix timestamp of last write

# One-liner: age in seconds
echo $(( $(date +%s) - $(stat -c %Y logs/heartbeat) ))
```

If the heartbeat is **older than ~7 minutes** (one tick interval + grace), the bot has been killed by the OS. Restart it with `python3 looper.py`.

You can also pipe this into a simple watchdog script:

```bash
# Run in cron or a separate Termux session every 10 minutes
HEART_AGE=$(( $(date +%s) - $(stat -c %Y /path/to/logs/heartbeat) ))
if [ "$HEART_AGE" -gt 420 ]; then
    echo "Bot dead — restarting" >> /path/to/watchdog.log
    cd /path/to/btb-g-v1 && nohup python3 looper.py &
fi
```

---

## Rate limiting

Bybit enforces two rate limits:
- **UID-level** — 10 req/s per API key for futures (default accounts)
- **IP-level** — 600 requests per 5-second window per IP

The bot uses a token-bucket rate limiter (`core/throttle.py`) that all API calls pass through, capped at **8 req/s** — safely under both limits.

### What happens on rate-limit errors

When a call returns `retCode: 10006` ("Too many visits"):
1. The response `X-Bapi-Limit-Reset-Timestamp` header is checked — if present, sleeps exactly until the reset time with a 100ms buffer
2. If the header is absent (common on public endpoints), exponential backoff with jitter is used (`2^attempt + random 0–1s`, capped at 30s)
3. Up to 5 retries for rate-limited calls

### Token-bucket throttle

The throttle (`core/throttle.py`) enforces a steady 8 req/s average with burst capacity equal to the rate. Every `exchange.py` function (both public `requests.get` and authenticated `_session.*` calls) acquires a token before sending. If tokens are exhausted, the call blocks (sleeps) rather than firing and hitting the limit.

### Reducing call volume

- **BTC regime caching** — `screener.py` caches BTC klines for 5 minutes, saving 2 calls per pipeline run
- **First-tick alignment** — `looper.py` now sleeps to the next 5-minute wall-clock boundary on startup instead of running immediately, preventing back-to-back pipeline runs
- **Intra-run pacing** — 0.4s gap between coin iterations in the screener spreads ~60 calls over ~24s instead of a rapid burst

---

## Gemini API

`core/gemini.py` is kept intact and unused. Credentials in `config.py` are optional. The module is available for future optional integrations.

---

## Dashboard

```bash
python3 dash/app.py
```

Opens at `http://localhost:5000`. Read-only performance dashboard with equity charts, trade stats, and a compounding projection. Both pages are unscrollable single-screen apps — the viewport is locked and content fills the available height via flexbox.

### Features
- **Bot control strip** at the top of the dashboard — status dot (green/grey), looper status, Start/Stop button, and a link to the live monitoring page
- **Live monitoring** at `/live` — position status, recent ticks, today's cycle stats, auto-refresh every 10s. The activity feed now shows trade metrics (symbol, direction, entry, TP, leverage) on TRADE_PLACED events and skip causes (cooldown reason, screener/selector errors) on skipped ticks
- **API control** — start/stop the looper or run a single pipeline tick from the browser via POST endpoints
- **Date filter** — inline date editor (✎) on the hero PnL block. If the filter excludes all trades, a banner appears with a reset link — the page stays interactive
- **Equity chart** — toggle between history and projection mode. Pinch/scroll/drag zoom

### Bot control endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/api/bot/status` | GET | Looper state, position, today stats |
| `/api/looper/start` | POST | Start looper in background thread |
| `/api/looper/stop` | POST | Signal looper to stop gracefully |
| `/api/pipeline/once` | POST | Run one pipeline tick (screener → selector → order) |

---

## Profitability expectations (v4)

### The strategy bet, restated

This bot bets on two things:
1. Screening the entire altcoin market every 5 minutes can consistently identify a coin that will move one structural level (or 0.8 ATRs for momentum entries) in the trade direction before reversing.
2. When a screener-selected coin moves against the entry, the Gridient DCA grid will recover profitably — not just break even — because the market doesn't go one way forever, and a trending coin's pullback is statistically a dip to buy.

Both bets compound: each cycle trades a *percentage* of the current account (0.25% by default), so even modest per-cycle gains compound exponentially.

### The Gridient profit equation

The reversal risk score (v4 tightened) drives Gridient TP placement asymmetrically:

| Reversal risk | Structure break | DCA spacing | TP behavior |
|---|---|---|---|
| **Low (0.0–0.25)** | No close below swing level (wicks only) | Tight (≤0.5 ATR from mark) | **Full geo TP** (0.3+ ATR profit) |
| **Medium (0.25–0.55)** | 1-2 closes below level, normal volume | Standard | Scaled |
| **High (0.55+)** | 3+ closes below level, volume confirming | Expanded | Compressed (fast exit) |

In a healthy pullback — the expected case for a screener-selected trending coin — reversal risk stays low, and filled DCA tiers exit at full geometric TP for profit. The v4 structure-break threshold (3/4 closes required, up from 2/4) reduces false positives, keeping Gridient in profit mode more often.

### Per-cycle economics (real numbers, $100 account)

A trade's gross profit before fees is `margin × achieved_ROM`. At 0.25% margin ($0.25) and typical 22–27% achieved ROM:

- **Clean TP cycle:** ~$0.055–0.068 gross (before fees)
- **Gridient recovery cycle:** ~$0.035–0.050 gross (staggered TP exits)
- **Cycle stop loss:** –$5.00 (5% of account, the emergency exit)

**Fees per cycle** (deducted from gross, not negligible at micro sizes):

| Mode | Entry type | Entry fee | Exit fee | Total | As % of $0.0625 gross |
|------|-----------|----------|---------|-------|---------------------|
| Mode A (momentum) | Taker 0.055% | ~$0.0037 | Maker 0.02% ~$0.0014 | ~$0.005 | ~8% |
| Mode B (pullback) | Maker 0.02% | ~$0.0014 | Maker 0.02% ~$0.0014 | ~$0.003 | ~5% |
| Mode C (reversal) | Maker 0.02% | ~$0.0014 | Maker 0.02% ~$0.0014 | ~$0.003 | ~5% |

Fees are charged on the notional value, not margin — so they're amplified by leverage. At $50 wallet with 41× leverage, the fee-to-gross ratio roughly doubles. At $10 wallet (margin override), it's worse still. **Below $50, the fee structure meaningfully erodes returns.**

**Net profit examples:**

- Mode A clean TP: $0.0625 gross − $0.005 fees = **~$0.057** per cycle (0.057% of $100)
- Mode B clean TP: $0.0625 gross − $0.003 fees = **~$0.060** per cycle
- Gridient recovery: typically 60–80% of clean TP return → **~$0.035–0.050** net

### The asymmetry (why entry quality matters)

One cycle stop (−$5.00) costs roughly **80–100 profitable trades** to break even. A single bad week with 2 cycle stops across 25 trades wipes a month of gains.

This asymmetry is why:
- The screener and entry-quality gates are deliberately strict — they should skip 80–90% of ticks
- `SELECTOR_SKIP` appearing most often in the monitoring summary is healthy behavior
- The cycle stop rate (in `cycle_log.csv`) is the primary health metric, not the daily PnL

A healthy bot should show fewer than 1 cycle stop per 25–30 completed cycles. If that rate climbs, entry-quality thresholds (`MIN_SCREENER_SCORE`, `MIN_ROM_PCT`, confidence floor) need tightening.

### What to expect (realistic)

- **Good day:** 8–14 trades, no cycle stop → **+$0.40–0.80** (0.4–0.8% of $100)
- **Normal week:** 40–60 trades across 5–7 days, 0–1 cycle stop → **+$1.50–3.50**
- **Bad week:** 2+ cycle stops → likely net loss

These are ballpark estimates, not guarantees. Actual results depend on market conditions, screener quality, and the gap between testnet and live fills.

### What the v4 improvements do

| Change | Impact |
|---|---|
| Momentum entry mode (A) | 8–12 fast-fill trades/day from breakout continuations |
| Pullback timeout + trend-decay guard | Prevents capacity waste on unfilled limits |
| Range reversal mode (C) | 2–4 extra trades/day in CHOPPY conditions |
| Breakout screener bonus (+0.10) | Biases screener toward momentum-eligible coins |
| Tightened structure break (3/4 closes) | Keeps Gridient in profit mode during healthy pullbacks |
| Gridient DCA recovery | Filled tiers exit at profit when the trend resumes |

| Asymmetric TP scaling | Full profit on healthy pullbacks, fast exit on break-risk |

### Things that can derail profitability

1. The screener can't find trending coins → many skipped cycles, low activity
2. Extended CHOPPY market → all three modes fail to trigger, throughput drops
3. Pullback entries don't fill → but only 10 min wasted before adapting
4. Consecutive deep dips → rare with screener-filtered coins, but Gridient needs 2–3 tiers sometimes — slows recovery but still exits at profit

---

## Disclaimer

No stop-loss on individual trades. The Gridient grid and cycle stop guard are the only risk controls. A sudden sustained move can trigger the cycle stop or, in extreme cases, approach account depletion before the PM runs. Always test on Testnet first. Never deploy funds you cannot afford to lose.
