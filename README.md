# BTB-G v2 — Autonomous Algo Scalping Bot

BTB-G v2 is a fully autonomous cryptocurrency scalping bot for Bybit Linear Perpetual markets. All trading decisions — coin selection, direction, entry, take-profit, DCA rescue grid management, and emergency exit — are made by deterministic Python logic with zero AI calls during trading.

---

## Strategy overview

### The core idea

Every 5 minutes the bot scans all Bybit USDT perpetual pairs, identifies the single highest-quality trending coin, and enters a small leveraged position. A take-profit order is placed at the nearest structural resistance (long) or support (short) level, pulled back slightly from the level for safety. If the trade goes right, the TP fills automatically and the cycle ends. If it doesn't, a rescue grid takes over.

**The goal is simple: get the entry right so often that the rescue grid rarely needs to do its job.**

---

## Capital allocation and position sizing

### Account size and margin per trade

The bot is designed for a **$100 account** with `ORDER_SIZE_PCT = 0.25`. This means each trade risks **$0.25 of margin** — 0.25% of the wallet per cycle.

This is intentionally tiny. Here's why it matters:

- **DCA rescue affordability.** With `MAX_DCA_BUDGET = $25`, the rescue grid has 100× the initial margin to work with. A $0.25 entry can be rescued by up to 3 DCA tiers before hitting the budget cap.
- **Cycle stop room.** With a 10% cycle stop (`CYCLE_STOP_PCT = 10.0`), the account can absorb a $10 adverse swing before the emergency exit fires. That's 40× the initial margin — a very wide buffer relative to the position size.
- **Compounding stays intact.** Because each loss is so small in absolute terms, a bad cycle doesn't materially impair the account's ability to run the next cycle at the same capacity.

### Why BTC is blacklisted

BTC's minimum order quantity on Bybit exceeds the notional value of a $0.25 margin position at any reasonable leverage. It is excluded via `BLACKLISTED_PAIRS` in `config.py` (defaults to `["BTCUSDT"]`), enforced at two points: the screener's ticker pre-filter (so it's never even scored as a candidate) and a defensive re-check in the selector (in case `screener_output.json` is stale or hand-edited). BTC candles are still fetched for regime analysis (BULLISH/BEARISH/CHOPPY) — it's just never selected as a trade itself. Add more symbols to the list if other pairs have the same minimum-size problem.

---

## Leverage: dynamic, return-targeted

Leverage is not fixed. It is solved per trade to hit `ROM_TARGET_PCT` (set in `config.py`, default 35%, pick a value in the 30–40% band) based on the actual anticipated price move to the safe TP.

```
leverage = ROM_TARGET_PCT / (move_pct × 100)
```

**Example:** If the safe TP is 1.2% from entry and `ROM_TARGET_PCT = 35`:
```
leverage = 35 / 1.2 ≈ 29× → floored to 29×
```

This means leverage rises when the TP is close (small move needs more leverage to be worth it) and falls when the TP is far (large move is already profitable at lower leverage). It scales naturally to the opportunity, not to an arbitrary fixed multiplier.

Leverage is always floored (never rounded up) and clamped to the symbol's max leverage. If clamping pushes the achieved RoM below `MIN_ROM_PCT`, the trade is skipped — `ROM_TARGET_PCT` should always sit above `MIN_ROM_PCT` so this only happens when the symbol's max leverage genuinely can't reach the floor. If the resulting order value is still below Bybit's $5.1 minimum notional even at the clamped leverage, margin (not leverage) is raised just enough to clear it — leverage stays anchored to the RoM target.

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
- The selector then applies a profitability gate: if the safe TP (after a 15% pullback from the structural level) cannot return at least `MIN_ROM_PCT` on margin even at the symbol's max leverage, the trade is skipped entirely.
- A 7-factor confidence score (ADX, RSI, EMA stack, VWAP, volume spike, BB squeeze, 1h EMA) must clear a threshold before any order is placed.
- Counter-regime trades (e.g. LONG when BTC is BEARISH) require a higher confidence score (70 vs 55).
- BTC regime CHOPPY can optionally be skipped entirely (`SKIP_CHOPPY_REGIME = True`) instead of falling back to the orderbook-imbalance tiebreak — CHOPPY entries tend to be the lowest quality since there's no clear macro direction to lean on.

**Every gate that fires is a trade that didn't need the rescue grid.** This is the real profitability driver.

### Layer 2 — DCA rescue grid (secondary defence)

When a trade goes against the entry, the Position Manager (running every 15 minutes) deploys a rescue grid of limit buy orders at structural support levels below the mark price (for longs) or structural resistance above (for shorts). Each DCA tier has its own take-profit order.

The rescue grid averages down the cost basis so that when price recovers even partially, all layers can exit profitably.

Key parameters:
- `MAX_DCA_TIERS = 3` — maximum rescue tiers
- `MAX_DCA_BUDGET = $25` — hard dollar cap across all DCA tiers
- Tiers are anchored to swing levels; ATR multiples used as fallback
- Minimum 0.5× ATR spacing from mark; minimum 0.4× ATR between tiers

**The rescue grid is designed to be used rarely. When it fires frequently, it means entry quality has degraded — the screener thresholds or confidence floor should be reviewed.**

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

The PM is the rescue system. A healthy bot should spend most of its time in this pattern:

```
Screener → Selector → Order placed → TP fills → Cycle ends cleanly
```

The PM is only active when price moves against the entry. The goal is to make entries precise enough that this is the exception, not the rule.

How to measure this: track `cycle_log.csv`. If the majority of outcomes are `TP_HIT`, the strategy is working as intended. If `CYCLE_STOP` events appear regularly, the entry gates need tightening.

---

## How the strategy works — step by step

**Opening a trade:** Every 5 minutes the bot scans all USDT perpetual pairs, scores them through a 4-gate pipeline, and picks the top candidate (blacklisted pairs excluded). The selector then runs five entry-quality gates (candle body, VWAP proximity, RSI extreme, required volume spike, structural proximity) — any failure skips the trade before TP or leverage are even calculated. If it passes, it enters a small leveraged position sized to hit `ROM_TARGET_PCT` on the expected move. A take-profit order is placed at the nearest structural level, pulled back 15% toward entry for safety. If the expected return after that pullback is less than `MIN_ROM_PCT` (20%) even at max leverage, or confidence is below threshold, the trade is skipped.

**When the trade goes right:** Price reaches the safe TP. The order fills automatically. Cycle ends cleanly. The bot waits for the next screener cycle.

**When the trade goes wrong:** Price moves against the entry. No stop-loss fires on the individual position. Instead, the Position Manager deploys the DCA rescue grid — limit orders at lower structural support levels, each with its own TP. When price recovers, all layers exit profitably even if the initial entry was underwater.

**Emergency exit:** At the start of every PM cycle, if wallet equity has dropped more than `CYCLE_STOP_PCT` (10%) below `cycle_start_balance`, the bot cancels all orders and closes at market price immediately.

---

## Project structure

```
btb-g-v2/
│
├── core/
│   ├── exchange.py       ← All Bybit interaction: session, data, order placement
│   ├── indicators.py     ← Pure TA math: ATR, RSI, ADX, EMA, BB, VWAP, swing levels
│   ├── analysis.py       ← Builds multi-timeframe indicator snapshot for one symbol
│   ├── screener.py       ← Ticker pre-filter + 3-gate scoring pipeline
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
| `flow/selector.py` | Picks coin, direction, entry, safe TP, leverage; calls exchange only for wallet balance, instrument info, and (CHOPPY-only) orderbook — never re-fetches candles already computed by the screener | Re-fetching data the screener already has |
| `flow/order.py` | Places the entry order, reuses instrument info from `decision.json` when available | Screening or selection |
| `flow/pm.py` | Manages open position | Entry decisions |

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

# Dynamic leverage target — pick a value in the 30-40% band, above MIN_ROM_PCT
ROM_TARGET_PCT   = 35.0    # Leverage is solved per trade to hit this RoM on the safe TP

# Pair blacklist — never selected as a candidate, still used for regime analysis
BLACKLISTED_PAIRS = ["BTCUSDT"]

# CHOPPY regime handling
SKIP_CHOPPY_REGIME = False # True = skip the cycle entirely in CHOPPY BTC regime
                            # instead of falling back to orderbook imbalance

# Cycle stop-loss — 10% of account, not 5%
CYCLE_STOP_PCT   = 10.0    # Exit everything if equity drops this % from cycle start

# DCA rescue grid
MAX_DCA_TIERS    = 3       # Max rescue tiers
MAX_DCA_BUDGET   = 25.0    # Max total USD across all DCA tiers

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
```

---

## Loop cadence

```
Every 5 minutes:
  ├── Position open?
  │     Yes → Has 15 minutes passed since last PM run?
  │               Yes → Run pm.py
  │               No  → Wait
  │
  └── No position → Run full pipeline:
        [1/3] screener.py   → find best coin
        [2/3] selector.py   → decide entry, safe TP, check gates
        [3/3] order.py      → snapshot balance, place order
```

---

## Screener

Four-stage pipeline that reduces 600+ pairs to the top 5 candidates using the minimum API calls at each stage.

**Stage 0 — Ticker pre-filter (1 API call total)**
Single `get_all_tickers` call. Hard cuts on price, 24h volume ($30M min), open interest ($5M min), and price change (0.3%–20%). Surviving coins scored on volume, change %, OI, and spread.

**Stage 1 — Gate 1: Liquidity (1 call per coin)**
Live orderbook. Minimum $50K depth each side, spread ≤ 0.05%.

**Stage 2 — Gate 2: Volatility (1 call per coin)**
15m ATR must be 0.3%–4.5% of price. Eliminates dead movers and chaotic coins cheaply before fetching 1h data.

**Stage 3 — Gate 3: Trend + composite score (2 calls per coin)**
ADX ≥ 18 on 15m and 1h. Composite score weights: ADX 15m (24%), volume spike (20%), BB squeeze (20%), RSI neutrality (16%), ADX 5m (20%).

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

**Entry:** Current close price (from the reused snapshot).

**Entry-quality gates — run before any TP or leverage math, any failure is a hard SKIP:**

| Gate | Rule |
|---|---|
| Candle body | Skip if current 15m candle body > `0.7× ATR` and already extended in the trade's direction |
| VWAP proximity | Skip if entry is more than `0.5× ATR` from VWAP on the wrong side |
| RSI extreme | Skip LONG if RSI > 72, skip SHORT if RSI < 28 |
| Volume spike | Skip if volume spike < `1.3×` — required, not just scored |
| Structural proximity | Skip if entry is more than `0.4× ATR` from the nearest swing level |

**Raw TP:** Nearest structural level beyond `0.8× ATR` from entry:
1. Nearest swing high (LONG) or swing low (SHORT)
2. Bollinger Band upper/lower
3. `1.2× ATR` fallback

**Safe TP:** Raw TP pulled `TP_PULLBACK_PCT`% back toward entry.

```
Example: entry=1000, raw TP=1020, pullback=15%
  move = 20
  pull = 20 × 0.15 = 3
  safe TP = 1020 - 3 = 1017
```

**Dynamic leverage:** Solved to hit `ROM_TARGET_PCT` on the safe-TP move, floored (never rounded up) and clamped to the symbol's max leverage:

```
leverage = floor(ROM_TARGET_PCT / (move_pct × 100))
leverage = clamp(leverage, 1, symbol_max_leverage)
```

If the order value at that leverage is still below Bybit's $5.1 minimum notional, margin is raised just enough to clear it (leverage itself stays anchored to the RoM target, not bumped to fix sizing).

**Profitability gate:**
```
rom_pct = move_pct × leverage × 100   # leverage already solved above
if rom_pct < MIN_ROM_PCT → SKIP
```
This only fires when the symbol's max leverage isn't enough to reach `MIN_ROM_PCT` even after clamping — in normal conditions `ROM_TARGET_PCT` (sitting above `MIN_ROM_PCT`) is achieved directly.

**Confidence score (0–100):**

| Check | Points |
|---|---|
| ADX 15m > 25 | 20 (10 if 18–25) |
| RSI aligned with direction | 20 (10 partial) |
| EMA9 > EMA21 (LONG) or < (SHORT) | 15 |
| Price on correct side of VWAP | 15 |
| Volume spike > 1.5× | 15 (8 if 1.2–1.5×) |
| BB squeeze intensity > 0.3 | 10 (5 if 0.1–0.3) |
| 1h EMA stack aligned | 5 |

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

Runs every 15 minutes while a position is open.

### Cycle stop guard (runs first, every PM cycle)

```python
drop_pct = (cycle_start_balance - current_equity) / cycle_start_balance × 100
if drop_pct >= CYCLE_STOP_PCT:
    cancel all orders → market close → log cycle
```

`current_equity` is `total_wallet_balance` from Bybit — includes unrealised PnL in real time.

### DCA grid (every PM cycle after stop check)

**HOLD vs REPLACE decision:**
- REPLACE if mark price has moved ≥ `1.0× ATR` from where tiers were last placed
- REPLACE if grid is older than 4 hours
- REPLACE if no DCA orders are open
- HOLD otherwise

**When replacing:**
1. Cancel all existing DCA orders
2. Find zone anchors from `swing_levels()` — lows below mark for LONG, highs above for SHORT
3. Fill remaining tiers with ATR multiples if fewer swing levels than `MAX_DCA_TIERS`
4. Enforce minimum spacing between tiers and minimum distance from mark
5. For each DCA price, find nearest structural exit with ≥ `0.3× ATR` profit floor
6. Place each tier with its paired TP

### Hourly TP recalibration

Fires when ≥ 60 minutes since last run AND position notional ≥ 2 units. Replaces standalone reduce-only TP orders with fresh structural levels.

---

## Logs and artifacts

| File | Written by | Read by | Contents |
|---|---|---|---|
| `screener_output.json` | screener | selector | Top 5 coins with full indicator snapshot, including raw candles — reused by the selector instead of being re-fetched |
| `decision.json` | selector | order, pm | Trade decision: symbol, direction, entry, safe TP, raw TP, RoM, confidence, verdict, instrument info (reused by order.py) |
| `last_order.json` | order | pm | Order receipt + `cycle_start_balance` |
| `gate_skip_log.csv` | screener | — | Every coin rejected at each gate |
| `pm_history.csv` | pm | — | Every PM action: DCA placements, TP recals, exits |
| `pm_state.json` | pm | pm | Persisted state: last grid price, grid age, last TP run |
| `cycle_log.csv` | pm | dashboard | Per-cycle: start balance, end balance, PnL USD, PnL %, outcome |

**Key metric to watch:** In `cycle_log.csv`, the ratio of `TP_HIT` to `CYCLE_STOP` outcomes is your primary signal of entry quality. A healthy bot sees `CYCLE_STOP` rarely.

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

## Disclaimer

No stop-loss on individual trades. The DCA rescue grid and cycle stop guard are the only risk controls. A sudden sustained move can trigger the cycle stop or, in extreme cases, approach account depletion before the PM runs. Always test on Testnet first. Never deploy funds you cannot afford to lose.
