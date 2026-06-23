# BTB-G v1 — Autonomous AI Micro-Scalping Bot

BTB-G v1 is a fully autonomous cryptocurrency scalping bot for Bybit Linear Perpetual markets. It uses a multi-stage market screening pipeline, Google Gemini AI for trade selection and position management decisions, and a No-SL DCA strategy to capture short-term price expansions with dynamic leverage.

---

## Strategy Overview

The bot targets small, high-probability price moves using high leverage on a small margin position. There is no stop-loss. If a trade moves against the entry, the Position Manager deploys a DCA safety grid to average down and rescue the position. Every order — initial entry and all DCA tiers — carries an embedded partial take-profit. An hourly TP recalibration cycle actively manages exits on positions that have grown beyond the initial entry.

---

## Project Structure

```
btb-g-v1/
│
├── core/
│   ├── exchange.py          ← ALL Bybit interaction: session, data, order placement
│   ├── indicators.py        ← Pure TA math: EMA, ATR, RSI, ADX, BB, VWAP, swings
│   ├── gemini.py            ← Gemini API client: retries, structured schema support
│   ├── analysis.py          ← Multi-timeframe snapshot builder for a single symbol
│   └── screener.py          ← Ticker pre-filter + 3-gate screener + composite scoring
│
├── flow/
│   ├── gemini_screen.py     ← AI coin selection and execution parameter generation
│   ├── order.py             ← Entry order: leverage sync, qty calculation, placement
│   ├── pm.py                ← Position Manager: DCA grid + hourly TP recalibration
│   └── pnl.py               ← Fetch and display closed PnL history
│
├── dash/                    ← Web performance dashboard (Flask + Chart.js)
│   ├── app.py               ← Flask server: API routes + stats computation
│   ├── db.py                ← SQLite helpers: schema, insert, fetch, summary
│   ├── pnl.py               ← CLI: manual incremental PnL update
│   └── static/
│       ├── index.html       ← Single-page dashboard UI
│       ├── main.js          ← Chart rendering, data binding, UI interactions
│       └── style.css        ← Styles (Inter + JetBrains Mono)
│
├── logs/                    ← All generated artifacts (auto-created)
│   ├── screener_output.json
│   ├── gemini_decision.json
│   ├── last_order.json
│   ├── gate_skip_log.csv
│   ├── pm_history.csv
│   ├── pm_state.json
│   └── pnl_history.json
│
├── paths.py                 ← Central file path constants
├── config.py                ← Your credentials and settings (never commit)
├── config.py.example        ← Template — copy to config.py and fill in
├── looper.py                ← Autonomous loop entry point
├── main.py                  ← Interactive CLI dashboard
└── README.md
```

See [`dash/README.md`](dash/README.md) for full dashboard documentation.

---

## Architecture

### Core principle: strict separation of concerns

| Module | Responsibility |
|---|---|
| `core/exchange.py` | Single pybit session created at import time. Every Bybit API call — market data, order placement, cancellation, leverage — goes through here. Instrument info includes each symbol's max leverage. No other module imports pybit. |
| `core/indicators.py` | Pure math functions. Takes numbers in, returns numbers out. No I/O, no exchange knowledge. |
| `core/analysis.py` | Fetches 15m, 1h, and 5m candles for a symbol and computes the full indicator suite. Returns a flat snapshot dict used by both the screener and Gemini screen. |
| `core/screener.py` | Scores all tickers using free data, then runs a 3-gate filter to find the best scalping candidates. |
| `flow/gemini_screen.py` | Enriches screener output with live data, asks Gemini to select a coin and direction, resolves leverage and margin in pure Python, then asks Gemini to calculate entry and TP against those fixed values. Writes `gemini_decision.json`. |
| `flow/order.py` | Reads `gemini_decision.json`, syncs leverage on the exchange, calculates quantity, places the entry limit order. Writes `last_order.json`. |
| `flow/pm.py` | Manages the open position: DCA safety grid every 15 minutes, hourly TP recalibration, emergency market exit. |
| `looper.py` | Wall-clock aligned autonomous loop that orchestrates the full pipeline. |
| `main.py` | Interactive CLI dashboard for manual control. |

### Pipeline data flow

```
screener.py  →  [screener_output.json]
                       ↓
              gemini_screen.py  →  [gemini_decision.json]
                                          ↓
                                      order.py  →  [last_order.json]
                                                          ↓
                                                        pm.py
                                               (reads last_order.json
                                                and gemini_decision.json)
```

Each step is file-decoupled. Any step can be run standalone for testing without affecting the others.

---

## Setup

### Requirements

- Python 3.8+
- Bybit Unified Trading Account (UTA) with API keys enabled
- Google Gemini API key

### Install dependencies

```bash
pip install requests pybit
```

### Configure

```bash
cp config.py.example config.py
```

Edit `config.py`:

```python
BYBIT_API_KEY    = "your_bybit_key"
BYBIT_API_SECRET = "your_bybit_secret"

GEMINI_API_KEY   = "your_gemini_key"
GEMINI_MODEL     = "gemini-2.0-flash-lite"

TESTNET          = True     # True = paper trading, False = live

LEVERAGE         = 25       # Unused fallback (leverage is now resolved in gemini_screen.py)
ORDER_SIZE_PCT   = 0.25     # Margin per trade as % of wallet balance (e.g. 0.25 = 0.25%)

TP_ORDER_TYPE    = "Limit"  # "Limit" or "Market" — applies to all TP orders
```

Switch to live trading: set `TESTNET = False`. All exchange connections update automatically.

---

## Position Sizing

Order size and leverage are resolved dynamically each cycle in `gemini_screen.py`, in pure Python — Gemini never sets either value.

`ORDER_SIZE_PCT` sets the starting margin per trade as a percentage of your live Unified Trading wallet balance: `order_size_usd = balance × (ORDER_SIZE_PCT / 100)`. This happens before Gemini's first call.

Once Gemini picks a coin (Step 1), the bot fetches that symbol's max leverage from Bybit and resolves final leverage and margin before Gemini ever sees them:

1. `needed_leverage = ceil(5.1 / order_size_usd)` — the leverage required to bring this margin's order value up to Bybit's $5.1 USDT minimum.
2. **If `needed_leverage` fits under the symbol's max leverage** → leverage is set to `needed_leverage`. Margin stays exactly as configured.
3. **If the symbol's max leverage isn't enough on its own** → leverage is capped at max leverage, and margin is raised instead: `order_size_usd = 5.1 / max_leverage`. A warning is printed showing the override and what percentage of wallet balance it now represents.

This pre-determined `leverage` and `order_size_usd` are passed into Gemini's second call as fixed facts. Gemini calculates entry and TP, and from those derives a dynamic return-on-margin target based on setup quality — it does not choose or adjust leverage or margin.

`order.py` reads the final `leverage` and `margin_size_usd` straight from `gemini_decision.json`. `pm.py` reads the same from `last_order.json` to size all DCA tiers consistently.

Set `ORDER_SIZE_PCT` to **0.25 or less**.

The No-SL DCA strategy needs free margin available to deploy rescue grids. An oversized initial entry leaves no room to average down.

> Example: $100 wallet → `ORDER_SIZE_PCT = 0.15` → $0.15 margin. If max leverage on the chosen pair is 50x, leverage resolves to 34x ($0.15 × 34 ≈ $5.1). If max leverage is only 10x, margin is instead raised to $0.51 ($0.51 × 10 = $5.1), with a warning logged.

---

## Running the Bot

### Interactive dashboard

```bash
python3 main.py
```

| Option | Action |
|---|---|
| `1` | Run SGSO pipeline once |
| `2` | Start autonomous looper |
| `3` | View closed PnL history |
| `4` | Exit |

### Looper directly

```bash
python3 looper.py
```

### Individual modules (for testing)

```bash
python3 -m core.screener         # Market scan → logs/screener_output.json
python3 -m flow.gemini_screen    # AI selection → logs/gemini_decision.json
python3 -m flow.order            # Place entry order (needs gemini_decision.json)
python3 -m flow.pm               # Run Position Manager once
python3 -m flow.pnl              # Fetch PnL → logs/pnl_history.json
```

---

## Loop Cadence

**Every 5 minutes:**
- Check for active positions on the exchange.
- No position → run the full SGSO pipeline (Screener → Gemini → Order).
- Position open → hold until PM is due.

**Every 15 minutes (position open):**
- Run the Position Manager to audit and recalibrate the DCA safety grid.

**Every 60 minutes (position open, if ≥2 units filled):**
- Run hourly TP recalibration inside the PM cycle (see Position Management below).

Loop ticks are wall-clock aligned (:00, :05, :10 …) so cycles never drift regardless of how long processing takes.

---

## Screener

The screener runs in four stages. Each stage uses the cheapest available data and eliminates coins early to avoid wasting API calls downstream.

### Stage 0 — Ticker Pre-Filter (zero extra API calls)

`get_all_tickers` is a single call returning all Bybit linear pairs. The pre-filter scores every USDT pair using fields already present in that response.

**Hard cuts — coin eliminated immediately if:**
- Price below $0.00001 (dust)
- 24h turnover below $30M
- Open interest below $5M
- |24h change| below 0.3% (dead/ranging)
- |24h change| above 20% (blow-off or crash)
- No valid bid1/ask1 prices

**Pre-filter scoring (weights total 100%):**

| Signal | Weight | Logic |
|---|---|---|
| 24h Volume | 35% | Log-normalised against $30M floor |
| 24h Change % | 35% | Bell curve — peak score at 5–10%, tapers below 3% and above 15% |
| Open Interest | 20% | Log-normalised against $5M floor |
| Spread (bid1/ask1) | 10% | Tighter = higher score |

Survivors are ranked by pre-score. Only ranked survivors proceed to Gate 1, typically reducing 600+ pairs to 15–25.

### Stage 1 — Gate 1: Liquidity (one orderbook call per coin)

Fetches the live orderbook top 20 levels. Checks combined bid and ask depth ≥ $50K each side, and spread ≤ 0.05%.

### Stage 2 — Gate 2: Volatility (one 15m kline call per coin)

Computes 15m ATR. Coins with ATR% outside 0.3–4.5% of price are eliminated before fetching additional timeframes.

### Stage 3 — Gate 3: Trend + Full Scoring (two kline calls per coin)

`build_snapshot` reuses the 15m candles already fetched in Gate 2, then fetches 1h and 5m candles with 200ms pacing between each call to avoid rate limiting. Gate 3 checks ADX ≥ 18 on 15m and ≥ 15 on 1h. Passing coins receive a composite score and the top 5 are saved.

**Composite score weights:**

| Signal | Weight (no 5m) | Weight (with 5m) |
|---|---|---|
| ADX 15m | 35% | 24% |
| Volume spike | 25% | 20% |
| BB squeeze intensity | 25% | 20% |
| RSI neutrality (proximity to 50) | 15% | 16% |
| ADX 5m | — | 20% |

---

## AI Decision Flow

### Step 1 — Coin and direction selection (`gemini_screen.py`)

Top 5 screener candidates are enriched with live orderbook depth, recent trade flow, funding rate, open interest, and 5m candle context. Gemini selects the single best coin and direction with a written thesis.

### Leverage and margin resolution (pure Python, `gemini_screen.py`)

Once the coin is chosen, the bot fetches its max leverage from Bybit and resolves the final `leverage` and `order_size_usd` so order value clears the $5.1 USDT minimum — see [Position Sizing](#position-sizing) for the exact logic. This happens entirely in Python, between Gemini's two calls.

### Step 2 — Execution parameters (`gemini_screen.py`)

A fresh indicator snapshot is fetched for the chosen coin. Gemini receives the predetermined leverage and margin as fixed inputs and calculates:
- **Entry** — current close or a slightly improved structural level
- **TP** — nearest credible resistance (LONG) or support (SHORT), which implies a resulting return on margin given the fixed leverage — Gemini judges setup quality from the indicators to decide how far out that TP should sit, rather than targeting a fixed RoM band
- **Confidence** — 0–100; trades below 60 are skipped

Leverage and margin are not Gemini's to set in this step — they're already fixed.

---

## Position Management

PM runs every 15 minutes while a position is open. Each cycle does two things independently: DCA grid management and (conditionally) TP recalibration.

### DCA Grid Management (every PM cycle)

Gemini receives the full position state, live market indicators (15m ATR, RSI, swing levels), and orderbook imbalance. It returns one of three verdicts:

| Verdict | Action |
|---|---|
| `HOLD` | Grid is appropriately placed. No changes. |
| `REPLACE_GRID` | Grid is stale or misaligned. Existing DCA orders are cancelled and up to 3 fresh tiers are deployed at structurally meaningful levels, each with an embedded partial TP. |
| `CRITICAL_EXIT` | Position is in acute danger. All orders are cancelled and the full position is closed immediately via market order. |

DCA tiers are spaced minimum 0.5× ATR apart from the mark price. Total DCA allocation is capped at $25 USDT.

### Hourly TP Recalibration

TP management fires only when **both** conditions are met:

1. At least 60 minutes have passed since the last TP run (persisted in `logs/pm_state.json` — survives restarts)
2. Position notional ≥ 2 × (`order_size_usd` × leverage) — meaning at least one DCA has filled

When it fires, Gemini receives:
- Full position state (size, entry, mark price, PnL)
- All existing standalone TP orders with their prices and quantities
- Live market data (ATR, RSI, swing levels, orderbook)

Gemini returns `HOLD` (leave TPs untouched) or `REPLACE` (cancel all existing standalone TPs and deploy fresh ones at new structural levels). The ATR fallback and staircase de-duplication logic ensures valid prices even if Gemini targets are unavailable.

When a position is only one unit (initial entry, no DCAs filled), TP management is skipped entirely — the embedded partial TP on the entry order is sufficient.

---

## Order Types

| Order | Type | Notes |
|---|---|---|
| Entry | Always Limit | At Gemini-calculated entry price |
| Entry embedded TP | `TP_ORDER_TYPE` | Partial, attached to the entry order |
| DCA tier entry | Always Limit | Below mark (LONG) or above mark (SHORT) |
| DCA embedded TP | `TP_ORDER_TYPE` | Partial, attached to each DCA tier |
| Standalone TP (hourly) | `TP_ORDER_TYPE` | reduceOnly, placed at structural levels |
| Emergency exit | Always Market | Never toggled — speed is the priority |

`TP_ORDER_TYPE` in `config.py` controls all TP order types simultaneously:
- `"Limit"` — passive fill at target price, avoids slippage (default)
- `"Market"` — immediate fill when triggered, guarantees exit

---

## Logs and Artifacts

All files are in the `logs/` folder. Never edit manually.

| File | Contents |
|---|---|
| `screener_output.json` | Top 5 candidates from the latest screener run with full indicator data |
| `gemini_decision.json` | AI trade thesis, confidence score, entry, TP, resolved leverage/margin, and realized RoM |
| `last_order.json` | Receipt of the most recent entry order including order ID and quantity |
| `gate_skip_log.csv` | Every coin that failed a screener gate with the reason |
| `pm_history.csv` | Audit trail of all PM actions: DCA deployments, TP placements, emergency exits |
| `pm_state.json` | Persisted PM state — stores `last_tp_run` timestamp for hourly TP cadence |
| `pnl_history.json` | Last 50 closed trades with timestamps, entry prices, and realized PnL |

---

## Dashboard

A Flask-based performance dashboard is included in `dash/`. It reads closed-trade history from a local SQLite database (`logs/pnl.db`), fetches your live wallet balance from Bybit, and renders an interactive UI with an equity curve, compounding projection, trade stats, and Long/Short breakdown.

### Install dashboard dependency

```bash
pip install flask
```

### Run

Always launch from the **project root**:

```bash
python3 dash/app.py
```

Open `http://localhost:5000` in your browser.

The dashboard is **read-only** — it never touches bot state, orders, or positions. Use the **↻** button in the header to pull new trades from Bybit and refresh stats in one click. A date picker on the PnL hero narrows all stats to a chosen window without losing the full equity curve.

> On a remote VPS, use SSH port-forwarding (`ssh -L 5000:localhost:5000 user@host`) rather than exposing the port publicly — there is no authentication layer.

See [`dash/README.md`](dash/README.md) for architecture details, the database schema, and seeding instructions.

---

## Disclaimer

- **No Stop-Loss** — This strategy relies on AI-managed DCA to exit drawdowns. A sudden, sustained adverse move can result in liquidation.
- **High Leverage** — Up to 100x. Always keep `ORDER_SIZE_PCT` at 0.25 or below.
- **AI Dependency** — Gemini rate limits or outages will stall decisions. Exponential backoff is implemented but prolonged outages pause the loop.
- **Test First** — Always run on Bybit Testnet (`TESTNET = True`) before going live.

**Trade at your own risk. Never deploy funds you cannot afford to lose.**
