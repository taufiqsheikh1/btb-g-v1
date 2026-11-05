"""
anchor.py — the structural skeleton for one managed position.

The dsh thread carries the rich memory; this file carries only what must
never drift: which position this is, how many times the manager has woken,
what it currently intends, the live order ids, the session id, and when it
must wake next. It survives restarts and context compaction.

One position at a time. On close the anchor and notes are archived.
"""

import json
import os
import shutil
import time

from paths import AGENT_ANCHOR, AGENT_ACTIVE, AGENT_ARCHIVE, AGENT_NOTES


def now() -> float:
    return time.time()


def clamp_wake(minutes, lo=5, hi=60) -> int:
    try:
        m = int(round(float(minutes)))
    except (TypeError, ValueError):
        m = 15
    return max(lo, min(hi, m))


def load():
    try:
        with open(AGENT_ANCHOR) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save(anchor):
    tmp = AGENT_ANCHOR + ".tmp"
    with open(tmp, "w") as f:
        json.dump(anchor, f, indent=2)
    os.replace(tmp, AGENT_ANCHOR)


def new(position_id, symbol, side, entry, opened_at):
    anchor = {
        "position_id": position_id,
        "symbol": symbol,
        "side": side,
        "entry": float(entry),
        "opened_at": float(opened_at),
        "created_at": now(),
        "wake": 0,
        "next_wake": now(),
        "session_id": None,
        "intent": "",
        "action_seq": 0,
        "orders": [],
        "dry_actions": [],
    }
    save(anchor)
    return anchor


def note(text):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(AGENT_NOTES, "a") as f:
        f.write(f"\n### {stamp}\n{text.strip()}\n")


def archive(position_id):
    """Move the active anchor and notes into archive/<position_id>/."""
    if not os.path.exists(AGENT_ANCHOR):
        return None
    dest = os.path.join(AGENT_ARCHIVE, position_id)
    os.makedirs(dest, exist_ok=True)
    shutil.move(AGENT_ANCHOR, os.path.join(dest, "anchor.json"))
    if os.path.exists(AGENT_NOTES):
        shutil.move(AGENT_NOTES, os.path.join(dest, "notes.md"))
    for name in ("briefing.md", "reply.md"):
        p = os.path.join(AGENT_ACTIVE, name)
        if os.path.exists(p):
            shutil.move(p, os.path.join(dest, name))
    return dest


def next_link_id(anchor, tag="o") -> str:
    """Deterministic, retry-safe order link id (<= 36 chars)."""
    anchor["action_seq"] = int(anchor.get("action_seq", 0)) + 1
    save(anchor)
    base = str(anchor.get("position_id", "pos"))[:8]
    return f"dsh-{base}-{anchor['wake']}-{tag}{anchor['action_seq']}"
