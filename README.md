# 🚀 BTB-G v1 — AI-Powered High-Frequency Scalper (Bybit + Gemini)

BTB-G v1 is a modular, autonomous micro-scalping trading bot designed for Bybit. It integrates technical analysis with **Google's Gemini AI** to scout micro-scalping opportunities, dynamically calculate execution parameters, and autonomously manage active positions using dynamic DCA (Dollar Cost Averaging) safety grids.

⚠️ **WARNING:** This bot employs an aggressive **No-SL (Stop Loss)** entry strategy and uses high leverage. Risk management is handled entirely by the autonomous Position Manager (pm.py) via DCA tiers and partial Take Profits. **Use at your own risk.**

## 📖 Table of Contents
* Overview & Architecture
* Key Features
* Prerequisites & Installation
* Configuration
* How to Run
* Project Structure & Modules
* Generated Artifacts
* Disclaimer

## 🧠 Overview & Architecture

The bot runs on a **dual-cadence autonomous loop** (looper.py):

**Every 5 minutes:**
- Checks Bybit for any active position.
- **No position** → runs the full SGSO flow immediately (screener → Gemini → order).
- **Position exists** → holds and waits. PM only fires if 15 minutes have passed since its last run.

**Every 15 minutes (position exists only):**
- Runs the Position Manager to recalibrate the DCA safety grid and TP orders.

This means the bot is aggressive about finding new entries (trying every 5 minutes when flat) but measured about managing open positions (PM every 15 minutes to avoid over-trading).

### The Two Core States

1. **SGSO Flow (No Active Position):**
   * **Screener:** Scans all Bybit linear USDT markets through 3 gates — Liquidity (orderbook depth, spread), Volatility (ATR%), and Trend (ADX on 15m + 1h). BTC regime is checked and passed as context but does not block the scan — Gemini makes the final call on market conditions.
   * **Gemini Screen:** Top 5 candidates are enriched with live orderbook data, funding rates, recent trades, and 5m candles, then fed to Gemini AI to select the single best setup, direction, entry, TP, and dynamic leverage.
   * **Order:** Places the limit order on Bybit with the AI-calculated parameters.

2. **Position Manager (Active Position Exists):**
   * **Audit:** Monitors the open leveraged position and all associated orders.
   * **Gemini Risk Engine:** Evaluates current market structure against the position using live ATR, RSI, swing levels, and orderbook imbalance.
   * **Action:** Deploys or recalibrates a safety DCA ladder (up to 3 tiers) and standalone reduce-only TP orders. Can trigger a CRITICAL_EXIT market close if structure is irreversibly broken.

## ✨ Key Features

* **AI-Driven Decisions:** Uses Gemini AI to interpret complex technical indicators (ADX, ATR, RSI, VWAP, Bollinger Bands) and generate actionable trading theses with confidence scores.
* **Confidence Threshold:** Gemini rates each setup 0–100. Trades below 60/100 confidence are automatically skipped.
* **Smart Position Management (PM):** Never leaves a trade unprotected. Automatically constructs structured DCA safety grids and staggered partial take-profits.
* **Multi-Gate Screener:** 3-gate filter (Liquidity → Volatility → Trend) with early exit — coins failing gate 2 don't waste API calls on gate 3. Scores are fully normalized whether or not 5m data is available.
* **Micro-Scalping Math:** Calculates exact leverage required to achieve 30%–40% Returns on Margin (RoM) from small price movements.
* **Drift-Free Timing:** Loop ticks are wall-clock aligned — cycles land at exact :00/:05/:10 marks regardless of how long the previous cycle took.
* **Transparent Logging:** All API errors, gate failures, and unexpected exceptions are printed to the terminal in real time.

## 🛠 Prerequisites & Installation

1. **Python:** Requires Python 3.8 or higher.
2. **Install Dependencies:**
   ```bash
   pip install requests pybit
   ```

## ⚙️ Configuration

You must set up your API credentials before running the bot.

1. Copy the example configuration file:
   ```bash
   cp config.py.example config.py
   ```

2. Open `config.py` and fill in your keys:
   ```python
   # Bybit API Keys (Unified Trading Account required)
   BYBIT_API_KEY    = "your_bybit_api_key"
   BYBIT_API_SECRET = "your_bybit_api_secret"

   # Google Gemini API Key
   GEMINI_API_KEY = "your_gemini_api_key"

   # Trading settings
   LEVERAGE       = 25     # Fallback leverage (Gemini sets this dynamically)
   ORDER_SIZE_USD = 1.0    # Margin allocated per trade/DCA tier in USD
   ACCOUNT_SIZE   = 100    # Total account size in USD
   ```

> **Testnet:** To run without real funds, set `testnet=True` in `looper.py`, `order.py`, and `pm.py`, and provide Bybit Testnet keys.

## 🚀 How to Run

### 1. Interactive Dashboard (Recommended)

```bash
python3 main.py
```

Presents a simple 3-option menu:

| Option | Action |
|--------|--------|
| `1` | Run SGSO workflow once (auto, no prompts) |
| `2` | Start the looper — runs continuously until Ctrl+C |
| `3` | Exit |

### 2. Directly Run the Looper

```bash
python3 looper.py
```

### 3. Standalone Modules (for testing)

```bash
python3 screener.py        # Run screener, outputs screener_output.json
python3 gemini_screen.py   # Run Gemini selection (requires screener_output.json)
python3 order.py           # Place order (requires gemini_decision.json)
python3 pm.py              # Run Position Manager once
```

## 📂 Project Structure & Modules

| File | Role |
|------|------|
| `main.py` | 3-option CLI dashboard |
| `looper.py` | Dual-cadence loop: SGSO every 5 min, PM every 15 min |
| `screener.py` | 3-gate market filter + composite scoring |
| `gemini_screen.py` | AI candidate selection and trade parameter generation |
| `order.py` | Order execution, lot sizing, leverage sync |
| `pm.py` | Position Grid Manager — DCA ladders, TP orders, emergency exit |
| `indicators.py` | Shared TA library (RSI, ATR, ADX, Bollinger Bands, VWAP) |
| `exchange.py` | Bybit API wrappers with exponential backoff and error handling |
| `config.py` | Local credentials and settings (not committed to git) |

## 📄 Generated Artifacts

| File | Contents |
|------|----------|
| `screener_output.json` | Top 5 candidates from the latest screener run |
| `gemini_decision.json` | Active trade parameters from the latest Gemini decision |
| `last_order.json` | Receipt of the most recently placed order |
| `gate_skip_log.csv` | Log of every coin that failed a screener gate and why |
| `pm_history.csv` | Audit trail of PM actions (DCA deployments, TP placements, emergency exits) |

## 🛑 Disclaimer

**This software is for educational and research purposes only.**
It executes highly leveraged trades on real financial markets and relies on experimental Large Language Models to make financial decisions. The strategy intentionally **omits traditional stop-loss orders**, risking total account liquidation if the Position Manager fails or API connectivity drops.

* **Never run this bot with funds you cannot afford to lose.**
* **Always test on the Bybit Testnet first.**
* The authors and contributors assume no liability for financial losses incurred by using this software.

