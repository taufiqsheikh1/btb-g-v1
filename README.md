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
The bot operates on a **15-minute autonomous loop** (looper.py), alternating between two core states based on your Bybit account status:
 1. **The SGSO Flow (No Active Positions):**
   * **Screener:** Scans the market using multi-gate filters (Liquidity, Volatility, Trend).
   * **Gemini Screen:** Feeds the top candidates and market data (RSI, ATR, VWAP, Bollinger Bands) to the Gemini AI to select the absolute best candidate, direction, entry, take-profit (TP), and dynamic leverage.
   * **Order:** Automatically places the calculated limit orders on Bybit.
 2. **The Position Manager (Active Position Exists):**
   * **Audit:** Monitors open leveraged positions.
   * **Gemini Risk Engine:** Consults the AI to evaluate the current market structure against the open position.
   * **Action:** Dynamically places or adjusts a safety DCA ladder (up to 3 tiers) and standalone reduce-only TP orders. It can also trigger a CRITICAL_EXIT market close if the AI deems the market structure irreversibly broken.
## ✨ Key Features
 * **AI-Driven Decisions:** Uses gemini-3.1-flash-lite to interpret complex technical indicators (ADX, ATR, RSI, VWAP) and generate human-like trading theses.
 * **Smart Position Management (PM):** Never leaves a trade naked. Automatically constructs structured DCA safety grids and partial staggered take-profits.
 * **Multi-Gate Screener:** Filters out choppy or illiquid markets based on real-time BTC regime checks, orderbook depth, and volume spikes.
 * **Micro-Scalping Math:** Calculates exact leverage required to achieve 30%-40% Returns on Margin (RoM) based on minute price movements.
 * **Unified Dashboard:** An interactive CLI (main.py) to run partial workflows, manual confirmations, or full autonomous loops.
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
 2. Open config.py and add your keys:
   ```python
   # Bybit API Keys (Ensure you have Unified Trading Account enabled)
   BYBIT_API_KEY    = "your_bybit_api_key"
   BYBIT_API_SECRET = "your_bybit_api_secret"
   
   # Google Gemini API Key
   GEMINI_API_KEY = "your_gemini_api_key"
   
   # Trading settings
   LEVERAGE       = 25     # Fallback leverage
   ORDER_SIZE_USD = 1.0    # Margin allocated per trade/tier in USD
   ACCOUNT_SIZE   = 100    # Total account size in USD
   
   ```
*Note: The bot uses Bybit's HTTP(testnet=False) by default. To test without real funds, change this flag to True in looper.py, order.py, pm.py, and main.py, and provide Bybit Testnet keys.*
## 🚀 How to Run
### 1. Interactive Dashboard (Recommended)
The easiest way to interact with the bot is through the central dashboard.
```bash
python3 main.py

```
From here, you can trigger individual modules (Screener, Gemini, Orders) or start automated workflows with or without manual confirmation prompts.
### 2. Fully Autonomous Looper
To run the bot in the background continuously (checks every 15 minutes):
```bash
python3 looper.py

```
### 3. Standalone Modules
You can run any part of the pipeline independently for testing:
```bash
python3 screener.py        # Generates top coin candidates
python3 gemini_screen.py   # AI selection (requires screener output)
python3 order.py           # Places the order
python3 pm.py              # Manages open trades (Risk Engine)

```
## 📂 Project Structure & Modules
 * **main.py**: Interactive CLI dashboard.
 * **looper.py**: The 15-minute cron-style loop orchestrating SGSO and PM modes.
 * **screener.py**: Filters Bybit linear markets via 3 gates (Liquidity, Volatility, Trend).
 * **gemini_screen.py**: The AI "brain" that analyzes screener output and formulates the trade setup.
 * **order.py**: Execution engine. Calculates Bybit lot sizes, enforces minimum order values ($5 USDT), and manages exchange leverage syncing.
 * **pm.py**: Position Grid Manager. Handles DCA limit ladders, standalone TP placements, and emergency exits.
 * **indicators.py**: Shared TA logic (RSI, ATR, ADX, Bollinger Bands, VWAP).
 * **exchange.py**: Defensive Bybit API wrappers featuring exponential backoff and error handling.
 * **config.py**: Local configuration file containing sensitive API keys (Ignored in git).
## 📄 Generated Artifacts
During execution, the bot generates several JSON and CSV artifacts to track state and maintain logs:
 * screener_output.json: The latest candidates passing the screener gates.
 * gemini_decision.json: The active trade parameters proposed by the AI.
 * last_order.json: Receipt of the most recently placed order.
 * gate_skip_log.csv: Historical log of coins that failed screener conditions.
 * pm_history.csv: Audit trail of position management actions (DCA deployments, TP targets, emergency closes).
## 🛑 Disclaimer
**This software is for educational and research purposes only.**
It executes highly leveraged trades on real financial markets and relies heavily on experimental Large Language Models (LLMs) to make financial decisions. The strategy intentionally **omits traditional stop-loss orders**, risking total account liquidation if the Position Manager fails or API connectivity drops.
 * **Never run this bot with funds you cannot afford to lose.**
 * **Always test on the Bybit Testnet first.**
 * The authors and contributors assume no liability for financial losses incurred by using this software.
