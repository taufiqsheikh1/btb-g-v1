# 🤖 BTB-G v1: Autonomous AI-Driven Micro-Scalping Bot
BTB-G v1 is a high-frequency, autonomous cryptocurrency scalping bot that trades on Bybit's Linear Perpetual markets. It leverages traditional quantitative indicators (ATR, ADX, RSI, VWAP) alongside **Google's Gemini 3.1 Flash-Lite AI** to make intelligent, real-time trading and risk-management decisions.
This bot uses a **No-SL (No Stop-Loss) DCA Strategy**: It attempts to capture small, highly probable price expansions using dynamic leverage. If a trade moves against the entry, an AI-driven Position Manager deploys a calculated DCA (Dollar Cost Averaging) safety grid to rescue the position.
## 🌟 Key Features
 * **Intelligent SGSO Pipeline**: (Screener ➔ Gemini ➔ Order) Fully autonomous pipeline that filters thousands of pairs down to the single best opportunity.
 * **AI-Powered Trade Logic**: Uses Gemini AI to analyze micro-market structure (15m/5m timeframe) and calculate precise Entry, Take Profit (TP), and Leverage parameters targeting a 30%–40% Return on Margin (RoM).
 * **Autonomous Risk Manager (PM)**: The self-correcting grid engine monitors active trades. It asks Gemini to evaluate unrealized PnL, orderbook imbalances, and swing levels to place DCA rescue layers or trigger an emergency critical exit.
 * **Dynamic Leverage**: Automatically calculates leverage (10x to 100x) based on the structural TP distance to enforce capital efficiency while adhering to Bybit's minimum $5 USDT order limits.
 * **Modular Architecture**: Run the bot continuously via the looper.py or manually trigger specific stages.
## 🏗️ Architecture & Codebase
The codebase is split into specific, single-responsibility modules:
### Core Trading Flow
 * **main.py**: The interactive CLI dashboard. Start the autonomous loop or run a one-off SGSO sequence.
 * **looper.py**: The heartbeat of the bot. Runs the SGSO pipeline every 5 minutes if there are no open positions. If a position is open, it runs the Position Manager (PM) every 15 minutes.
 * **screener.py**: A strict multi-gate filter. Evaluates the BTC regime and screens all Bybit USDT pairs for Liquidity (Gate 1), Volatility/ATR (Gate 2), and Trend/ADX (Gate 3). Outputs candidates to screener_output.json.
 * **gemini_screen.py**: The AI Brain. Enriches the top screener candidates with deep orderbook and indicator data. Asks Gemini to select the best coin, determine direction, and calculate exact TP, Entry, and Leverage. Outputs to gemini_decision.json.
 * **order.py**: The Execution Engine. Syncs the desired leverage on Bybit, cancels open orders on other coins, calculates exact quantities based on your configured USD margin, and places the limit order.
### Risk & Utility
 * **pm.py**: Position Manager. Actively audits open trades. If price moves against the position, it queries Gemini to establish up to 3 DCA safety tiers based on real-time ATR and swing structure, complete with partial TP exits.
 * **indicators.py**: Standard math library for Technical Analysis (EMA, ATR, RSI, ADX, Bollinger Bands, VWAP, Swing Highs/Lows).
 * **exchange.py**: Resilient Bybit V5 API wrapper. Includes automatic retry logic, exponential backoff, and strict error handling for fetching klines, orderbooks, and wallet balances.
 * **config.py**: User configuration. Stores API keys and core trading risk parameters.
## 🚀 Setup & Installation
### 1. Prerequisites
 * Python 3.8+
 * A Bybit Unified Trading Account (UTA) with API keys.
 * A Google Gemini API Key.
### 2. Install Dependencies
You will need the official Bybit SDK and the standard requests library:
```bash
pip install requests pybit

```
### 3. Configuration
Rename the provided example config file:
```bash
mv config.py.example config.py

```
Open config.py and input your credentials and risk parameters:
```python
# Bybit API
BYBIT_API_KEY    = "your_bybit_key_here"
BYBIT_API_SECRET = "your_bybit_secret_here"

# Google Gemini API
GEMINI_API_KEY = "your_gemini_key_here"

# Trading settings
LEVERAGE       = 25       # Fallback leverage multiplier
ORDER_SIZE_USD = 0.25     # Base margin per trade in USD (Recommended: 0.25% of ACCOUNT_SIZE or less)
ACCOUNT_SIZE   = 100      # Total account size in USD

```
## 🛡️ Position Sizing & Risk Management (CRITICAL)
This bot is designed and intended to be run with a **microscopic margin size**.
It is highly recommended to set your ORDER_SIZE_USD to **0.25% or less** of your total ACCOUNT_SIZE.
**Why so small?**
Because this bot utilizes a **No-SL DCA (Dollar Cost Averaging) strategy**, it requires ample free margin to deploy safety rescue grids if a trade moves against you. If your initial entry size is too large, the bot will not have enough capital or margin room to safely average down and exit the position during drawdowns, drastically increasing your risk of liquidation.
*Example: On a $1,000 account, your ORDER_SIZE_USD should ideally be $2.50 or less.* *(Note: If the configured ORDER_SIZE_USD multiplied by the dynamic leverage results in a position value under Bybit's $5 USDT minimum, the bot will automatically scale the quantity up to meet the exchange's minimum requirement.)*
## 🎮 Usage
You can start the bot using the main dashboard interface.
```bash
python3 main.py

```
This will present you with three options:
 1. **SGSO workflow — run once (auto)**: Manually triggers the Screener -> Gemini -> Order pipeline once. Excellent for testing or placing a single high-conviction trade.
 2. **Start looper — run continuously**: Starts the 24/7 autonomous loop. The bot will wake up every 5 minutes to either seek a new trade or manage an existing one.
 3. **Exit**: Closes the application.
### Standalone Module Execution
Because the architecture is heavily modularized, you can run individual scripts to test them independently:
 * python3 screener.py (Generates screener_output.json)
 * python3 gemini_screen.py (Requires screener output; generates gemini_decision.json)
 * python3 order.py (Requires gemini output; executes on exchange)
 * python3 pm.py (Scans active Bybit positions and adjusts DCA/TP grids)
## 📊 File Outputs & Logging
The bot generates several local files to maintain state and provide transparency:
 * **screener_output.json**: Results of the most recent market scan.
 * **gate_skip_log.csv**: A historical record of why coins failed the screening gates.
 * **gemini_decision.json**: The complete AI thesis, confidence score, and calculated execution parameters.
 * **last_order.json**: Receipt of the last successfully placed entry order.
 * **pm_history.csv**: Log of all actions taken by the Position Manager (DCA deployments, emergency exits).
## ⚠️ Disclaimer & Risk Warning
 * **No Stop-Loss Protocol**: This bot inherently relies on a **No-SL / DCA Strategy**. It depends on AI logic to trade out of drawdowns. While highly effective in ranging/choppy markets, sudden, catastrophic black-swan trends can result in liquidation.
 * **Leverage Warning**: High-frequency scalping often utilizes high leverage (up to 100x). Always adhere to the 0.25% margin recommendation.
 * **API Usage**: Gemini API usage may be subject to rate limits. The bot includes exponential backoff logic, but prolonged API outages will pause the bot's ability to create new decisions or adjust DCA grids.
**Trade at your own risk. Never deploy money you cannot afford to lose. It is highly recommended to test this bot on a Bybit Testnet account before using real funds.**

