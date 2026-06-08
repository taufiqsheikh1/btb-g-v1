# BTB-G-V1: Autonomous AI-Driven Crypto Trading Bot

A sophisticated Python-based automated trading system that leverages **Google Gemini AI** for intelligent decision-making combined with high-frequency scalping strategies on **Bybit** futures.

## 🎯 Project Overview

This project implements an end-to-end trading pipeline that:
- **Screens** cryptocurrency markets for high-probability trade opportunities
- **Analyzes** opportunities using Google Gemini AI with real-time market data
- **Executes** trades with risk management and position sizing
- **Manages** active positions with dynamic DCA (Dollar-Cost Averaging) safety grids and independent layer-based take-profit management

### Key Features

✅ **AI-Powered Decision Making**: Uses Google Gemini API for intelligent trade analysis  
✅ **Multi-Step Workflow**: Screen → AI Analysis → Order Execution  
✅ **Manual & Automated Modes**: Interactive dashboard or fully automated trading  
✅ **Dynamic Risk Management**: Real-time position manager with adaptive safety grids and liquidation protection  
✅ **Independent Layer Exits**: Each filled layer has its own dynamic take-profit target based on market structure  
✅ **High-Frequency Scalping**: Optimized for quick profits and tight exits  
✅ **Real-time Market Data**: Live order book analysis, ATR volatility tracking, RSI indicators  

---

## 📁 Project Structure

```
btb-g-v1/
├── main.py              # Interactive trading dashboard with menu system
├── config.py            # API credentials and trading parameters
├── screener.py          # Market screener for identifying trade opportunities
├── gemini_screen.py     # AI-powered analysis using Google Gemini API
├── order.py             # Order placement and execution logic
├── pm.py                # Position Manager - autonomous risk management engine
└── .gitignore           # Git ignore patterns
```

---

## 🔧 Core Modules

### **main.py** - Trading Dashboard
Interactive CLI menu system for running trading workflows.

**Features:**
- Menu-driven interface with 8 operation modes
- Manual workflow: Screen → AI Analysis → Order execution (with confirmation)
- Fully automated workflow: End-to-end trading without user intervention
- Individual module testing (run screener, Gemini analysis, or order placement separately)
- View last decision and order history
- Launch Position Manager for autonomous risk management

**Menu Options:**
```
[1] Run manual-confirm workflow (screen → Gemini → order)
[2] Run fully automated auto-trade loop (screener → Gemini → auto-order)
[3] Run screener only
[4] Run Gemini screen only
[5] Place order only (uses existing decision)
[6] Show last decision
[7] Show last order
[8] Run Position Manager (autonomous risk engine)
[0] Exit
```

**Usage:**
```bash
python3 main.py
```

---

### **config.py** - Configuration & Credentials
Stores all API keys and trading parameters.

**⚠️ IMPORTANT**: Never commit this file to version control!

**Parameters:**
```python
# Bybit Futures Trading
BYBIT_API_KEY = "your_api_key"
BYBIT_API_SECRET = "your_api_secret"

# Google Gemini AI
GEMINI_API_KEY = "your_gemini_key"

# Trading Settings
LEVERAGE = 25              # Leverage multiplier (25x for aggressive trading)
ORDER_SIZE_USD = 0.21      # Margin per trade in USD
ACCOUNT_SIZE = 100         # Total account size in USD
```

---

### **screener.py** - Market Opportunity Scanner
Automatically scans cryptocurrency pairs to identify high-probability trade candidates.

**Analysis Criteria:**
- Volume spikes and momentum shifts
- Technical indicator confluences
- Support/resistance level breaks
- Volatility patterns (ATR-based)

**Output:**
- Returns top candidate symbols for Gemini AI analysis
- Filters based on liquidity and price action

---

### **gemini_screen.py** - AI Analysis Engine
Leverages Google Gemini API to evaluate trade opportunities using advanced reasoning.

**AI Tasks:**
1. **Market Analysis**: Evaluates technical setup quality
2. **Risk Assessment**: Analyzes entry risk vs. reward
3. **Decision Making**: Buy/Sell/Skip recommendation with confidence levels
4. **Parameter Optimization**: Suggests optimal leverage and position sizing

**Output:**
- `gemini_decision.json`: Stores AI recommendation and analysis

**Example Decision:**
```json
{
  "symbol": "ETHUSDT",
  "recommendation": "BUY",
  "confidence": 0.85,
  "entry_price": 2450.50,
  "take_profit": 2475.25,
  "stop_loss": 2420.00,
  "risk_reward_ratio": 1.5,
  "reasoning": "Strong bullish reversal at support with RSI divergence..."
}
```

---

### **order.py** - Order Execution
Processes Gemini AI recommendations and places orders on Bybit.

**Features:**
- Converts AI recommendations into market orders
- Manual confirmation before execution (manual mode)
- Auto-confirmation in fully automated mode
- Position size validation
- Order confirmation storage

**Output:**
- `last_order.json`: Stores last executed order details

---

### **pm.py** - Position Manager (Autonomous Risk Engine)
The **intelligent backbone** of risk management and dynamic position scaling.

**Core Responsibilities:**
1. **Position Auditing**: Monitors active positions on Bybit in real-time
2. **Risk Assessment**: Fetches live wallet balance and calculates margin utilization
3. **Modular Layer Detection**: Automatically calculates how many active "layers" exist within the current position
4. **Indicator Calculation**: Computes ATR (volatility), RSI (momentum), swing levels (S/R), orderbook imbalances
5. **Gemini Consultation**: Queries AI for risk adjustments, DCA placement, and **independent layer-based exit targets**
6. **DCA Safety Grid**: Dynamically deploys limit entry orders at strategic price levels
7. **Dynamic Layer Exits**: Places independent take-profit targets for each active layer based on real-time market structure

**Advanced Features:**
- **Independent Layer Management**: Each filled position layer gets its own dynamic exit price (not averaged)
- **Structural Exit Pricing**: TP targets based on local resistance, support-turned-resistance, and orderbook imbalances
- **Self-Correcting Logic**: Uses Gemini to continuously evaluate position health and market conditions
- **Exponential Backoff**: Handles API rate limits gracefully
- **Liquidity Sweeps**: Positions safety orders near order book imbalances
- **Rapid Profit Locking**: Layers can exit independently at micro-bounces for quick scalp wins

**Configuration Limits:**
```python
MAX_DCA_TIERS = 3                      # Max safety entry levels
DCA_MIN_DISTANCE_ATR = 0.5             # Minimum spacing from current price
MAX_TOTAL_ALLOCATION_USD = 25.0        # Total risk cap per position
```

**Risk Actions:**
- `HOLD`: No adjustments needed, position is healthy
- `REPLACE_GRID`: Recalibrate DCA and layer TP targets
- `CRITICAL_EXIT`: Emergency market close if risks exceed limits

**Gemini Decision Output:**
```json
{
  "action": "REPLACE_GRID",
  "dca_tiers": [
    {"entry_price": 2440.50, "paired_tp": 2445.00},
    {"entry_price": 2435.00, "paired_tp": 2440.00}
  ],
  "active_tp_targets": [2456.75, 2460.25, 2463.50],
  "reason": "Strong local resistance at 2456-2460. Layers 1-3 positioned for independent micro-exits..."
}
```

**Usage (Standalone):**
```bash
python3 pm.py  # Runs once per execution
```

**Usage (From Dashboard):**
```
Run main.py → Select [8] → Position Manager starts
```

---

## 🚀 Getting Started

### Prerequisites
- Python 3.8+
- Bybit account with futures trading enabled
- Google Gemini API key
- Bybit API key and secret

### Installation

1. **Clone the repository:**
```bash
git clone https://github.com/taufiqsheikh1/btb-g-v1.git
cd btb-g-v1
```

2. **Install dependencies:**
```bash
pip install -r requirements.txt
# or manually:
pip install pybit requests
```

3. **Configure credentials:**
Edit `config.py` and add your API keys:
```python
BYBIT_API_KEY = "your_actual_api_key"
BYBIT_API_SECRET = "your_actual_secret"
GEMINI_API_KEY = "your_gemini_key"
```

4. **Run the dashboard:**
```bash
python3 main.py
```

---

## 📊 Trading Workflows

### **Workflow 1: Manual Confirmation (Option 1)**
```
User → Screener (finds opportunity) → Gemini AI (analyzes) 
→ [User Reviews Decision] → Order Execution → Position Manager monitors
```

**Best for:** Learning, testing, risk-averse trading

### **Workflow 2: Fully Automated (Option 2)**
```
Screener → Gemini AI → Auto-Order → PM (monitors continuously)
```

**Best for:** 24/7 automated trading, scalp strategies

### **Workflow 3: Position Manager Monitoring (Option 8)**
```
Launch PM → Audits active positions → Consults Gemini → Adjusts DCA/TP grids for each layer
```

**Best for:** Managing existing positions, dynamic risk adjustment, independent layer scaling

### **Workflow 4: Individual Component Testing**
- Run screener alone (Option 3)
- Run Gemini analysis only (Option 4)
- Execute standing orders (Option 5)
- View AI decision history (Option 6)
- View order history (Option 7)

---

## 📈 Trading Strategy

### High-Frequency Scalping Approach
- **Target Timeframes**: 15-minute candles for entry/exit signals
- **Position Duration**: Seconds to minutes per trade
- **Profit Target**: 0.3% - 0.7% per scalp (per layer)
- **Risk Approach**: Multiple small wins via independent layer exits

### Key Indicators Used
| Indicator | Purpose | Threshold |
|-----------|---------|-----------|
| **ATR (14-period)** | Volatility measurement | Dynamic (0.5x - 1.2x for DCA spacing) |
| **RSI (14-period)** | Momentum & overbought/sold | < 30 (oversold) or > 70 (overbought) |
| **Swing Levels** | Support & resistance | Last 3 local highs/lows |
| **Order Book Depth** | Liquidity imbalance signal | Bid/Ask ratio analysis |

---

## ⚙️ Risk Management Parameters

| Parameter | Default | Purpose |
|-----------|---------|---------|
| `LEVERAGE` | 25x | Position multiplier on margin |
| `ORDER_SIZE_USD` | $0.21 | Margin per layer unit |
| `MAX_TOTAL_ALLOCATION_USD` | $25 | Total risk cap per position |
| `MAX_DCA_TIERS` | 3 | Max safety entry levels |
| `DCA_MIN_DISTANCE_ATR` | 0.5 | Min distance below/above price for DCA |

### Position Manager Safety Features
✅ **Liquidation Protection**: Monitors LiqPrice constantly  
✅ **Wallet Balance Checks**: Ensures sufficient margin before DCA  
✅ **Independent Layer Exits**: Each layer scales out at its own dynamic target  
✅ **Structural TP Pricing**: Exits based on market structure, not averages  
✅ **Emergency Exit**: CRITICAL_EXIT action triggers market close if risk threshold exceeded  

---

## 📝 Artifact Files

The system generates JSON artifacts for tracking:

### `gemini_decision.json`
Stores the last AI decision from Gemini analysis
```json
{
  "symbol": "ETHUSDT",
  "recommendation": "BUY",
  "confidence": 0.85,
  "entry_price": 2450.50,
  "analysis": "Strong technical setup with confluence...",
  "timestamp": "2026-06-07T18:58:52Z"
}
```

### `last_order.json`
Stores the last executed order details
```json
{
  "symbol": "ETHUSDT",
  "side": "BUY",
  "quantity": 0.5,
  "price": 2450.50,
  "leverage": 25,
  "status": "filled",
  "timestamp": "2026-06-07T19:00:00Z"
}
```

### `pm_history.csv`
CSV log of all position manager actions (DCA placements, layer TP adjustments, emergency exits)
```
timestamp,symbol,action,size,execution_price,reason
2026-06-07T19:05:00Z,ETHUSDT,DCA_TIER_1,0.5,2445.00,Deployed with Native TP at 2450.00
2026-06-07T19:06:00Z,ETHUSDT,MODULAR_TP_1,0.5,2456.75,Layer 1 independent exit positioned at local resistance
```

---

## 🔒 Security Best Practices

⚠️ **CRITICAL**: 
- **Never commit `config.py`** to version control
- Use `.gitignore` to exclude credential files
- Rotate API keys regularly
- Use read-only API keys for data fetching (screener/analysis)
- Restrict trading API keys to specific IPs if possible
- Enable withdrawal whitelist on Bybit

---

## 🛠️ Troubleshooting

### Issue: "Bybit credentials missing"
**Solution**: Ensure `config.py` has valid API credentials

### Issue: "Gemini API became unresponsive"
**Solution**: Check GEMINI_API_KEY validity and API rate limits. System will retry with exponential backoff.

### Issue: "Position Manager: Entry price fetched is invalid (0)"
**Solution**: Refresh position data or close and reopen trade. Check Bybit API connectivity.

### Issue: Orders not executing
**Solution**: 
- Verify Bybit account has futures trading enabled
- Check minimum order size (usually 5 USDT minimum)
- Ensure sufficient margin available
- Verify leverage is set correctly

### Issue: Position Manager layers not exiting at target prices
**Solution**: 
- Verify Gemini is returning valid `active_tp_targets` array
- Check that orderbook has sufficient liquidity at target levels
- Review `pm_history.csv` for deployment logs

---

## 📊 Performance Monitoring

Monitor your trading performance:
1. Review `pm_history.csv` for position management actions and layer exits
2. Check `gemini_decision.json` for AI recommendation quality and TP target accuracy
3. Track win rate from `last_order.json` history
4. Monitor average hold time and profit per layer exit
5. Analyze independence of layer exits (each layer should scale out independently)

---

## 🤝 Contributing

Contributions welcome! Areas for enhancement:
- Additional screening criteria (macro indicators, sentiment analysis)
- Multi-timeframe confirmation logic
- Enhanced AI prompts for better layer exit targeting
- Advanced risk metrics (Sharpe ratio, max drawdown tracking)
- Database integration for trade history and layer performance analysis

---

## ⚠️ Disclaimer

**This is experimental trading software.** Use at your own risk:
- Crypto trading involves substantial risk of loss
- Automated systems can fail unexpectedly
- Start with small position sizes and layer counts
- Always maintain adequate emergency stop procedures
- Do not risk capital you cannot afford to lose
- Layer-based exits may not always fill at target prices in low liquidity conditions

---

## 📞 Support

For issues, questions, or suggestions:
- Review the code comments for implementation details
- Check error messages in console output
- Verify API credentials and connectivity
- Test individual modules before running full workflows
- Monitor `pm_history.csv` for detailed action logs

---

## 📄 License

This project is provided as-is for educational and trading purposes.

---

**Last Updated**: June 2026  
**Version**: v1.1  
**Status**: Active Development
