"""
paths.py — Central file path constants.
Import anywhere you need to read or write a log or artifact file.
"""
import os

ROOT = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(ROOT, "logs")
os.makedirs(LOGS, exist_ok=True)

# ── Pipeline artifacts (written between stages, read by the next stage) ───────
SCREENER_OUTPUT  = os.path.join(LOGS, "screener_output.json")  # screener → selector
DECISION         = os.path.join(LOGS, "decision.json")         # selector → order
LAST_ORDER       = os.path.join(LOGS, "last_order.json")       # order → pm

# ── Operational logs ──────────────────────────────────────────────────────────
GATE_SKIP_LOG    = os.path.join(LOGS, "gate_skip_log.csv")
PM_HISTORY       = os.path.join(LOGS, "pm_history.csv")
PM_STATE         = os.path.join(LOGS, "pm_state.json")
CYCLE_LOG        = os.path.join(LOGS, "cycle_log.csv")

# ── Dashboard ─────────────────────────────────────────────────────────────────
PNL_HISTORY      = os.path.join(LOGS, "pnl_history.json")
PNL_DB           = os.path.join(LOGS, "pnl.db")

# ── Cooldown state ────────────────────────────────────────────────────────────
COOLDOWN         = os.path.join(LOGS, "cooldown.json")    # pm → looper

# ── Pullback tracking (v4) ────────────────────────────────────────────────────
PULLBACK_TRACKER = os.path.join(LOGS, "pullback_tracker.json")  # selector → selector

# ── Monitoring (v4) ──────────────────────────────────────────────────────────
TICK_LOG         = os.path.join(LOGS, "tick_log.csv")     # every tick outcome
HEARTBEAT        = os.path.join(LOGS, "heartbeat")        # last-tick timestamp

# ── Legacy alias (keeps dashboard and pnl.py working without changes) ─────────
GEMINI_DECISION  = DECISION
