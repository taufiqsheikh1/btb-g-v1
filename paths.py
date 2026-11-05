"""
paths.py — Centralised file path constants.
Import this anywhere you need to read/write a log or artifact file.
"""
import os

# Root of the project (directory containing this file)
ROOT = os.path.dirname(os.path.abspath(__file__))

# All generated artifacts and logs go here
LOGS = os.path.join(ROOT, "logs")
os.makedirs(LOGS, exist_ok=True)

# ── Artifact paths ─────────────────────────────────────────────────────────────
SCREENER_OUTPUT  = os.path.join(LOGS, "screener_output.json")
GEMINI_DECISION  = os.path.join(LOGS, "gemini_decision.json")
LAST_ORDER       = os.path.join(LOGS, "last_order.json")
GATE_SKIP_LOG    = os.path.join(LOGS, "gate_skip_log.csv")
PM_HISTORY       = os.path.join(LOGS, "pm_history.csv")
PM_STATE         = os.path.join(LOGS, "pm_state.json")
PNL_HISTORY      = os.path.join(LOGS, "pnl_history.json")
PNL_DB           = os.path.join(LOGS, "pnl.db")

# ── dsh position-manager state ───────────────────────────────────────────────
AGENT_DIR        = os.path.join(LOGS, "agent")
AGENT_ACTIVE     = os.path.join(AGENT_DIR, "active")
AGENT_ARCHIVE    = os.path.join(AGENT_DIR, "archive")
AGENT_ANCHOR     = os.path.join(AGENT_ACTIVE, "anchor.json")
AGENT_NOTES      = os.path.join(AGENT_ACTIVE, "notes.md")
AGENT_BRIEFING   = os.path.join(AGENT_ACTIVE, "briefing.md")
AGENT_LOG        = os.path.join(AGENT_DIR, "runner.log")
AGENT_REPLY      = os.path.join(AGENT_ACTIVE, "reply.md")
AGENT_STATE      = os.path.join(AGENT_DIR, "state.json")

for _d in (AGENT_DIR, AGENT_ACTIVE, AGENT_ARCHIVE):
    os.makedirs(_d, exist_ok=True)
