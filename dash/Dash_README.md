# BTB-G · Dashboard

A lightweight Flask performance dashboard for the BTB-G trading bot. It reads closed-trade history from a local SQLite database, fetches your live wallet balance from Bybit, and renders a single-page UI with equity charts, trade stats, and a compounding projection. Both pages are **unscrollable** — the viewport is locked at 100dvh and content is distributed via flexbox so everything fits on one screen without page scrolling. The live page uses internal scrolling for its activity feed.

---

## Files

```
dash/
├── app.py          ← Flask server: API routes + stats computation + looper controller
├── db.py           ← SQLite helpers: schema, insert, fetch, summary
├── pnl.py          ← CLI: manual incremental PnL update
├── static/
│   ├── index.html  ← Single-page dashboard UI
│   ├── live.html   ← Dedicated live monitoring page (bot status, position, ticks)
│   ├── main.js     ← Chart rendering, data binding, UI interactions, control strip
│   └── style.css   ← Styles (Inter + JetBrains Mono)
└── Dash_README.md  ← This file
```

---

## How it works

### Data layer (`db.py`)

All trade data lives in `logs/pnl.db` (path resolved via `paths.PNL_DB`). The schema has a single `trades` table:

| Column | Type | Notes |
|---|---|---|
| `order_id` | TEXT PK | Bybit order ID — dedup key |
| `symbol` | TEXT | e.g. `BTCUSDT` |
| `side` | TEXT | `Buy` (Long) or `Sell` (Short) |
| `qty` | REAL | |
| `avg_entry` | REAL | Average entry price |
| `avg_exit` | REAL | Average exit price |
| `closed_pnl` | REAL | Realised PnL in USDT |
| `closed_size` | REAL | |
| `leverage` | REAL | |
| `created_ms` | INTEGER | Unix milliseconds |
| `updated_ms` | INTEGER | Unix milliseconds — indexed for range queries |
| `timestamp_utc` | TEXT | ISO 8601 string |

`insert_records` uses `INSERT OR IGNORE` on `order_id`, so duplicate fetches are safe and idempotent.

`fetch_range` pages through Bybit's `get_closed_pnl` API between two unix-ms timestamps, following `nextPageCursor` until exhausted.

### Server (`app.py`)

Runs Flask on `0.0.0.0:5000`. API endpoints:

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Serves `static/index.html` |
| `/live` | GET | Serves `static/live.html` (monitoring page) |
| `/api/stats` | GET | Returns computed stats JSON (optional `?from_ms=<unix_ms>`) |
| `/api/refresh` | POST | Fetches new trades from Bybit, then returns updated stats |
| `/api/bot/status` | GET | Returns looper state, wallet balance, live position (unrealised PnL, liq price, mark price), PM grid state, tick rate, today stats, activity log |
| `/api/looper/start` | POST | Starts the looper in a background daemon thread |
| `/api/looper/stop` | POST | Signals the looper to stop gracefully |
| `/api/pipeline/once` | POST | Runs one pipeline tick inline (entry → order) |

`compute_stats` always loads the full trade history for the equity curve, but applies the `from_ms` filter to all headline stats (total PnL, win rate, streaks, etc.) so the date picker narrows the stat window without losing curve context. When the filter excludes all trades, it returns a full data structure with zeros and `empty_range: true` instead of an error — the page stays interactive with a reset-date banner.

**Stats returned:**

- `total_trades`, `total_pnl`, `wallet_balance`
- `win_rate`, `avg_win`, `avg_loss`, `profit_factor`
- `streak`, `streak_type` (`win` / `loss`)
- `long_trades`, `short_trades`, `long_pnl`, `short_pnl`
- `growth_24h`, `growth_start` (percent, requires live balance)
- `avg_daily_gain` (percent, annualised from filter window)
- `equity_curve` — `[{ts, pnl}]` array for the chart
- `projection` — `[{ts, balance}]` compounding curve to target
- `days_to_10x`, `target_date` — default 10× projection
- `empty_range` — `true` when the date filter excludes all trades

### Looper controller

Both pages can control the bot's looper directly from the browser:

- **LooperController** (`dash/app.py`) — a background daemon thread that runs `looper.run()`
- **Start / Stop** — `index.html` has a control strip at the top; `live.html` has a dedicated control bar with Start/Stop toggle and Run Once (↻) button
- **Status polling** — `/api/bot/status` is polled every 10 seconds by both pages; the live endpoint now returns wallet balance, live Bybit position data (unrealised PnL, liquidation price, mark price), PM grid state, and tick rate
- **Safe shutdown** — the looper checks a `stop_event` flag every tick; sleep is interruptible
- **Pipeline once** — runs the full entry pipeline (screener → selector → order) without starting the looper; available from both pages

### Frontend (`static/`)

Single-page app — no build step, no framework. Loaded scripts:

- **Chart.js 4.4.1** — equity and projection charts
- **chartjs-adapter-date-fns 3** — time-axis formatting
- **Hammer.js 2.0.8** — touch gesture support
- **chartjs-plugin-zoom 2.0.1** — pinch/scroll/drag zoom

**UI sections (index.html):**

1. **Control strip** — top bar with status dot (green/grey), looper status text, and Start/Stop button. Click the strip to open `/live`.
2. **Hero** — live wallet balance (with 24h % growth) and total PnL (with % growth since start). Includes an inline date picker (✎) to shift the history start date.
3. **Chart** — toggles between **History** (equity curve) and **Projection** (compounding forecast). Projection mode shows a customisable target balance (default 10×) with days and estimated date. The chart supports pinch, scroll, and drag.
4. **Trade Stats** — win rate, profit factor, current streak, trade count.
5. **Avg Trade** — average win vs average loss in USDT with a visual ratio bar.
6. **Direction** — Long vs Short PnL bars with trade counts.

**Live page (`live.html`):**

A dedicated monitoring page at `/live` with a full set of live controls and metrics:

- **Control bar** — Start/Stop toggle and Run Once (↻) button; pulsing green dot when running, BTC regime and active position inline
- **Status bar** — heartbeat age, total tick count, tick rate (ticks/hour), uptime estimate
- **Account overview** — 3-column cards for live wallet balance, today's PnL (color-coded), and trade count / TP hits
- **Market context** — color-coded badges for BTC regime (TREND/green, RANGING/amber), active cooldown, stale heartbeat alerts
- **Position card** — 6-stat grid when a position is open: entry price, mark price, unrealised PnL, size, leverage, liquidation price. Also shows grid tier level from PM state (last grid price + placement time)
- **Today stats** — 6-block grid: ticks, trades, TP hits, cycle stops, PnL, TP rate
- **Activity feed** — scrollable, color-coded recent tick log (last 20 actions). Trade entries show parsed metrics (symbol, direction, entry price, TP, leverage). Skips show the cause (cooldown reason, screener/selector error). Errors include the exception message.
- Auto-refresh and control-status fetch every 10 seconds; poll endpoint includes live exchange data (wallet balance, Bybit position details)

### Manual updater (`pnl.py`)

`pnl.py` is a standalone CLI script that performs an incremental fetch outside the web server. It detects the most recent `updated_ms` already in the DB and fetches everything from that point to now.

```bash
python3 dash/pnl.py
```

> **Note:** The DB must be seeded before `pnl.py` can run. If the DB is empty it will print a warning — use a dedicated history seeder to backfill from your chosen start date first.

---

## Setup

### Dependencies

```bash
pip install flask requests pybit
```

The dashboard shares `config.py` with the rest of the bot. No additional config is needed.

### Seeding the database

The dashboard reads from `logs/pnl.db`. Before first launch, the DB must be seeded with your historical closed-PnL data. Use a one-off fetch script targeting your desired start date, or adapt `db.fetch_range` directly.

Once seeded, `app.py`'s `/api/refresh` endpoint and `pnl.py` handle all incremental updates automatically.

### Running

Always launch from the **project root** so imports resolve correctly:

```bash
python3 dash/app.py
```

Open `http://localhost:5000` in your browser. The bot control strip is visible at the top of the dashboard — use it to start/stop the looper or run a single pipeline tick.

> The server binds to `0.0.0.0:5000`. On a remote VPS, use SSH port-forwarding (`ssh -L 5000:localhost:5000 user@host`) rather than exposing the port publicly — the dashboard has no authentication.

---

## Refresh behaviour

- **Auto-load** — on page load the UI calls `/api/stats` (read-only, no exchange call).
- **Manual refresh (↻)** — calls `/api/refresh` (POST), which pages through Bybit for new trades, updates the DB, and returns fresh stats in one round-trip.
- The `last_updated` timestamp in the header shows when stats were last computed.

---

## Date filter

The PnL hero block has an inline ✎ button that opens a date picker. Selecting a date sets `from_ms` for all subsequent `/api/stats` and `/api/refresh` calls, narrowing all stats to that window. The equity curve always starts from the chosen date.

If the date filter excludes all trades, a banner appears between the hero and chart sections: *"No trades in this date range — Reset date filter"*. The page stays fully interactive — the date editor and all sections remain visible, showing zeros. Click the link to clear the filter.

Clearing the date (or picking a date before the oldest trade) resets to full history.

---

## Notes

- The dashboard is **read-only** with respect to the bot — it never touches orders, positions, or bot state files except through the explicit start/stop/once control routes.
- `closed_pnl` reflects Bybit's realised PnL, which includes fees. What you see is net.
- Growth percentages (`growth_24h`, `growth_start`) require a live wallet balance from Bybit. If the balance fetch fails they are omitted.
- The projection assumes the current `avg_daily_gain` compounds indefinitely — treat it as illustrative, not a forecast.
