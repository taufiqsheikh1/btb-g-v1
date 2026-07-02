# BTB-G v3 — Autonomous Algo Scalping Bot

BTB-G v3 is a fully autonomous cryptocurrency scalping bot for Bybit Linear Perpetual markets. All trading decisions — coin selection, direction, entry, take-profit, Gridient management, and emergency exit — are made by deterministic Python logic with zero AI calls during trading.

(v3 improves entry quality with regime-directional screening, pullback limit entries, TP level recency filtering, directional confidence scoring, and post-cycle-stop cooldowns — all designed to push the bot toward the ideal of "TP fills cleanly, Gridient rarely fires.")

---

## Strategy overview

### The core idea

Every 5 minutes the bot scans all Bybit USDT perpetual pairs, identifies the single highest-quality trending coin that is moving in harmony with BTC's macro direction, and enters a small leveraged position via a pullback limit order — buying dips in uptrends, selling rips in downtrends. A take-profit order is placed at the nearest recent structural resistance (long) or support (short) level, pulled back slightly from the level for safety. If the trade goes right, the TP fills automatically and the cycle ends. If it doesn't, Gridient takes over. After a cycle-stop emergency exit, the bot enters a mandatory cooldown before taking another trade.

**The goal is simple: get the entry right so often that Gridient rarely needs to do its job.**

---

## Capital allocation and position sizing

### Account size and margin per trade

The bot is designed for a **$100 account** with `ORDER_SIZE_PCT = 0.25`. This means each trade risks **$0.25 of margin** — 0.25% of the wallet per cycle.

This is intentionally tiny. Here's why it matters:

- **Gridient rescue affordability.** Each DCA tier uses the **same fixed margin** as the initial entry (`order_size_usd`). On a $100 account with 0.25% sizing, that's $0.25 per tier. With `MAX_DCA_TIERS = 3`, the worst-case total deployed is $1.00 (initial entry + 3 DCA tiers). The `MAX_DCA_BUDGET_PCT = 15` sets a hard cap ($15) that the cumulative total must never exceed — the budget is not dynamically split across tiers; it is a safety ceiling that, at current sizing, is never close to being reached. As the account grows, both the per-tier margin and the budget cap scale with it.
- **Cycle stop room.** With a 10% cycle stop (`CYCLE_STOP_PCT = 10.0`), the account can absorb a $10 adverse swing before the emergency exit fires. That's 40× the initial margin — a very wide buffer relative to the position size.
- **Compounding stays intact.** Because each loss is so small in absolute terms, a bad cycle doesn't materially impair the account's ability to run the next cycle at the same capacity.

### Why BTC is blacklisted

BTC's minimum order quantity on Bybit exceeds the notional value of a $0.25 margin position at any reasonable leverage. It is excluded via `BLACKLISTED_PAIRS` in `config.py` (defaults to `["BTCUSDT"]`), enforced at two points: the screener's ticker pre-filter (so it's never even scored as a candidate) and a defensive re-check in the selector (in case `screener_output.json` is stale or hand-edited). BTC candles are still fetched for regime analysis (BULLISH/BEARISH/CHOPPY) — it's just never selected as a trade itself. Add more symbols to the list if other pairs have the same minimum-size problem.

---

## Leverage: duration-tiered, return-targeted

Leverage is not fixed. The selector classifies each trade into one of three duration tiers based on how far the safe TP is from entry (measured in ATR units), then solves leverage to hit that tier's ROM target on the anticipated move.

### Duration tiers

| Tier | ATR range | ROM target | Min ROM | Est. duration | Priority |
|------|-----------|-----------|---------|--------------|----------|
| **scalp** | 0.5 – 1.5 ATR | 25% | 15% | ~15 min | Preferred |
| **short** | 1.5 – 3.0 ATR | 35% | 20% | ~1 hour | Fallback |
| **swing** | 3.0+ ATR | 50% | 30% | ~4 hours | Last resort |

The bot always prefers the shortest viable tier. The scalp tier is the default. A longer tier is only chosen if its **ROM-per-minute** (achieved ROM ÷ estimated duration) beats the shorter tier's by at least `TIER_UPGRADE_THRESHOLD` (default 1.5×). This means a swing trade must deliver 50% more return per minute than the scalp to displace it.

```
leverage = floor(tier_rom_target / (move_pct × 100))
rom_per_min = achieved_rom / tier_est_minutes
```

**Example (scalp):** Safe TP is 0.9% from entry (1.0 ATR), scalp tier selected:
```
leverage = floor(25 / 0.9) = 27×   →   achieved ROM = 0.9 × 27 × 100 = 24.3%
rom_per_min = 24.3 / 15 = 1.62
```

**Example (short):** Safe TP is 2.0% from entry (2.0 ATR), only short tier qualifies:
```
leverage = floor(35 / 2.0) = 17×   →   achieved ROM = 2.0 × 17 × 100 = 34%
rom_per_min = 34 / 60 = 0.57
```

If no tier matches (move too small for even the scalp minimum, or achieved ROM below the tier's floor), the selector falls back to the global `ROM_TARGET_PCT` setting.

`TIER_UPGRADE_THRESHOLD` is configurable: raise it toward 2.0+ to stay in scalp mode more aggressively; lower it toward 1.2 to allow more swing entries when they offer meaningfully better time-adjusted returns.

The chosen tier name, estimated duration, and ROM-per-minute are written to `decision.json` for every trade so you can audit which tier was selected and why.

Leverage is always floored (never rounded up) and clamped to the symbol's max leverage. If the achieved ROM at max leverage is below the tier's `min_rom`, the trade is skipped. If the order value is below Bybit's $5.1 minimum notional, margin (not leverage) is raised just enough to clear it.

### Leverage and liquidation on cross margin

The bot operates on **cross margin**. This is a deliberate choice:

- The entire $100 wallet backs each position.
- A $0.25 margin position at 29× leverage is only ~$7.25 notional. The coin would need to move nearly the entire account's worth against you before liquidation is possible — effectively impossible in normal market conditions.
- Cross margin eliminates the per-position liquidation risk that isolated margin creates. The cycle stop guard is the real floor, not a liquidation price.

**The risk on cross margin is not liquidation. It is accumulated unrealised loss while the position is held open.** If the coin moves sharply against the entry and the DCA grid fills, capital is tied up waiting for recovery. The cycle stop guard prevents this from becoming a permanent drain.

---

## Risk management

### Layer 1 — Entry quality (primary defence)

The most important risk control is **not entering bad trades in the first place**. The screener and selector work together to enforce this:

- 4-stage screener filters 600+ pairs down to the top 5 on trend clarity, liquidity, volatility, and momentum alignment. Blacklisted pairs (see above) are excluded before scoring even starts.
- The selector runs five hard entry-quality gates before any TP or leverage math happens. Any single failure skips the trade outright — these are deliberately strict, not scored:
  1. **Candle body confirmation** — rejects if the current 15m candle is already a large momentum candle (> 0.7× ATR body) in the trade's direction. Prevents buying/selling into a move that's likely already over by the time the order fills.
  2. **VWAP proximity** — rejects if entry is more than 0.5× ATR from VWAP on the wrong side. Far-from-VWAP entries tend to be momentum chases that mean-revert before continuing.
  3. **RSI extreme** — rejects LONG above RSI 72 or SHORT below RSI 28. Entries at RSI extremes are statistically likely to pause or reverse before reaching TP.
  4. **Required volume spike** — rejects if volume spike is below 1.3×, regardless of how well the trade scores elsewhere. A move without participation lacks conviction.
  5. **Structural proximity** — rejects if entry is more than 0.4× ATR from the nearest swing level. An entry with no nearby support/resistance is "in open air" with no structural reason to hold or continue.
- The selector then applies a profitability gate: if the safe TP (after a 15% pullback from the structural level) cannot return at least `MIN_ROM_PCT` on margin even at the symbol's max leverage, the trade is skipped entirely. **Note on fees:** Bybit's maximum taker fee at 100× leverage is approximately 15% of margin. The bot's ROM targets (20–35+%) are set well above this threshold, so fees do not threaten per-cycle profitability. Maker exits (Limit TP type) reduce this further.
- A 7-factor confidence score (ADX, RSI, EMA stack, VWAP, volume spike, BB squeeze, 1h EMA) must clear a threshold before any order is placed.
- Counter-regime trades (e.g. LONG when BTC is BEARISH) require a higher confidence score (70 vs 55).
- BTC regime CHOPPY can optionally be skipped entirely (`SKIP_CHOPPY_REGIME = True`) instead of falling back to the orderbook-imbalance tiebreak — CHOPPY entries tend to be the lowest quality since there's no clear macro direction to lean on.

**Every gate that fires is a trade that didn't need Gridient.** This is the real profitability driver.

### Layer 2 — Gridient (secondary defence)

Gridient (Grid + Gradient) is the unified rescue system. Every 15 minutes while a position is open, the Position Manager deploys DCA limit orders at geometric ATR distances below the mark (long) or above (short). When the trade goes against entry, these orders average down the cost basis. As price recovers, the staggered TP ladder exits the position layer by layer.

Each DCA order carries its own embedded take-profit positioned at a geometric ATR distance, and all geometry scales dynamically with a continuously computed reversal risk factor.

Key parameters:
- `MAX_DCA_TIERS = 3` — maximum rescue tiers
- `MAX_DCA_BUDGET_PCT = 15` — hard cap as % of current wallet balance (recomputed each PM cycle, measured in margin value without leverage). This is a ceiling, not a pool — each tier consumes the same fixed `order_size_usd` margin, and placement stops if the cumulative total would exceed this cap.
- `GEO_RATIO = 1.5` — geometric progression ratio (each tier is 1.5× further than the previous)

**Designed to be used rarely.** When Gridient fires frequently, entry quality has degraded — the screener thresholds or confidence floor should be reviewed.

#### Reversal risk scoring

Every 5 minutes while a position is open, `core/risk_score.py` computes a **reversal risk score** (0.0–1.0) from four signals:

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
if drop_pct >= CYCLE_STOP_PCT (10%):
    cancel all orders → market close → log cycle
```

`current_equity` includes unrealised PnL in real time (Bybit's `total_wallet_balance`). A 10% stop means the account can absorb a **$10 loss** before the emergency exit fires. At $0.25 initial margin and a $25 DCA budget, hitting this stop requires a severe, sustained adverse move with all DCA tiers filled and still going wrong.

**This stop is the backstop against rare black-swan events, not a normal exit mechanism.** If it fires more than once every 20–30 cycles, entry quality needs to be fixed.

---

## Why pm.py should rarely be needed

The PM runs Gridient — the rescue system. A healthy bot should spend most of its time in this pattern:

```
Screener → Selector → Order placed → TP fills → Cycle ends cleanly
```

The PM is only active when price moves against the entry. The goal is to make entries precise enough that this is the exception, not the rule.

How to measure this: track `cycle_log.csv`. If the majority of outcomes are `TP_HIT`, the strategy is working as intended. If `CYCLE_STOP` events appear regularly, the entry gates need tightening.

---

## Post-cycle-stop cooldown (v3)

After a CYCLE_STOP emergency exit, the bot writes a `cooldown.json` file and **skips the next `COOLDOWN_CYCLES` 5-minute ticks** before it can place another trade. Default is 2 cycles (10 minutes of mandatory silence).

This exists for one reason: a market that just triggered a cycle stop is likely still hostile. Jumping straight back in is revenge trading. The cooldown forces a pause — by the time it expires, the next screener run will see fresh candles and a potentially different market structure.

The cooldown file lives at `logs/cooldown.json` and is automatically cleaned up when it expires. If a cycle stop fires, you'll see `🧊  Cooldown set` in the PM output and `🧊  Cooldown from CYCLE_STOP` in subsequent looper ticks.

Set `COOLDOWN_CYCLES = 0` in config to disable this feature entirely.

---

## How the strategy works — step by step

**Opening a trade:** Every 5 minutes the bot scans all USDT perpetual pairs, scores them through a 4-gate pipeline, and picks the top candidate (blacklisted pairs excluded). The selector then runs five entry-quality gates (candle body, VWAP proximity, RSI extreme, required volume spike, structural proximity) — any failure skips the trade before TP or leverage are even calculated. If it passes, the safe TP is calculated, the move is classified into a duration tier (scalp / short / swing) based on ATR distance, and leverage is solved to hit that tier's ROM target. The scalp tier is always preferred; a longer tier only wins if it delivers significantly better ROM per minute. If the expected return falls below the tier's minimum ROM, or confidence is below threshold, the trade is skipped.

**When the trade goes right:** Price reaches the safe TP. The order fills automatically. Cycle ends cleanly. The bot waits for the next screener cycle.

**When the trade goes wrong:** Price moves against the entry. No stop-loss fires on the individual position. Instead, Gridient takes over — the Position Manager deploys DCA limit orders at geometric ATR distances below (or above for shorts) the current market price, each with its own embedded TP, all scaled dynamically by reversal risk. The grid averages down the cost basis so that when price recovers even partially, the staggered TP ladder exits profitably layer by layer.

**Emergency exit:** At the start of every PM cycle, if wallet equity has dropped more than `CYCLE_STOP_PCT` (10%) below `cycle_start_balance`, the bot cancels all orders and closes at market price immediately.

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
│
├── logs/
│   ├── screener_output.json   ← Screener → selector
│   ├── decision.json          ← Selector → order
│   ├── last_order.json        ← Order → pm (includes cycle_start_balance)
│   ├── gate_skip_log.csv      ← Screener gate rejections
│   ├── pm_history.csv         ← Every PM action with prices and reasons
│   ├── pm_state.json          ← Persisted PM state (grid age, last TP run)
│   └── cycle_log.csv          ← Per-cycle outcome: start balance, end balance, PnL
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

# Pair blacklist — never selected as a candidate, still used for regime analysis
BLACKLISTED_PAIRS = ["BTCUSDT"]

# CHOPPY regime handling
SKIP_CHOPPY_REGIME = False # True = skip the cycle entirely in CHOPPY BTC regime
                            # instead of falling back to orderbook imbalance

# Cycle stop-loss — 10% of account, not 5%
CYCLE_STOP_PCT   = 10.0    # Exit everything if equity drops this % from cycle start

# Gridient grid
MAX_DCA_TIERS      = 3     # Max rescue tiers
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

### Interactive CLI

```bash
python3 main.py
```

Options: run pipeline once, start looper, view PnL history.

### Individual stages (for testing)

```bash
python3 -m core.screener      # Scan market → logs/screener_output.json
python3 -m flow.selector      # Select trade → logs/decision.json
python3 -m flow.order         # Place entry  → logs/last_order.json
python3 -m flow.pm            # Run PM once
python3 -m flow.pnl           # Fetch PnL history
python3 -m core.risk_score    # Compute reversal risk for open position (test)
```

---

## Loop cadence

```
Every 5 minutes:
  ├── Position open?
  │     Yes → Compute reversal risk (risk_score.py)
  │           ├── Risk jumped ≥0.30 since last tick?
  │           │     Yes → Run pm.py NOW (out-of-cycle)
  │           │
  │           └── Has 15 minutes passed since last PM run?
  │                 Yes → Run pm.py (normal cadence)
  │                 No  → Wait
  │
  └── No position → Run full pipeline:
        [1/3] screener.py   → find best coin
        [2/3] selector.py   → decide entry, safe TP, check gates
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

**v3: Minimum score threshold** — If the top-ranked coin's composite score is below `MIN_SCREENER_SCORE` (default 0.30), the entire cycle is skipped. No trade in weak conditions is better than a 50/50 dice roll.

**v3: BTC macro-trend filter** — If BTC's 1h ADX is below `MIN_BTC_ADX` (default 18), the screener returns empty immediately. No macro trend in the market leader means altcoin direction is unreliable — the bot sits out rather than guessing.

Top 5 scores saved to `screener_output.json`.

---

## Trade selection (selector.py)

**Coin:** Top composite score from screener — no re-ranking. Blacklisted pairs are filtered again here as a defensive check in case `screener_output.json` is stale.

**No redundant data fetching:** the screener already computes a full indicator snapshot (candles, ATR, RSI, VWAP, swing levels, etc.) for its top 5 candidates and writes it into `screener_output.json`. The selector reuses that exact snapshot for the winning coin instead of calling the exchange again for the same klines — the data is seconds old, so re-fetching would just be a duplicate API call for an unchanged answer.

**Direction:**

| BTC Regime | Direction |
|---|---|
| BULLISH | LONG (locked) |
| BEARISH | SHORT (locked) |
| CHOPPY | Live orderbook: bid-heavy → LONG, ask-heavy → SHORT, neutral → LONG. Or skipped entirely if `SKIP_CHOPPY_REGIME = True`. |

**v3: Pullback entry —** When `PULLBACK_ENTRY_ENABLED` is enabled, instead of entering at the current close, the bot places limit orders at a pullback target: the midpoint between VWAP and EMA21, clamped to at most 0.3× ATR from the current price and never beyond the nearest swing level. For LONG this means buying the dip toward fair value; for SHORT it means selling the rip. If the price is already near VWAP/EMA21 (within 0.15× ATR), the entry stays at the current close — no pullback needed. The entry source (current close or pullback target) is recorded in `decision.json` for auditability.

**Entry-quality gates — run before any TP or leverage math, any failure is a hard SKIP:**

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

**Duration tier selection + leverage:** After the safe TP is set, the selector classifies the trade into the shortest viable duration tier based on how many ATRs the safe-TP move covers, then solves leverage to hit that tier's ROM target. A longer tier only displaces a shorter one if its ROM-per-minute is at least `TIER_UPGRADE_THRESHOLD`× better. If no tier matches, the selector falls back to the global `ROM_TARGET_PCT`.

```
leverage = floor(tier_rom_target / (move_pct × 100))
```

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
| `screener_output.json` | screener | selector | Top 5 coins with full indicator snapshot, including raw candles — reused by the selector instead of being re-fetched |
| `decision.json` | selector | order, pm | Trade decision: symbol, direction, entry, safe TP, raw TP, RoM, confidence, verdict, duration tier, ROM-per-minute, instrument info (reused by order.py) |
| `last_order.json` | order | pm | Order receipt + `cycle_start_balance` |
| `gate_skip_log.csv` | screener | — | Every coin rejected at each gate |
| `pm_history.csv` | pm | — | Every PM action: DCA placements, TP recals, exits + reversal_risk, risk_signals |
| `pm_state.json` | pm | pm | Persisted state: last TP run timestamp |
| `cycle_log.csv` | pm | dashboard | Per-cycle: start balance, end balance, PnL USD, PnL %, outcome, reversal_risk, risk_adjusted |

**Key metric to watch:** In `cycle_log.csv`, the ratio of `TP_HIT` to `CYCLE_STOP` outcomes is your primary signal of entry quality. A healthy bot sees `CYCLE_STOP` rarely.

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

Opens at `http://localhost:5000`. Read-only — never touches positions or orders.

---

## Profitability expectations (v3)

### The strategy bet, restated

This bot bets on one thing: that screening the entire altcoin market every 5 minutes, filtered by BTC macro regime, can consistently identify a coin that will move a single structural level in the trade direction before it reverses. It compounds this bet by entering on pullbacks to fair value (better price = closer TP) and by refusing to trade when conditions are ambiguous (min score, BTC ADX filter, cooldown).

When this bet is correct — TP fills cleanly. When it's wrong — Gridient averages down and waits for a bounce. At $0.25 margin per trade, the probability of blowing through 3 DCA tiers and the 10% cycle stop on a $100 account is very low (the coin would need a sustained >13% adverse move with no bounce — rare for a coin that passed the screener's liquidity and volatility gates).

### What the v3 improvements do

| Change | Impact |
|---|---|
| Regime-directional screener bonus | Fewer "fighting the coin's own trend" entries |
| Minimum screener score | No trades on low-conviction setups |
| BTC ADX macro filter | No trades when the market leader has no trend |
| Pullback entry on VWAP/EMA dips | Closer TP = higher fill probability per trade |
| TP recency filtering | No more anchoring to stale levels from hours ago |
| Directional ADX confidence | Strong trend ≠ good trade unless direction matches |
| Post-cycle-stop cooldown | No re-entering a hostile market immediately |

### What you should expect

**On a $100 testnet account:**

- **Trades per day:** 3–10 in normal markets, 0–3 in weak markets, 8–20 in strong trending markets
- **Win rate (TP_HIT):** 55–70% of entries should hit TP cleanly without Gridient intervention
- **Cycle-stop events:** Should be rare (<10% of cycles). If >20%, entry gates need tightening
- **Daily PnL:** Cents, not dollars. At 0.25% margin, a winning trade nets ~$0.05–0.08. This is a proof-of-concept size.

**The real question is not whether you'll get rich on $100 — it's whether the strategy proves itself.** If it does, scaling to a $1,000 or $10,000 account with the same 0.25% risk per trade changes the math from "cents per day" to "dollars per day" without changing the strategy logic at all.

**Things that can derail profitability:**

1. The screener can't find trending coins → many skipped cycles, low activity
2. Pullback entries don't fill → price keeps running without you; missed profit
3. Gridient fires frequently → entry quality is poor; revisit screener thresholds
4. Fees on low-margin trades → even with limit-TP exits, the taker entry fee is real; consider maker-only entry as a future optimization

**Bottom line:** v3 is a well-armored version of the strategy with multiple layers of "don't trade unless it's worth it." The edge is theoretical — no backtest or live track record exists yet. The bot is a reasoned hypothesis, not a proven system. Run it on testnet, watch `cycle_log.csv`, and let the data tell you if the hypothesis holds.

---

## Disclaimer

No stop-loss on individual trades. The Gridient grid and cycle stop guard are the only risk controls. A sudden sustained move can trigger the cycle stop or, in extreme cases, approach account depletion before the PM runs. Always test on Testnet first. Never deploy funds you cannot afford to lose.
