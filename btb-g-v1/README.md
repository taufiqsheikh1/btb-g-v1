# BTB-G v1 — High-Frequency Scalper (SGSO / PM)

TL;DR
- Autonomous 15-minute scalper for Bybit that alternates between:
  - SGSO flow when there are no active positions: screener → gemini_screen → order (auto).
  - PM (position manager) when there are active positions: pm.py manages DCA tiers and standalone TPs.
- This system intentionally uses a No-Stop-Loss (No-SL) approach in order placement; risk management is handled via DCA + partial TPs in pm.py. This is high-risk — read Safety below.

Contents
- Overview
- Architecture & workflow
- Key components (what each file does)
- Configuration
- Running the bot
- Beginner-friendly setup & run (looper quickstart)
- Artifacts produced
- Safety & troubleshooting

Overview
This repository implements a micro-scalping bot that:
1. Screens the market for candidate coins (screener.py).
2. Uses a Gemini LLM-based decision engine (gemini_screen.py) to pick the single best coin and direction and to compute entry, TP, and dynamic leverage.
3. Places limit orders on Bybit (order.py), enforcing the dynamic leverage and ensuring Bybit's minimum order value rules.
4. Manages active positions (pm.py) by placing DCA limit entries with native partial TPs and creating standalone reduce-only TP orders when needed.
5. Coordinates everything in a 15-minute loop (looper.py).

Architecture & workflow
- looper.py runs continuously every 15 minutes:
  - If there is any active USDT-settled linear position → run pm.execute_strategy() to manage it.
  - If no active position → run SGSO flow:
    1. screener.run() → writes top candidates to screener_output.json
    2. gemini_screen.run() → reads screener_output.json, generates gemini_decision.json
    3. order.run(auto=True) → reads gemini_decision.json and places the limit order
- order.run() will cancel open orders on other symbols before placing a new order (so only the chosen symbol's open orders remain).
- pm.py:
  - Audits a single active position per cycle.
  - Calls Gemini (with retries) to decide HOLD / REPLACE_GRID / CRITICAL_EXIT.
  - For REPLACE_GRID: cancels old safety DCA orders and deploys up to MAX_DCA_TIERS DCA limit orders with in-built partial TPs.
  - If the position lacks standalone TP (reduceOnly) coverage, pm.py asks Gemini for layer-specific TP targets and places them (reduceOnly).
  - Emergency CRITICAL_EXIT executes market close (reduceOnly).

Key components
- screener.py
  - 3-gate filter: liquidity, volatility (ATR%), trend clarity (ADX), scoring (ADX/volume/BB/RSI/5m momentum).
  - Produces screener_output.json and appends failures to gate_skip_log.csv.
- gemini_screen.py
  - Uses Google Gemini (LLM) to select 1 coin + direction and to compute entry, TP, and leverage to target ~30–40% return on margin.
  - Writes gemini_decision.json. Sets sl = 0.0 (NO SL).
  - Falls back to ATR-based algorithmic parameters if Gemini produces invalid output.
- order.py
  - Reads gemini_decision.json and places a limit order (no stop loss) using Bybit unified trading API.
  - Synchronizes symbol-level leverage on exchange, calculates qty honoring Bybit min-order-value (5 USDT) and tick/qty steps.
  - Cancels open orders on other coins before placing the new order.
  - Writes last_order.json after placement.
- pm.py (position manager)
  - Requires GEMINI_API_KEY (gemini-3.1-flash-lite calls).
  - Manages active positions: grid DCA logic, partial TPs, standalone reduceOnly TPs, emergency exit.
  - Logs actions to pm_history.csv.
- looper.py
  - Orchestrates the 15-minute loop and switches between SGSO and PM workflow.

Configuration
- Copy config.py.example → config.py (never commit secrets).
- Required keys:
  - BYBIT_API_KEY, BYBIT_API_SECRET (or API_KEY/API_SECRET fallbacks)
  - GEMINI_API_KEY
- Recommended settings in config.py:
  - ORDER_SIZE_USD (margin per unit trade)
  - LEVERAGE (fallback)
  - ACCOUNT_SIZE (informational)
- Minimum order value handling: code auto-scales very small position values to 5.1 USDT to satisfy Bybit rules.

Requirements
- Python 3.8+
- pip install:
  - requests
  - pybit (pybit.unified_trading)
- (Standard library modules used: json, math, time, csv, os, datetime)

Running
- Manual run (step-by-step):
  1. python3 screener.py          # writes screener_output.json
  2. python3 gemini_screen.py     # reads screener_output.json → writes gemini_decision.json
  3. python3 order.py             # interactive by default; looper uses auto=True
  4. python3 pm.py                # manage active positions manually
- Autonomous full operation:
  - python3 looper.py  # runs 15-min cycles and handles SGSO/PM automatically

Beginner-friendly setup & run (looper quickstart)
Follow these steps to get a local instance running the looper safely for testing.

1. Clone the repo

```bash
git clone https://github.com/taufiqsheikh1/btb-g-v1.git
cd btb-g-v1
```

2. Create a Python virtual environment and install deps

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install requests pybit
```

3. Create config.py

```bash
cp config.py.example config.py
```

Edit `config.py` and set at minimum:
- BYBIT_API_KEY and BYBIT_API_SECRET — your Bybit API keys
- GEMINI_API_KEY — your Google Gemini API key (or leave blank to disable Gemini calls)
- ORDER_SIZE_USD — use a very small value for testing (e.g., 0.21 or 0.5)
- LEVERAGE — optional fallback leverage (e.g., 10)

Important: to avoid unexpected live trades while testing, set ORDER_SIZE_USD to a very small value and/or leave Bybit keys empty. Without Bybit keys, order placement will not proceed.

4. Optional: Use Bybit testnet

The code uses `HTTP(testnet=False)` by default. To test on Bybit testnet, you must either:
- Modify the `HTTP(testnet=False, ...)` constructor calls in `looper.py`, `order.py`, and `pm.py` to `HTTP(testnet=True, ...)`, and use Testnet API keys; or
- Replace the HTTP instantiation with environment-controlled wrapper that passes testnet flag.

5. Dry-run checks

- Run the screener to confirm it fetches data:

```bash
python3 screener.py
```

- Generate a Gemini decision locally (this requires GEMINI_API_KEY):

```bash
python3 gemini_screen.py
```

- If you want to inspect order sizing without placing orders, ensure BYBIT_API_KEY/SECRET are empty (order.py will abort with a helpful message). You can also run order.py interactively which asks for confirmation before placing an order:

```bash
python3 order.py
# answer `n` to decline placement if you're uncertain
```

6. Run the looper (safe checks first)

- Final checklist before starting looper:
  - config.py has correct keys and small ORDER_SIZE_USD for testing
  - You understand this system may place live leverage orders when keys are present

Start the looper:

```bash
python3 looper.py
```

- The looper prints cycle info every run and will either run `pm.py` (if an active position exists) or the SGSO flow (screener → gemini → order).
- Stop the looper with Ctrl+C.

7. Monitor files & logs

- screener_output.json — latest screener output
- gemini_decision.json — latest Gemini trade decision
- last_order.json — last placed order details
- gate_skip_log.csv — screening gate skip history
- pm_history.csv — position manager records

Safety tips for beginners
- Use tiny ORDER_SIZE_USD values (e.g., 0.21 USDT) for testing.
- Consider running with no Bybit keys or with testnet before any live funds are involved.
- Read the code in `order.py` and `pm.py` to understand how orders, leverage, and DCA tiers are placed.

Files produced / logs
- screener_output.json — top candidates
- gemini_decision.json — chosen trade + params from Gemini
- last_order.json — last placed order receipt
- gate_skip_log.csv — gate rejection history from screener
- pm_history.csv — position manager actions
- other console logs printed during runs

Important behavioral notes & safety
- No stop loss: Orders placed by gemini_screen/order intentionally omit SL. pm.py uses DCA + partial TPs to manage risk. This is an aggressive strategy and can lose the entire account — use only with full understanding and small funds.
- High leverage: Gemini dynamically computes leverage between 10x and 100x (clamped). This is extremely risky.
- Order cancellation: order.run() cancels open orders on other symbols before placing new ones (intentional cleanup to keep single-symbol focus each cycle).
- pm.py manages one active position per cycle; additional positions are reported but not wholly managed in the same cycle.
- Bybit min order value (5 USDT) is enforced by the code — position sizing is auto-adjusted to avoid rejections.

Troubleshooting
- Missing keys: scripts will raise/print errors when BYBIT/GEMINI keys are absent.
- If Gemini calls fail → gemini_screen.py falls back to algorithmic heuristics. pm.py has retry/backoff and falls back to HOLD.
- Network/API errors: watch console output and logs (gate_skip_log.csv, pm_history.csv).

Disclaimer
This code is for educational / research use. It executes leveraged trades and intentionally omits stop-loss orders. You are fully responsible for live trading risk. Test thoroughly on testnet or with tiny capital before any live deployment.
