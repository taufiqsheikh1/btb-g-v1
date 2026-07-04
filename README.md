# BTB-G

Autonomous multi-mode algo scalping bot for Bybit Linear Perpetual markets. Deterministic Python — zero AI calls during trading.

- [Full strategy documentation →](docs/strategy.md)
- [Dashboard guide →](dash/Dash_README.md)

---

## Quick start

```bash
pip install requests pybit flask
cp config.py.example config.py
# Edit config.py with your Bybit API credentials

python3 looper.py          # Autonomous mode
python3 looper.py --now    # Run first tick immediately (dev)
python3 main.py            # Interactive CLI
```

---

## Project structure

```
btb-g-v1/
├── core/
│   ├── exchange.py       # All Bybit API interaction
│   ├── indicators.py     # Pure TA math (ATR, RSI, ADX, EMA, BB, VWAP)
│   ├── screener.py       # 4-stage coin scoring pipeline
│   ├── risk_score.py     # Reversal risk (0–1) for open positions
│   ├── analysis.py       # Multi-timeframe indicator snapshots
│   ├── throttle.py       # Token-bucket rate limiter (8 req/s)
│   └── gemini.py         # Gemini API client (reserved, unused)
│
├── flow/
│   ├── selector.py       # Coin → direction → entry → TP → decision
│   ├── order.py          # Entry order placement
│   ├── pm.py             # Position manager: Gridient DCA + cycle stop
│   └── pnl.py            # Closed trade history
│
├── dash/                 # Web dashboard (Flask + Chart.js)
│   ├── app.py            # Server: stats, bot control API
│   ├── ws_client.py      # WebSocket listener (real-time wallet)
│   ├── db.py             # SQLite helpers + wallet snapshots
│   ├── pnl.py            # CLI incremental PnL fetcher
│   └── static/
│       ├── index.html    # Single-page dashboard
│       ├── main.js       # Chart rendering, controls
│       └── style.css     # Styles
│
├── docs/
│   └── strategy.md       # Full trading strategy documentation
│
├── logs/                 # Runtime artifacts (see strategy.md)
├── scripts/summary.py    # CLI monitoring report
├── paths.py              # File path constants
├── config.py             # Credentials (never commit)
├── config.py.example     # Template
├── looper.py             # Autonomous loop entry
└── main.py               # Interactive CLI
```

---

## Running

### Dashboard

```bash
python3 dash/app.py       # → http://localhost:5000
```

Single-page UI showing wallet equity, cycle yield, Gridient efficiency, cycle stop incidents, and a compounding projection chart. Controls for Start / Stop / Run Once. Activity feed with color-coded tick log. Real-time wallet balance via WebSocket with REST fallback.

### Individual stages

```bash
python3 -m core.screener       # → logs/screener_output.json
python3 -m flow.selector       # → logs/decision.json
python3 -m flow.order          # → logs/last_order.json
python3 -m flow.pm             # Run PM once
python3 -m core.risk_score     # Compute reversal risk
python3 scripts/summary.py     # Monitoring report
```

### Monitoring

```bash
python3 scripts/summary.py          # All-time stats
python3 scripts/summary.py --today  # Today only

cat logs/heartbeat                  # Last tick timestamp
# Bot dead if heartbeat > 7 min old → restart with python3 looper.py
```

---

## Rate limiting

Bybit limits: 10 req/s UID, 600 per 5s per IP. The bot's token-bucket throttle caps at 8 req/s. Rate-limit errors handled with exponential backoff + jitter (up to 5 retries). BTC klines cached for 5 minutes. Screener paces coin iterations with 0.4s gaps.

---

## Configuration

See `config.py.example` for all settings. Key parameters:

| Parameter | Default | Purpose |
|---|---|---|
| `ORDER_SIZE_PCT` | 0.25 | Margin % per trade |
| `CYCLE_STOP_PCT` | 5.0 | Equity drop % to emergency exit |
| `MAX_DCA_TIERS` | 3 | DCA rescue tiers |
| `GEO_RATIO` | 1.5 | Geometric tier spacing |
| `TESTNET` | True | Paper trading toggle |
