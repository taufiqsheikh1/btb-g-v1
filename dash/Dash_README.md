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
| `/api/pipeline/once` | POST | Runs one pipeline tick inline (backend only, no frontend button) |
| `/api/watch/ping` | POST | Frontend heartbeat — keeps WebSocket alive while tab is open |

**`compute_stats`** builds the wallet equity curve by reverse-calculating historic balances from the live wallet balance backwards through trade PnL history. Each curve point is an actual wallet balance: last point = live wallet (from WS stream), each earlier point = next balance minus that trade's PnL. The chart respects the date filter — only shows data from the selected start date. Wallet snapshots are taken every 30 minutes for growth-rate computation.

**Stats returned:**
- `wallet_balance`, `total_equity`, `perp_upl`, `cum_realised_pnl` — live wallet
- `hero_pnl` — PnL within the filtered date range (respects date filter)
- `wallet_curve` — `[{ts, balance}]` chart array (wallet-anchored, reverse-calculated)
- `trades_total`, `trades_pnl`, `trades_fees` — trade-level reference
- `cycle_stats` — from `cycle_log.csv`: total_cycles, today_cycles, total_yield, avg_yield_per_cycle, gridient_cycles, gridient_pct, cycle_stops, last_stop_date, tp_hit, avg_reversal_risk
- `starting_balance`, `growth_24h`, `growth_start`, `avg_daily_gain` — growth (linear formula, works for negative growth)
- `projection`, `days_to_10x`, `target_date`, `target_balance` — projection

### Frontend (`static/`)

Single-page app — no build step, no framework.

**Scripts:** Chart.js 4.4.1, chartjs-adapter-date-fns 3, Hammer.js 2.0.8, chartjs-plugin-zoom 2.0.1.

**Layout (100dvh, no page scroll, responsive flex)**

1. **Header bar** — BTB-G wordmark + status dot + BTC regime + tick count + Start/Stop + Refresh (↑)
2. **Hero strip** — 3-column: Wallet Balance, Real PnL (with ✎ date filter + reset), Avg/Day (% daily growth)
3. **Position banner** — conditional, shows when a position is open
4. **Chart** — History/Projection toggle with editable target. Chart respects date filter — only shows data from the selected start date. Responsive height with zoom/pan/crosshair
5. **Yield bar** — 3-column: Gridient (% cycles using DCA), Stops (green ✓ if 0, red count + last date if >0), Cycles (total + TP hits)
6. **Activity feed** — scrollable, color-coded tick log; absorbs remaining viewport space

Auto-refresh: trades + stats every 30s, bot status + position every 10s.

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

Open `http://localhost:5000`. The header has Start/Stop and Refresh (↑) buttons.

> The server binds to `0.0.0.0:5000`. On a remote server, use SSH port-forwarding — the dashboard has no authentication.

---

## Refresh behaviour

- **Page load** — calls `/api/refresh?force=1` (POST), fetches new trades from Bybit (capped to ≤7 days), snapshots wallet balance
- **Auto-poll** — every 30s the page calls `/api/refresh` (POST). Chart updates with live wallet data from WebSocket. Trade fetch is on a 1-hour cooldown — Bybit closed-PnL API is only called once per hour (not every 30s), and not at all when dashboard is inactive
- **Watch ping** — frontend pings `/api/watch/ping` every 30s. If no ping for 120s (tab closed), the backend watchdog stops the WebSocket connection to save bandwidth. Reopens on next ping
- **Bot status** — position data + activity feed polled every 10s via `/api/bot/status`

## Notes

- The dashboard is read-only with respect to the bot — it never touches orders or state files except through Start/Stop routes
- `wallet_curve` points are actual wallet balances, reverse-calculated from the live WebSocket stream through trade PnL history
- `hero_pnl` shows PnL within the filtered date range; `cum_realised_pnl` is Bybit's lifetime account PnL
- Growth percentages and projection require a live wallet balance. If the balance fetch fails they are omitted
- The projection assumes current `avg_daily_gain` compounds indefinitely — illustrative, not a forecast
