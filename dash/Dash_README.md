# BTB-G · Dashboard

Lightweight Flask performance dashboard for the BTB-G trading bot. Single-page, un-scrollable UI at 100dvh — lock-screen style layout distributed via flexbox. Uses Chart.js 4.4.1 with zoom/pan/crosshair.

The dashboard reads closed-trade history from a local SQLite database and receives **real-time wallet balance and position data via Bybit WebSocket private streams** with REST fallback. The equity curve is built from trade PnL, back-calculated from the live wallet balance so every value reflects real account numbers.

---

## Files

```
dash/
├── app.py          # Flask server: API routes + stats + looper controller
├── ws_client.py    # WebSocket listener for wallet + position streams
├── db.py           # SQLite helpers: schema, insert, snapshots
├── pnl.py          # CLI: manual incremental PnL update
├── static/
│   ├── index.html  # Single-page dashboard UI
│   ├── main.js     # Chart rendering, data binding, looper controls
│   └── style.css   # Styles (Inter + JetBrains Mono)
└── Dash_README.md  # This file
```

---

## How it works

### Data layer (`db.py`)

Two tables in `logs/pnl.db`:

**`trades`** — closed PnL from Bybit:

| Column | Type | Notes |
|---|---|---|
| `order_id` | TEXT PK | Bybit order ID — dedup key |
| `symbol` | TEXT | |
| `side` | TEXT | Buy / Sell |
| `qty` | REAL | |
| `avg_entry` | REAL | |
| `avg_exit` | REAL | |
| `closed_pnl` | REAL | Realised PnL in USDT |
| `closed_size` | REAL | |
| `leverage` | REAL | |
| `open_fee` | REAL | Trade entry fee |
| `close_fee` | REAL | Trade exit fee |
| `exec_type` | TEXT | Trade, Funding, Settle, etc. |
| `created_ms` | INTEGER | |
| `updated_ms` | INTEGER | Indexed for range queries |

**`wallet_snapshots`** — periodic wallet balance anchors:

| Column | Type | Notes |
|---|---|---|
| `timestamp_ms` | INTEGER PK | |
| `wallet_balance` | REAL | `totalWalletBalance` from Bybit |
| `total_equity` | REAL | `totalEquity` from Bybit |
| `unrealised_pnl` | REAL | `totalPerpUPL` from Bybit |
| `cum_realised_pnl` | REAL | Per-coin `cumRealisedPnl` from Bybit |

### Real-time wallet (`ws_client.py`)

On startup, `ws_client.py` connects to Bybit's WebSocket private stream and subscribes to:

- **`wallet`** topic — pushes `totalWalletBalance`, `totalEquity`, `totalPerpUPL`, `cumRealisedPnl` on realized balance changes
- **`position`** topic — pushes `markPrice`, `unrealisedPnl`, `size`, `leverage`, `liqPrice` continuously

A shared thread-safe state dict is maintained. Auto-reconnects on disconnect. The dashboard reads this state directly — no REST API calls needed for balance or position when WebSocket is connected.

### Server (`app.py`)

Runs Flask on `0.0.0.0:5000`. API endpoints:

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Serves `static/index.html` |
| `/api/stats` | GET | Returns computed stats JSON (optional `?from_ms=<unix_ms>`) |
| `/api/refresh` | POST | Fetches new trades from Bybit, snapshots wallet, returns updated stats |
| `/api/bot/status` | GET | Looper state, wallet balance, live position, tick rate, activity log |
| `/api/looper/start` | POST | Starts looper in background thread |
| `/api/looper/stop` | POST | Stops looper gracefully |
| `/api/pipeline/once` | POST | Runs one pipeline tick inline |

**`compute_stats`** builds the equity curve by back-calculating historic balances from the live wallet balance minus cumulative trade PnL. Wallet snapshots are taken every 30 minutes for growth-rate computation. The `drift` field surfaces the gap between trade-only PnL and Bybit's canonical `cumRealisedPnl` (funding fees, adjustments).

**Stats returned:**
- `wallet_balance`, `total_equity`, `perp_upl`, `cum_realised_pnl` — live wallet
- `wallet_curve` — `[{ts, balance}]` for the chart (wallet-anchored)
- `trades_total`, `trades_pnl`, `trades_fees`, `drift` — trade-level reference
- `cycle_stats` — from `cycle_log.csv`: total_cycles, today_cycles, total_yield, avg_yield_per_cycle, gridient_cycles, gridient_pct, cycle_stops, last_stop_date, tp_hit, avg_reversal_risk
- `starting_balance`, `growth_24h`, `growth_start`, `avg_daily_gain` — growth
- `projection`, `days_to_10x`, `target_date`, `target_balance` — projection
- `wallet_curve` — `[{ts, balance}]` chart array

### Frontend (`static/`)

Single-page app — no build step, no framework.

**Scripts:** Chart.js 4.4.1, chartjs-adapter-date-fns 3, Hammer.js 2.0.8, chartjs-plugin-zoom 2.0.1.

**Layout (100dvh, no page scroll):**

1. **Header bar** — BTB-G wordmark + status dot (green=running, grey=stopped, amber=cooldown) + BTC regime + tick count + Start/Stop button + Run Once button + Manual refresh
2. **Hero strip** — 4-column block grid:
   - Wallet Balance (with 24h % change)
   - Real PnL (Bybit's `cumRealisedPnl`, canonical with funding fees included; drift indicator)
   - Cycles today / all-time
   - Avg Yield / Cycle (with Gridient involvement %)
3. **Position banner** — conditional, shown when a position is open. Shows side badge (LONG/SHORT), entry price, mark price, unrealized PnL, leverage, liquidation price
4. **Chart** — History / Projection toggle with editable target balance. History shows wallet-equity curve (back-calculated from live wallet). Projection compounds current balance forward at avg daily growth rate. Supports pinch, scroll, and drag zoom with crosshair.
5. **Yield bar** — 5-block production grid:
   - Cycles completed (with TP hit count)
   - Total Yield (cumulative cycle PnL)
   - Gridient (count + % of cycles aided)
   - Stops (red if >0, green ✓ none if 0, with last-stop date)
   - Drift (gap between cumulative PnL from trades and Bybit's canonical PnL — shows funding fee impact)
6. **Activity feed** — scrollable, color-coded tick log (last 20 actions). Green for TRADE/TP, red for ERROR/STOP, amber for COOLDOWN, grey for SKIP. Trade entries show symbol, direction, entry, TP, leverage.

Auto-refresh: stats every 60s, bot status + position every 10s.

### Manual updater (`pnl.py`)

Standalone CLI script for incremental PnL fetch outside the web server:

```bash
python3 dash/pnl.py
```

---

## Setup

```bash
pip install flask requests pybit
```

The dashboard shares `config.py` with the bot. No additional config needed.

### Seeding the database

The dashboard reads from `logs/pnl.db`. Before first launch, seed with historical PnL data. Once seeded, `/api/refresh` and `pnl.py` handle incremental updates.

### Running

Always launch from the project root:

```bash
python3 dash/app.py
```

Open `http://localhost:5000`. The header has Start/Stop and Run Once buttons.

> The server binds to `0.0.0.0:5000`. On a remote server, use SSH port-forwarding — the dashboard has no authentication.

---

## Refresh behaviour

- **Page load** — calls `/api/refresh?force=1` (POST), fetches new trades from Bybit (capped to ≤7 days), snapshots wallet balance
- **Auto-poll** — every 30s the page calls `/api/refresh` (POST). Chart updates with live wallet data from WebSocket. Trade fetch is on a 1-hour cooldown — Bybit closed-PnL API is only called once per hour (not every 30s), and not at all when dashboard is inactive
- **Watch ping** — frontend pings `/api/watch/ping` every 30s. If no ping for 120s (tab closed), the backend watchdog stops the WebSocket connection to save bandwidth. Reopens on next ping
- **Bot status** — position data + activity feed polled every 10s via `/api/bot/status`

## Notes

- The dashboard is read-only with respect to the bot — it never touches orders or state files except through Start/Stop/Once routes
- `cum_realised_pnl` reflects Bybit's canonical realized PnL including funding fees — this is the source of truth for real PnL
- Growth percentages and projection require a live wallet balance. If the balance fetch fails they are omitted
- The projection assumes current `avg_daily_gain` compounds indefinitely — illustrative, not a forecast
