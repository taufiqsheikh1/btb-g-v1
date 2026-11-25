# BTB-G Agent Redesign v2 — cost-first, plan-first

Status: design only, not implemented. Supersedes the v1 manager-only design.

Goal: profitable closes on the **aggregate cost basis**; losses rare and bounded by the plan; LLM cost treated as part of PnL.

## 1. Lessons from v1 (live 2026-11-05/06)

- 3 trades, net −1.09 USDT; wallet 8.25 → 7.17.
- Holds of 9–14h. SOL: +1.0% TP, held to −6.7%. UNI: flat at wake 17, held to −4.8%. WLD: +0.11 at wake 37, ended −0.06.
- LLM ~0.59 USDT/24h at ~80 wakes/day ≈ 8% of equity/day.
- Root causes: the entry approved 1-ATR risk that the manager never enforced; "waiting is the default"; targets were based on the first entry, not the aggregate; the ladder was improvised; there was no cost model.

## 2. Principles

- No stop orders. Exits are decisions with pre-defined conditions.
- Profit is measured on the aggregate after fees + funding, not "price back to entry."
- DCA units must be genuinely small (≤10% of equity); if the account cannot fund the ladder, do not take the trade.
- Tiered TPs; a winner never becomes a loser.
- Market exit only on: hopeless >1 day, confirmed sustained opposite move, near-target stall.
- Compounding is sizing's job; the manager never adds size to recover.
- LLM cost is part of PnL.

## 3. Cost model (the binding constraint)

- Measured ~0.006–0.008 USDT per wake.
- Target ≤2–3 USDT/month (~0.07/day): 1–2 trades/day, 2–4 manager wakes/trade, weekly strategist.
- **Plan once, execute on the exchange, wake on exceptions.** Entry writes the plan and places resting entry/add/TP orders. Python checks prices every 5 minutes for free and wakes dsh only when: an add/TP fills, price enters the invalidation zone, a time trigger fires, or a daily review is due.
- Session rotation every 6 wakes; prompt cache; low reasoning; one position.
- Budget exhausted → no new entries; resting orders continue; 20% reserve for exit wakes.

## 4. Roles

- **Strategist (main):** net-PnL objective; policy, ledger, budget, account capability; can pause. Weekly + after closes + on drawdown event.
- **Entry:** plan or `NO_TRADE`; only when flat + candidate + cooldown; one call.
- **Manager:** executes/adapts; exception handler; conditional wakes.
- **Python control plane:** hard limits no prompt can override.

## 5. Trade plan (`plan.json`)

- thesis, strategy, entry, expiry
- invalidation: structure + level (not a stop order)
- ladder: levels, sizes, max layers, total notional
- aggregate: average after each layer, rescue TP (may be below the original entry), per-layer TPs
- risk: worst case in USDT/%, funding estimate
- exits: hopeless test, confirmed-opposite definition, stall/lock
- EV net of fees + funding
- Python validation → `NO_TRADE` if invalid.

## 6. Ladder solver + capability gate

- `u ≥ 5 USDT`, `s = 1 ATR`, `N` layers, `T = N·u`
- `worst_case = T × ((N−1)·s + 1.5 ATR) ≤ risk budget`
- DCA mode requires `u ≤ 10% of equity`; otherwise single-layer or no trade.
- 7 USDT → `u`=70% → DCA off. 50 USDT → 10% borderline. 100 USDT → 5% → 5–6 layers.
- "Green" is measured against the aggregate, so the rescue TP is derived from the average, not the entry.

## 7. Entry

- Candidate pools: trend pullback (≤1.5 ATR from EMA20) and range extreme with rejection; reject >2 ATR extension; BTC regime gate.
- Inputs: candidates, regime, policy, recent net ledger, wallet, fees/funding.
- Output: full plan or `NO_TRADE`; must compute EV and worst case; may refuse if the account cannot support it.
- Remove the "no stop loss / DCA rescue grid" framing; replace with plan-bounded risk.

## 8. Manager

- Wakes only on plan events + a daily check; 5–10 minute cadence near a trigger, otherwise no call.
- Adds only at planned levels while the thesis is intact; never into a confirmed break; never beyond max exposure.
- The three exits + profit lock (TP1 → breakeven trigger).
- Recalibrate on ATR >25% shift or key-level flip, with a logged reason.
- No hope-limits; `leave` = market.
- Cannot change size/leverage/keys or raise exposure.

## 9. Strategist

- Weekly + after closes; reads ledger + cost; writes `policy.json`.
- Sets unit, risk %, layers, trades/day, daily loss stop, LLM budget, allowed strategies; can pause.
- Account capability: `u > 10%` equity or cost >1%/day → DCA off / dry-run / recommend funding.
- Reviews MFE/MAE and kills losing patterns.

## 10. Control plane

- Guards in Python: max exposure, max layers, trades/day, daily loss stop, cooldown, budget, one position.
- State: `policy.json`, `plan.json`, `anchor.json`, `notes.md`, `ledger.jsonl`, `costs.jsonl`, `decisions.jsonl`.
- Fail-safes: budget breach blocks entries (reserves exits); repeated errors stop + report.

## 11. Account math

| Equity | Unit | DCA | Layers | LLM/day | Cost %/day |
|---|---|---|---|---|---|
| 7 | 5 | off | 1 | 0.03–0.07 | 0.4–1.0% |
| 50 | 5 | borderline | 3–4 | 0.07 | 0.14% |
| 100 | 5 | on | 5–6 | 0.07 | 0.07% |

At 7 USDT the minimum order is 70% of equity; the philosophy is degraded even with tight exits. Dry-run until funded.

## 12. Rollout

- Phase 1: plan object + manager + guards + cost ledger; dry-run 24h.
- Phase 2: entry + strategist + candidate fix; dry-run 48h.
- Phase 3: live 5 USDT minimum, one position, 7 days.
- Acceptance: net positive after fees+LLM; no winner→loser; every exit attributable; ≤3 USDT/month.
- Dry-run fails → do not go live.

## 13. Open decisions

Funding target; risk budget (default 5%); 2 trades/day and −3% daily stop; 2–3 USDT/month LLM budget; strategist pause authority.
