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
- **Testnet / Live toggle** — Single flag in `config.py` controls all exchange connections.
- **Modular Architecture** — Every stage can be run independently for testing.

---

## 🏗️ Architecture & Codebase

### Core Trading Flow

| File | Role |
|---|---|
| `main.py` | 3-option CLI dashboard — run once, start looper, or exit |
| `looper.py` | Dual-cadence heartbeat: SGSO every 5 min (no position) / PM every 15 min (position held) |
| `screener.py` | 3-gate market filter: Liquidity → Volatility/ATR → Trend/ADX. Outputs `screener_output.json` |
| `gemini_screen.py` | AI brain: enriches top 5 candidates with live orderbook + trade flow data, selects best coin/direction/parameters. Outputs `gemini_decision.json` |
| `order.py` | Execution engine: syncs leverage, sizes position, cancels stale orders on other coins, places limit order |

### Risk & Shared Utilities

| File | Role |
|---|---|
| `pm.py` | Position Manager: audits open trades, deploys up to 3 AI-calibrated DCA safety tiers with embedded partial TPs, triggers emergency exit if needed |
| `gemini.py` | Shared Gemini API client used by all modules. Single place to configure model, retries, and backoff |
| `analysis.py` | Shared indicator snapshot builder: fetches 15m/1h/5m candles and runs the full TA suite for any symbol |
| `indicators.py` | TA math library: EMA, ATR, RSI, ADX, Bollinger Bands, VWAP, Swing Highs/Lows, Volume Spike, BB Squeeze Intensity |
| `exchange.py` | Bybit V5 API wrapper with automatic retry, exponential backoff, and strict error handling |
| `config.py` | Credentials, model name, testnet toggle, and trading risk parameters |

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
mv config.py.example config.py
```

Open `config.py` and fill in your credentials and settings:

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

> **Switch to live:** change `TESTNET = False`. All exchange connections across `looper.py`, `order.py`, and `pm.py` update automatically.

---

## 🛡️ Position Sizing & Risk Management

This bot is designed to run with a **microscopic margin size**.

Set `ORDER_SIZE_USD` to **0.25% or less** of your `ACCOUNT_SIZE`.

**Why so small?**
The No-SL DCA strategy requires ample free margin to deploy safety rescue grids if a trade moves against you. An oversized initial entry leaves no room to average down, drastically increasing liquidation risk.

> *Example: on a $1,000 account, `ORDER_SIZE_USD` should be $2.50 or less.*

If the configured `ORDER_SIZE_USD × leverage` falls below Bybit's $5 USDT minimum, the bot automatically scales the quantity up to meet the exchange requirement.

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
| `3` | Exit |

### Direct Looper

```bash
python3 looper.py
```

### Standalone Modules (for testing)

```bash
python3 screener.py        # Scan market → screener_output.json
python3 gemini_screen.py   # AI selection → gemini_decision.json  (requires screener output)
python3 order.py           # Place order                           (requires gemini output)
python3 pm.py              # Run Position Manager once
```

---

## 📊 File Outputs & Logging

| File | Contents |
|---|---|
| `screener_output.json` | Top 5 candidates from the latest screener run |
| `gemini_decision.json` | Full AI thesis, confidence score, and execution parameters |
| `last_order.json` | Receipt of the most recently placed entry order |
| `gate_skip_log.csv` | Every coin that failed a screener gate and why |
| `pm_history.csv` | Audit trail of all PM actions (DCA deployments, TP placements, emergency exits) |

---

## ⚠️ Disclaimer & Risk Warning

- **No Stop-Loss Protocol** — This strategy depends on AI logic to trade out of drawdowns. Sudden, catastrophic trend moves can result in liquidation.
- **High Leverage** — The bot can use up to 100x leverage. Always follow the 0.25% margin sizing recommendation.
- **API Dependency** — Gemini rate limits will pause trade decisions. The bot includes exponential backoff but prolonged outages will stall the loop.
- **Test First** — Always validate on Bybit Testnet (`TESTNET = True`) before going live.

**Trade at your own risk. Never deploy funds you cannot afford to lose.**
