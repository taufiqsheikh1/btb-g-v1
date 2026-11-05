"""
runner.py — wakes the position manager.

Called once per looper cycle while a position is open. It:
  - identifies the position and starts or resumes its thread,
  - builds a short briefing,
  - runs the dsh manager headless with that briefing,
  - records the session id, wake count and wake time.

The thread is the memory. The anchor file is the skeleton. The exchange
holds the orders between wakes, so nothing needs watching in between.
"""

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone

import config
from core import exchange
from paths import (AGENT_ACTIVE, AGENT_ANCHOR, AGENT_BRIEFING, AGENT_LOG,
                   AGENT_NOTES, AGENT_STATE, LAST_ORDER)
import agent.anchor as anchor_mod

WORK = os.path.join(AGENT_ACTIVE, "work")
PROMPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompt.md")
MAX_WAKE_SECONDS = 15 * 60

_SESSION_RE = re.compile(r'"session[_-]?[iI]d"\s*:\s*"([^"]+)"')


def _log(msg):
    stamp = datetime.now(timezone.utc).isoformat()
    with open(AGENT_LOG, "a") as f:
        f.write(f"{stamp} {msg.rstrip()}\n")


def _load_state():
    try:
        with open(AGENT_STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_state(state):
    with open(AGENT_STATE, "w") as f:
        json.dump(state, f, indent=2)


def _opened_at(pos):
    """Prefer the entry receipt timestamp; else first seen."""
    symbol, side = pos.get("symbol"), pos.get("side")
    try:
        with open(LAST_ORDER) as f:
            d = json.load(f)
        if d.get("symbol") == symbol and d.get("direction") == ("LONG" if side == "Buy" else "SHORT"):
            return datetime.fromisoformat(d["timestamp"]).timestamp()
    except Exception:
        pass
    return time.time()


def _ensure_work():
    os.makedirs(WORK, exist_ok=True)
    dst = os.path.join(WORK, "AGENTS.md")
    try:
        with open(PROMPT) as src, open(dst, "w") as out:
            out.write(src.read())
    except FileNotFoundError:
        pass


def _briefing(anchor, pos):
    try:
        with open(AGENT_NOTES) as f:
            notes = f.read()[-1500:]
    except FileNotFoundError:
        notes = ""
    mark = float(pos.get("markPrice") or 0)
    entry = float(pos.get("avgPrice") or 0)
    size = float(pos.get("size") or 0)
    lev = float(pos.get("leverage") or 0)
    upnl = float(pos.get("unrealisedPnl") or 0)
    margin = size * entry / lev if lev else 0
    pnl_pct = (upnl / margin * 100) if margin else 0

    return f"""Wake #{anchor['wake']} for {anchor['symbol']} {anchor['side']}.

Position: {size} units, entry {entry}, mark {mark}, leverage {lev}x.
Unrealized: {upnl:.4f} USDT ({pnl_pct:.1f}% on margin).
Age: {int((time.time() - anchor['opened_at']) / 60)} minutes. Wake #{anchor['wake']}.
Your last intent: {anchor.get('intent') or '(none)'}
Session thread: {'resumed' if anchor.get('session_id') else 'new'}.

Recent notes:
{notes or '(none)'}

Run `btb look` for the full picture, decide, act, then `btb wake --minutes N` (5-60) and one-line `btb note`. Always set the next wake before you finish.
"""


def _run_dsh(anchor, briefing):
    _ensure_work()
    task = briefing
    if not anchor.get("session_id"):
        with open(PROMPT) as f:
            task = f.read() + "\n\n---\n\n" + briefing

    cmd = [getattr(config, "AGENT_DSH_BIN", "dsh"),
           "--profile", getattr(config, "AGENT_DSH_PROFILE", "headless"),
           "--json", "--approval-policy", "never",
           "--permission-mode", "workspace-write", "--add-dir", AGENT_ACTIVE]
    if anchor.get("session_id"):
        cmd += ["--session-id", anchor["session_id"]]
    cmd += ["-"]

    env = dict(os.environ)
    env.setdefault("DSH_HOME", getattr(config, "AGENT_DSH_HOME",
                                        os.path.join(os.path.dirname(AGENT_ACTIVE), "dsh-home")))

    _log(f"wake {anchor['wake']} start session={anchor.get('session_id')}")
    try:
        proc = subprocess.run(cmd, input=task, text=True, cwd=WORK, env=env,
                              capture_output=True, timeout=MAX_WAKE_SECONDS)
    except subprocess.TimeoutExpired:
        _log(f"wake {anchor['wake']} TIMEOUT")
        return

    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    with open(AGENT_LOG, "a") as f:
        f.write(out[-4000:] + "\n")

    # Session ids appear in the event stream; keep the first one.
    m = _SESSION_RE.search(proc.stdout or "")
    if m and not anchor.get("session_id"):
        anchor["session_id"] = m.group(1)
        anchor_mod.save(anchor)

    if proc.returncode != 0:
        _log(f"wake {anchor['wake']} exit {proc.returncode}")
        if anchor.get("session_id") and "unknown" in (proc.stderr or "").lower():
            anchor["session_id"] = None
            anchor_mod.save(anchor)


def tick():
    """One looper cycle. Returns True if a wake ran."""
    if not getattr(config, "AGENT_ENABLED", False):
        return False

    positions = exchange.get_positions()
    anchor = anchor_mod.load()

    if not positions:
        if anchor:
            dest = anchor_mod.archive(anchor["position_id"])
            _log(f"position closed — archived {dest}")
        return False

    pos = positions[0]
    pid = f"{pos.get('symbol')}-{pos.get('side')}-{int(_opened_at(pos))}"

    if anchor and anchor.get("position_id") != pid:
        anchor_mod.archive(anchor["position_id"])
        anchor = None

    if not anchor:
        anchor = anchor_mod.new(pid, pos.get("symbol"), pos.get("side"),
                                float(pos.get("avgPrice") or 0), _opened_at(pos))
        anchor["wake"] = 1
        anchor["next_wake"] = time.time()
        anchor_mod.save(anchor)
        _save_state({"position_id": pid})
        _log(f"thread started {pid}")

    if time.time() < float(anchor.get("next_wake") or 0):
        return False

    if anchor.get("wake", 0) == 0:
        anchor["wake"] = 1
    anchor["next_wake"] = time.time() + 15 * 60  # fallback if the agent forgets
    anchor_mod.save(anchor)

    briefing = _briefing(anchor, pos)
    with open(AGENT_BRIEFING, "w") as f:
        f.write(briefing)
    _run_dsh(anchor, briefing)

    anchor = anchor_mod.load() or anchor
    anchor["wake"] = int(anchor.get("wake", 1)) + 1
    if float(anchor.get("next_wake") or 0) <= time.time():
        anchor["next_wake"] = time.time() + 15 * 60
    anchor_mod.save(anchor)
    return True
