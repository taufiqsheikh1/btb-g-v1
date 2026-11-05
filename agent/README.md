# Position Manager Agent (dsh)

An agent owns an open position from the first wake to its close. It is given
the philosophy and one goal — close at a profit, with a rare small loss — and
the freedom to decide how.

## How a trade runs

1. The looper detects a position and calls `runner.tick()`.
2. A thread and an anchor file are created. Wake #1.
3. Each wake: the manager reads `btb look`, decides, acts through `btb`, writes
   a note, and sets its next wake (5–60 minutes).
4. The exchange holds the orders between wakes. Nothing is polled.
5. On close, the thread and anchor are archived.

The **thread** is the memory (the whole trade stays in front of the agent).
The **anchor** (`logs/agent/active/anchor.json`) is the skeleton: position
identity, wake count, intent, order ids, session id, next wake. If a resume
fails, the anchor reseeds a fresh thread.

## Commands

```
btb look
btb add --price P --tp T
btb target --price P --qty Q [--order-id ID]
btb cancel --order-id ID
btb trim --qty Q
btb leave
btb note --text "..."
btb wake --minutes N
btb history --symbol S
btb status
```

Every order is validated in Python: side, tick, minimum quantity, the $5.10
floor, profitable target side, and the ladder budget. Each order carries a
deterministic `orderLinkId`, so a retried tool call cannot double-place.

## Flags

- `AGENT_ENABLED=False` — the old PM runs instead (instant fallback).
- `AGENT_DRY_RUN=True` — wakes and reasons, places nothing.
- `AGENT_WAKE_MIN` / `AGENT_WAKE_MAX` — wake bounds.
- `AGENT_MAX_ADD_BUDGET_PCT` — total notional cap for the ladder.

## Files

```
agent/prompt.md    the philosophy (copied to the work dir as AGENTS.md)
agent/btb.py       the hands
agent/anchor.py    anchor file and archiving
agent/history.py   on-demand exchange history
agent/runner.py    wake scheduling and dsh invocation
```

Runtime state lives in `logs/agent/` and is never committed.
