# 🤖 BTB-G v1: Autonomous AI-Driven Micro-Scalping Bot

BTB-G v1 is a high-frequency, autonomous cryptocurrency scalping bot that trades on Bybit's Linear Perpetual markets. It combines quantitative indicators (ATR, ADX, RSI, VWAP, Bollinger Bands) with **Google's Gemini AI** to make intelligent, real-time trading and risk-management decisions.

This bot uses a **No-SL (No Stop-Loss) DCA Strategy**: it captures small, high-probability price expansions using dynamic leverage. If a trade moves against the entry, an AI-driven Position Manager deploys a calculated DCA safety grid to rescue the position.

---

## 🌟 Key Features

- **Intelligent SGSO Pipeline** — Screener → Gemini → Order. Fully autonomous pipeline that filters all Bybit USDT pairs down to the single best opportunity every 5 minutes.
- **AI-Powered Trade Logic** — Gemini AI analyses micro-market structure (15m/1h/5m timeframes) and calculates precise Entry, Take Profit, and Leverage targeting 30–40% Return on Margin.
- **Autonomous Position Manager** — Self-correcting grid engine that evaluates unrealized PnL, orderbook imbalance, and swing levels every 15 minutes to deploy DCA rescue layers or trigger an emergency market exit.
- **Dynamic Leverage** — Automatically calculated (10x–100x) based on structural TP distance, enforcing capital efficiency while respecting Bybit's $5 USDT minimum order value.
- **Drift-Free Timing** — Loop ticks are wall-clock aligned (:00, :05, :10 …) so cycles never drift even if work takes variable time.
- **Testnet / Live toggle** — Single flag in `config.py` controls all exchange connections, including PnL history fetching.
- **PnL History** — Fetch, display, and save closed trade history to `logs/pnl_history.json` from the dashboard or standalone.
- **Clean modular structure** — Logic split into `core/` and `flow/` packages. All generated files go to `logs/`. Easy to navigate and extend.

---

## 🏗️ Project Structure

```
btb-g-v1/
│
├── core/                    ← shared building blocks
│   ├── exchange.py          ← Bybit V5 API wrappers with retry/backoff
│   ├── indicators.py        ← TA math: EMA, ATR, RSI, ADX, BB, VWAP, etc.
│   ├── gemini.py            ← shared Gemini AI client (one place for model/retries)
│   ├── analysis.py          ← builds a full indicator snapshot for any symbol
│   └── screener.py          ← 3-gate market filter, outputs top candidates
│
├── flow/                    ← the SGSO pipeline steps
│   ├── gemini_screen.py     ← AI coin selection and trade parameter generation
│   ├── order.py             ← order execution: leverage sync, sizing, placement
│   ├── pm.py                ← Position Manager: DCA grids, TP orders, emergency exit
│   └── pnl.py               ← fetch and display closed PnL history
│
├── logs/                    ← all generated artifacts (auto-created, never edit)
│   ├── screener_output.json
│   ├── gemini_decision.json
│   ├── last_order.json
│   ├── gate_skip_log.csv
│   ├── pm_history.csv
│   └── pnl_history.json
│
├── paths.py                 ← single source of truth for all file paths (set-and-forget)
├── config.py                ← your credentials and settings (never commit this)
├── config.py.example        ← template — copy to config.py and fill in
├── looper.py                ← autonomous loop entry point
├── main.py                  ← interactive 4-option CLI dashboard
└── README.md
```

---

## 🚀 Setup & Installation

### 1. Prerequisites

- Python 3.8+
- A Bybit Unified Trading Account (UTA) with API keys
- A Google Gemini API key

### 2. Install Dependencies

```bash
pip install requests pybit
```

### 3. Configuration

```bash
cp config.py.example config.py
```

Open `config.py` and fill in your credentials:

```python
# Bybit API
BYBIT_API_KEY    = "your_bybit_key_here"
BYBIT_API_SECRET = "your_bybit_secret_here"

# Google Gemini API
GEMINI_API_KEY = "your_gemini_key_here"
GEMINI_MODEL   = "gemini-2.0-flash-lite"  # change here to update all modules at once

# Testnet mode — True = paper trading, False = live
TESTNET = True

# Trading settings
LEVERAGE       = 25      # Fallback leverage (Gemini sets this dynamically)
ORDER_SIZE_USD = 0.25    # Base margin per trade in USD
ACCOUNT_SIZE   = 100     # Total account size in USD
```

> **Switch to live:** change `TESTNET = False`. All exchange connections update automatically, including PnL history.

---

## 🛡️ Position Sizing & Risk Management

Set `ORDER_SIZE_USD` to **0.25% or less** of your `ACCOUNT_SIZE`.

The No-SL DCA strategy requires ample free margin to deploy safety rescue grids. An oversized initial entry leaves no room to average down, drastically increasing liquidation risk.

> *Example: on a $100 account, `ORDER_SIZE_USD` should be $0.25 or less.*

If `ORDER_SIZE_USD × leverage` falls below Bybit's $5 USDT minimum, the bot automatically scales the quantity up to meet the exchange requirement.

---

## 🎮 Usage

### Interactive Dashboard (recommended)

```bash
python3 main.py
```

| Option | Action |
|---|---|
| `1` | Run SGSO workflow once (auto, no prompts) |
| `2` | Start looper — runs continuously until Ctrl+C |
| `3` | View PnL history — fetch, display, and save closed trades |
| `4` | Exit |

### Direct Looper

```bash
python3 looper.py
```

### Standalone Modules (for testing)

```bash
python3 -m core.screener          # Scan market → logs/screener_output.json
python3 -m flow.gemini_screen     # AI selection → logs/gemini_decision.json
python3 -m flow.order             # Place order   (requires gemini_decision.json)
python3 -m flow.pm                # Run Position Manager once
python3 -m flow.pnl               # Fetch PnL history → logs/pnl_history.json
```

> `flow/pnl.py` can also be run directly from inside the `flow/` directory:
> ```bash
> cd flow && python3 pnl.py
> ```

---

## 📊 Logs & Artifacts

All generated files live in the `logs/` folder. Never edit these manually — they are read and written by the bot automatically.

| File | Contents |
|---|---|
| `screener_output.json` | Top candidates from the latest screener run |
| `gemini_decision.json` | Full AI thesis, confidence score, and execution parameters |
| `last_order.json` | Receipt of the most recently placed entry order |
| `gate_skip_log.csv` | Every coin that failed a screener gate and why |
| `pm_history.csv` | Audit trail of all PM actions (DCA deployments, TP placements, emergency exits) |
| `pnl_history.json` | Last 50 closed trades with timestamps, entry prices, and realized PnL |

---

## 🔁 How the Loop Works

**Every 5 minutes:**
- Checks Bybit for any active position.
- **No position** → runs the full SGSO flow (Screener → Gemini → Order).
- **Position exists** → holds. PM only fires if 15 minutes have passed since its last run.

**Every 15 minutes (position held only):**
- Runs the Position Manager to recalibrate the DCA safety grid and TP orders.

BTC regime (BULLISH / BEARISH / CHOPPY) is checked and passed as context to Gemini but does not block the scan — Gemini makes the final call on whether conditions are suitable.

---

## ⚠️ Disclaimer & Risk Warning

- **No Stop-Loss Protocol** — This strategy depends on AI logic to trade out of drawdowns. Sudden, catastrophic trend moves can result in liquidation.
- **High Leverage** — The bot can use up to 100x leverage. Always follow the 0.25% margin sizing recommendation.
- **API Dependency** — Gemini rate limits will pause trade decisions. The bot includes exponential backoff but prolonged outages will stall the loop.
- **Test First** — Always validate on Bybit Testnet (`TESTNET = True`) before going live.

**Trade at your own risk. Never deploy funds you cannot afford to lose.**

