# BTB-G v1 — High-Frequency Scalper (SGSO / PM)

> Branch: more-modular-arch — README updated to match the refactor into modular components and the exact files present on this branch.

TL;DR
- Autonomous 15-minute scalper for Bybit that alternates between:
  - SGSO flow when there are no active positions: screener → gemini_screen → order (auto).
  - PM (position manager) when there are active positions: pm.execute_strategy() manages DCA tiers and standalone TPs.
- This branch splits shared logic into modules (exchange.py, indicators.py) and provides a simple dashboard (main.py). Orders are intentionally placed without stop-loss (No-SL); pm.py provides risk management via DCA and partial TPs. This is high-risk — read Safety below.

Contents
- Overview
- Branch changes (more-modular-arch)
- Architecture & runtime flow
- Files & key modules
- Configuration
- Running (individual modules + dashboard + looper)
- Testing on Bybit testnet
- Artifacts produced / logs
- Safety & troubleshooting

Overview
This repository implements a micro-scalping bot with two coordinated behaviours:
1. SGSO (single-coin, single-direction scalp): screen markets, pick one coin and direction using Gemini, and place a limit entry with dynamic leverage.
2. PM (position manager): when a leveraged position exists, monitor and manage it with tight DCA safety tiers and standalone reduce-only TP orders.

Branch changes (more-modular-arch)
- Shared utilities factored into modules:
  - exchange.py — Bybit HTTP helpers with retries and defensive parsing.
  - indicators.py — shared technical indicator implementations (EMA, ATR, RSI, ADX, Bollinger, VWAP, etc.).
- A small interactive dashboard: main.py exposes menu-driven entry points to run the full flow or individual modules.
- Top-level scripts remain callable directly and also import the shared modules for clearer separation and testability.

Architecture & runtime flow
- looper.py runs every 15 minutes:
  - Creates a fresh Bybit HTTP session each cycle to avoid stale connections.
  - Checks for any active USDT-settled linear position.
  - If active: calls `pm.execute_strategy()` to audit and manage that position (grid updates, standalone TP placement, emergency exit).
  - If no active position: runs SGSO flow — `screener.run()` → `gemini_screen.run()` → `order.run(auto=True)`.
- order.run() cancels open orders on other symbols before placing a new order (keeps single-symbol focus per cycle).

Files & key modules (top-level)
- README.md — you are reading it.
- config.py.example — copy to `config.py` and populate secrets/settings.
- main.py — Dashboard / menu; can run full or partial workflows and provides an auto-order mode.
- looper.py — 15-minute autonomous orchestration.
- screener.py — Multi-gate screener: liquidity, ATR volatility, ADX trend clarity, composite scoring. Writes `screener_output.json` and appends gate failures to `gate_skip_log.csv`.
- gemini_screen.py — Enrichment + 2-step Gemini decision flow: (1) choose coin + direction + thesis, (2) compute entry/tp/leverage. Writes `gemini_decision.json`. Falls back to ATR-based algorithmic parameters if Gemini output invalid.
- order.py — Reads `gemini_decision.json`, syncs leverage on exchange, enforces Bybit min order value (≈5 USDT) by auto-scaling tiny positions, and places limit orders without SL. Writes `last_order.json`. Use `order.run(auto=True)` for looper mode.
- pm.py — Autonomous position manager. Audits one active position per run, consults Gemini (with retry/backoff) for HOLD / REPLACE_GRID / CRITICAL_EXIT decisions, deploys DCA tiers and standalone reduce-only TP orders, and logs actions to `pm_history.csv`. IMPORTANT: pm.py requires `GEMINI_API_KEY` and will raise at import if missing.
- exchange.py — Shared Bybit HTTP wrapper functions with retries used by other modules.
- indicators.py — Shared TA helpers used across scripts.

Configuration
1. Copy `config.py.example` → `config.py` and never commit secrets.
2. Required keys/settings:
   - BYBIT_API_KEY, BYBIT_API_SECRET (or API_KEY/API_SECRET fallbacks used by some modules)
   - GEMINI_API_KEY (required by pm.py; gemini_screen will use it for full LLM operation)
   - ORDER_SIZE_USD — margin per unit trade (small for testing, e.g., 0.21)
   - LEVERAGE — optional fallback leverage
3. Note: pm.py will raise ValueError at import if GEMINI_API_KEY is not set — do not run pm.py without populating this key or modify the code if you want to disable Gemini usage.

Requirements
- Python 3.8+
- pip install:
  - requests
  - pybit (pybit.unified_trading)
- Standard library: json, math, time, csv, os, datetime

Running (examples)
- Use the dashboard to run steps interactively:

```bash
python3 main.py
```

- Screener only:

```bash
python3 screener.py
```

- Gemini decision (consumes screener_output.json):

```bash
python3 gemini_screen.py
```

- Place an order interactively (reads gemini_decision.json):

```bash
python3 order.py
# Interactive mode will ask for confirmation; looper uses order.run(auto=True).
```

- Manually run position manager (requires GEMINI_API_KEY and Bybit API keys):

```bash
python3 pm.py
```

- Autonomous operation (looper — full SGSO/PM orchestration):

```bash
python3 looper.py
```

Testing on Bybit testnet
- Bybit API calls use `HTTP(testnet=False)` by default. To use testnet:
  - Edit the `HTTP(testnet=False, ...)` calls in `looper.py`, `order.py`, `pm.py`, and `main.py` to `HTTP(testnet=True, ...)` and supply testnet API keys; or
  - Wrap pybit HTTP instantiation in a small helper that reads a TESTNET flag from `config.py` or environment variables (recommended for flexible testing).

Artifacts produced / logs
- screener_output.json — latest screener candidates
- gemini_decision.json — last Gemini trade decision
- last_order.json — last placed order receipt
- gate_skip_log.csv — screening gate skip history
- pm_history.csv — position manager actions & risk adjustments
- Console logs printed during runs

Safety notes & important runtime behavior
- No stop loss: Orders placed by gemini_screen/order intentionally omit SL. pm.py uses DCA + partial TPs to manage risk. This is an aggressive strategy and can lose the entire account — use only with extreme caution.
- High leverage: Gemini may compute leverage between 10x and 100x (clamped). Leverage is dangerous — test thoroughly.
- pm.py requires GEMINI_API_KEY and will raise if missing — do not run pm.py without that key unless you modify the module.
- Order cancellation: order.run() cancels open orders on other symbols before placing the new order (intentional cleanup to keep single-symbol focus each cycle).
- pm.py manages a single active position per cycle; additional positions are reported but not fully managed in the same run.
- Bybit min order value (≈5 USDT) is enforced; code auto-scales tiny position values to avoid rejections.

Troubleshooting
- Missing keys: scripts will print/raise errors when API keys are missing — check `config.py`.
- Gemini failures: gemini_screen.py uses fallbacks; pm.py uses exponential backoff and will fallback to HOLD on repeated failures.
- Network/API errors: watch console output and CSV logs (`gate_skip_log.csv`, `pm_history.csv`).

DISCLAIMER
This code is for educational / research use only. It executes leveraged trades and intentionally omits stop-loss orders. You are fully responsible for live trading risk. Test thoroughly on Bybit testnet or with very small amounts before committing real funds.
