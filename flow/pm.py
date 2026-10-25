"""
pm.py — Self-Correcting Autonomous Risk Engine (Position Grid Manager)

Continuously audits active positions and wallet balances on Bybit, consults Gemini for
real-time risk evaluations, and dynamically manages a matched safety DCA entry ladder
with natively attached partial TP limits.

GEMINI / PYTHON DIVISION OF LABOUR:
  Gemini decides:   HOLD / REPLACE_GRID / CRITICAL_EXIT / SOFT_EXIT / CUT_LOSS
                    Structural zone anchors (price references) for DCA tiers
                    Structural TP zone anchors for each tier
                    Whether current TPs are stale
  Python supplies:  Danger score (0-14) + per-factor breakdown + trade-cycle ledger
  Python handles:   ALL price validation and clamping
                    ATR spacing enforcement between tiers
                    Direction guards (DCA below mark for LONG, above for SHORT)
                    Qty sizing, min_qty, tick_size rounding
                    Staircase ordering and de-duplication of TPs
                    Minimum profit validation on every paired TP
                    RoM / RR calculations

Run standalone:
    python3 -m flow.pm
"""

import json
import time
import math
import os
import csv
from datetime import datetime, timezone
import config
from core import exchange, indicators
from core.gemini import ask_gemini_structured
from core.screener import get_btc_regime
from paths import LAST_ORDER, GEMINI_DECISION, PM_HISTORY, PM_STATE

# ── CONFIGURATION & LIMITS ────────────────────────────────────────────────────

MAX_DCA_TIERS            = 3      # Maximum number of scaling safety levels allowed
DCA_MIN_DISTANCE_ATR     = 0.5    # Minimum ATR multiples between mark and first DCA
DCA_TIER_SPACING_ATR     = 0.4    # Minimum ATR spacing between consecutive DCA tiers
MAX_TOTAL_ALLOCATION_USD = 25.0   # Absolute guardrail to prevent runaway exposure
TP_RECALIBRATE_INTERVAL  = 1800   # Seconds between TP recalibrations (30 min)
TP_MIN_UNITS             = 2      # Minimum filled units before TP management activates
MIN_TP_PROFIT_ATR        = 0.3    # Minimum TP distance from DCA entry in ATR units
CYCLE_HISTORY_MAX        = 20     # Finished trade cycles kept in pm_state.json

# Danger-score band edges (see compute_danger_score). Soft only — every verdict
# stays available at every score; the bands only change what the prompt justifies.
DANGER_FAVORABLE_MAX     = 2      # 0-2   → DCA freely
DANGER_NEUTRAL_MAX       = 5      # 3-5   → DCA with structural justification
DANGER_STRAINED_MAX      = 8      # 6-8   → adding needs bounce evidence
                                  # 9+    → critical, adding not justified

DANGER_MAX               = 14     # 4 depth + 3 rebuilds + 2 RSI + 2 structure + 2 exposure + 1 regime

# Exit gate — CUT_LOSS requires PROLONGED reversal evidence, not a single bad tick.
# Without this the bot degenerates into a stop-loss system, which it must not be.
REVERSAL_MIN_AUDITS      = 3      # consecutive adverse 15-min audits (≈45 min)
REVERSAL_MIN_ATR         = 1.0    # price must be at least this far past entry, in ATR


# ── LOGGING ───────────────────────────────────────────────────────────────────

def log_risk_action(symbol, action, size, price, reason):
    """Appends risk adjustment records to the position history CSV."""
    write_header = not os.path.exists(PM_HISTORY) or os.path.getsize(PM_HISTORY) == 0
    with open(PM_HISTORY, "a", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["timestamp", "symbol", "action", "size", "execution_price", "reason"])
        writer.writerow([datetime.now(timezone.utc).isoformat(), symbol, action, size, price, reason])


# ── LEVERAGE LOADING ──────────────────────────────────────────────────────────

def load_trade_leverage(config_leverage):
    """Derives the leverage and order_size_usd that were used to open the initial position."""
    original_leverage  = None
    order_size_usd     = None

    for artifact, lev_key, size_key in [
        (LAST_ORDER,       "leverage", "order_size_usd"),
        (GEMINI_DECISION,  "leverage", "margin_size_usd"),
    ]:
        try:
            with open(artifact) as f:
                data = json.load(f)
                if original_leverage is None:
                    val = data.get(lev_key)
                    if val and int(float(val)) > 0:
                        original_leverage = int(float(val))
                        print(f"📂 Trade leverage loaded from {artifact}: {original_leverage}x")
                if order_size_usd is None:
                    sz = data.get(size_key)
                    if sz and float(sz) > 0:
                        order_size_usd = float(sz)
                        print(f"📂 Order size loaded from {artifact}: ${order_size_usd}")
        except (FileNotFoundError, Exception):
            pass

    if original_leverage is None and config_leverage:
        original_leverage = int(config_leverage)
        print(f"📂 Trade leverage fallback to config.LEVERAGE: {original_leverage}x")

    if order_size_usd is None:
        order_size_pct = getattr(config, "ORDER_SIZE_PCT", 0.25)
        order_size_usd = round(100 * (order_size_pct / 100), 4)
        print(f"⚠️  order_size_usd not found in artifacts — fallback: ${order_size_usd}")

    return original_leverage, order_size_usd


# ── PM STATE (last_tp_run + trade-cycle ledger) ──────────────────────────────

def load_pm_state():
    """Loads persistent PM state from logs/pm_state.json. Returns defaults if missing."""
    try:
        with open(PM_STATE) as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("last_tp_run", 0)
    state.setdefault("current_cycle", None)
    state.setdefault("cycle_history", [])
    return state


def save_pm_state(state):
    """Saves PM state to logs/pm_state.json."""
    with open(PM_STATE, "w") as f:
        json.dump(state, f, indent=2)


def _utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def _load_entry_thesis():
    """Best-effort thesis text from the entry decision artifact."""
    try:
        with open(GEMINI_DECISION) as f:
            return str(json.load(f).get("reason") or json.load(f).get("thesis") or "")[:400]
    except Exception:
        return ""


def start_or_load_cycle(state, symbol, side, entry_price, leverage, margin):
    """
    Returns the ledger entry for the currently open trade.
    Reuses an existing cycle for the same symbol/side (survives restarts);
    archives a stale cycle from a different trade as SUPERSEDED.
    """
    cyc = state.get("current_cycle")
    if cyc and cyc.get("symbol") == symbol and cyc.get("side") == side:
        if cyc.get("status") == "POSITION_CLOSED":
            cyc["status"] = "OPEN"  # position reappeared (e.g. partial-close artifact)
        return cyc

    if cyc:
        print(f"   📕 Archiving stale cycle for {cyc.get('symbol')} {cyc.get('side')} (superseded).")
        _archive_cycle(state, cyc, "SUPERSEDED")

    soc = time.time()
    cyc = {
        "id":            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "symbol":        symbol,
        "side":          side,
        "entry_price":   entry_price,
        "leverage":      leverage,
        "margin":        round(margin, 4),
        "opened_at":     _utc_now_iso(),
        "thesis":        _load_entry_thesis(),
        "reconstructed": False,
        "status":        "OPEN",
        "exit_requested": None,
        "audits":        [],
    }
    state["current_cycle"] = cyc
    print(f"   📗 New trade cycle opened: {symbol} {side} @ {entry_price} ({leverage}x)")
    return cyc


def append_audit(state, cyc, verdict, pnl_pct, mark_price, size):
    """Records one PM audit in the cycle ledger."""
    cyc["audits"].append({
        "t":        _utc_now_iso(),
        "verdict":  verdict,
        "pnl_pct":  round(pnl_pct, 2),
        "mark":     mark_price,
        "size":     size,
    })
    if verdict in ("CUT_LOSS", "CRITICAL_EXIT", "SOFT_EXIT"):
        cyc["exit_requested"] = verdict
    state["current_cycle"] = cyc


def _archive_cycle(state, cyc, exit_cause):
    """Moves a finished cycle into bounded history and clears the active slot."""
    cyc["status"]      = "CLOSED"
    cyc["closed_at"]   = _utc_now_iso()
    cyc["exit_cause"]  = exit_cause
    cyc["final_pnl_pct"] = cyc["audits"][-1]["pnl_pct"] if cyc.get("audits") else None
    history = state.setdefault("cycle_history", [])
    history.append(cyc)
    state["cycle_history"] = history[-CYCLE_HISTORY_MAX:]
    state["current_cycle"] = None


def reconcile_cycle():
    """
    Called by the looper whenever the account is flat. Finishes the ledger entry:
      - position gone            → POSITION_CLOSED (exit cause inferred)
      - position gone + 0 orders → CLOSED, moved to history
    Never closes a cycle while any order is still live.
    """
    state = load_pm_state()
    cyc   = state.get("current_cycle")
    if not cyc:
        return

    if cyc.get("status") == "OPEN":
        cyc["status"] = "POSITION_CLOSED"
        cyc["position_closed_at"] = _utc_now_iso()
        if not cyc.get("exit_requested"):
            # Vanished via TP fills or an external close — infer from size trend.
            cyc["exit_cause"] = "TP_COMPLETED_OR_EXTERNAL"
        print(f"   📕 Trade cycle {cyc['symbol']} {cyc['side']} — position closed "
              f"({cyc.get('exit_cause') or cyc.get('exit_requested')}); awaiting clean sweep.")

    remaining = exchange.count_open_orders()
    if remaining == 0:
        cause = cyc.get("exit_requested") or cyc.get("exit_cause") or "UNKNOWN"
        _archive_cycle(state, cyc, cause)
        print(f"   📗 Trade cycle archived: {cause} | final PnL {cyc.get('final_pnl_pct')}%")
    elif remaining > 0:
        print(f"   ⏳ {remaining} order(s) still live — trade cycle stays half-open until swept.")

    save_pm_state(state)


# ── DANGER SCORING (the risk spectrum) ────────────────────────────────────────

def _consecutive_worsening_rebuilds(cyc):
    """Trailing run of REPLACE_GRID verdicts where PnL got worse each time."""
    audits = cyc.get("audits", [])
    run, prev_pnl = 0, None
    for a in reversed(audits):
        pnl = a.get("pnl_pct", 0.0)
        if a.get("verdict") != "REPLACE_GRID":
            break
        if prev_pnl is not None and pnl <= prev_pnl:
            break
        run += 1
        prev_pnl = pnl
    return run


def compute_danger_score(pnl_pct, cyc, side, entry_price, mark_price, rsi_15m,
                         atr_15m, position_notional_usd, balance, regime):
    """
    Deterministic 0-14 risk score. Higher = the position is further from the
    mean-reversion premise that justifies DCAing. Python computes it; Gemini reads
    it and decides. Never forces an action.
    Print + prompt only — no thresholds gate execution here.
    """
    loss_pct = max(0.0, -pnl_pct)
    if loss_pct >= 200:   depth = 4
    elif loss_pct >= 150: depth = 3
    elif loss_pct >= 100: depth = 2
    elif loss_pct >= 50:  depth = 1
    else:                 depth = 0

    rebuilds_raw = _consecutive_worsening_rebuilds(cyc)
    rebuilds = 3 if rebuilds_raw >= 3 else rebuilds_raw

    rsi = 0
    if rsi_15m is not None:
        if side == "Sell":
            rsi = 2 if rsi_15m >= 68 else (1 if rsi_15m >= 60 else 0)
        else:
            rsi = 2 if rsi_15m <= 32 else (1 if rsi_15m <= 40 else 0)

    adverse_move = 0
    if atr_15m and atr_15m > 0 and entry_price > 0:
        atr_dist = (mark_price - entry_price) / atr_15m if side == "Sell" \
                   else (entry_price - mark_price) / atr_15m
        if atr_dist >= 2.0:   adverse_move = 2
        elif atr_dist >= 1.0: adverse_move = 1

    exposure = 0
    if balance and balance > 0:
        ratio = position_notional_usd / balance
        exposure = 2 if ratio >= 4.0 else (1 if ratio >= 2.0 else 0)

    regime_txt = str(regime or "").upper()
    regime_pts = 0
    if ("BULL" in regime_txt and side == "Sell") or ("BEAR" in regime_txt and side == "Buy"):
        regime_pts = 1

    total = depth + rebuilds + rsi + adverse_move + exposure + regime_pts
    breakdown = (f"depth {depth}, rebuilds {rebuilds} (raw {rebuilds_raw}), rsi {rsi}, "
                 f"adverse_move {adverse_move}, exposure {exposure}, regime {regime_pts}")

    if total <= DANGER_FAVORABLE_MAX:
        band = "FAVORABLE — DCAing and holding are both well justified."
    elif total <= DANGER_NEUTRAL_MAX:
        band = "NEUTRAL — adding still allowed, but only with genuine structural justification."
    elif total <= DANGER_STRAINED_MAX:
        band = ("STRAINED — adding requires evidence of a bounce (RSI turning back in your "
                "favour, price reclaiming the level, book flipping). Price merely having "
                "moved is NOT evidence. Otherwise CUT_LOSS.")
    else:
        band = ("CRITICAL — adding is not justified. Manage the existing grid and let the "
                "take-profits work; exit only on CONFIRMED reversal evidence or acute "
                "liquidation danger.")

    return total, band, breakdown


def compute_reversal_evidence(cyc, side, entry_price, mark_price, atr_15m,
                              rsi_15m, regime):
    """
    Decides whether the market has PROLONGED evidence of reversing against us —
    the only condition that may justify CUT_LOSS.

    Three independent conditions:
      1. persistence — adverse price on N consecutive audits (default 3 ≈ 45 min)
      2. depth       — price at least REVERSAL_MIN_ATR past entry (not noise)
      3. momentum    — RSI pinned against us, or BTC regime opposing

    Returns (level, detail) where level is CONFIRMED / WEAK / NONE.
    A single adverse tick can never reach CONFIRMED.
    """
    audits = cyc.get("audits", []) or []

    def adverse(price):
        if price is None:
            return False
        return price > entry_price if side == "Sell" else price < entry_price

    persistent = 1 if adverse(mark_price) else 0
    for a in reversed(audits):
        if adverse(a.get("mark")):
            persistent += 1
        else:
            break

    depth_atr = 0.0
    if atr_15m and atr_15m > 0:
        depth_atr = ((mark_price - entry_price) / atr_15m) if side == "Sell" \
                    else ((entry_price - mark_price) / atr_15m)
    depth_atr = max(0.0, depth_atr)

    mom_rsi = False
    if rsi_15m is not None:
        mom_rsi = (rsi_15m >= 60) if side == "Sell" else (rsi_15m <= 40)

    regime_txt = str(regime or "").upper()
    mom_regime = ("BULL" in regime_txt and side == "Sell") or ("BEAR" in regime_txt and side == "Buy")
    momentum_ok = mom_rsi or mom_regime

    persistence_ok = persistent >= REVERSAL_MIN_AUDITS
    depth_ok       = depth_atr >= REVERSAL_MIN_ATR

    conditions_met = sum([persistence_ok, depth_ok, momentum_ok])
    if conditions_met == 3:
        level = "CONFIRMED"
    elif conditions_met == 2:
        level = "WEAK"
    else:
        level = "NONE"

    detail = (f"adverse audits in a row: {persistent}/{REVERSAL_MIN_AUDITS} | "
              f"distance past entry: {depth_atr:.2f} ATR (min {REVERSAL_MIN_ATR}) | "
              f"momentum against: RSI {'yes' if mom_rsi else 'no'}, "
              f"regime {'yes' if mom_regime else 'no'}")
    return level, detail


def _trade_outcome_hint(pnl_pct):
    """Reminds the model what the trade is for: letting TPs collect, not bleeding out."""
    if pnl_pct > 0:
        return "Position is currently in PROFIT — protect it with SOFT_EXIT only if the move is flipping."
    return "Position is currently at a loss — this alone is NOT a reason to exit."


def _cycle_summary(cyc, danger_total, band):
    """Compact ledger view injected into the Gemini prompt."""
    if not cyc:
        return "No ledger entry (new position)."

    audits = cyc.get("audits", [])
    path   = " → ".join(f"{a['pnl_pct']:.0f}%" for a in audits[-6:]) or "none yet"
    last   = audits[-1] if audits else None
    last_t = datetime.fromisoformat(last["t"]).strftime("%H:%M UTC") if last else "—"
    rebuilds = _consecutive_worsening_rebuilds(cyc)

    return (
        f"{cyc['symbol']} {('LONG' if cyc['side'] == 'Buy' else 'SHORT')} @ {cyc['entry_price']} | "
        f"{cyc['leverage']}x | opened {datetime.fromisoformat(cyc['opened_at']).strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"- Audits so far: {len(audits)} | PnL path: {path}\n"
        f"- Last verdict: {last['verdict'] if last else 'none'} ({last_t})\n"
        f"- Consecutive REPLACEs with worsening PnL: {rebuilds}\n"
        f"- Danger score: {danger_total}/{DANGER_MAX} — {band}"
    )


# ── GEMINI CONSULTATIONS ──────────────────────────────────────────────────────

def consult_gemini_grid(symbol, side, total_active_qty, unit_qty, active_units_count,
                        entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
                        open_dca_orders, atr_15m, rsi_15m, highs, lows, bid_ratio,
                        balance_info, order_size_usd, btc, cycle_summary,
                        reversal_level, reversal_detail, cut_loss_allowed):
    """
    Tactical consultation with Gemini Autonomous Grid Engine.

    Gemini returns structural ZONE ANCHORS — price reference levels it identifies
    as meaningful demand/supply zones. Python then slots DCA tiers into those zones
    with correct ATR spacing, direction validation, sizing, and rounding applied.

    Gemini does NOT return exact entry_price values — those are computed here.
    """
    prompt = f"""You are a high-frequency scalping risk manager auditing an active leveraged position's DCA safety grid.

ACTIVE POSITION STATE:
- Symbol: {symbol}
- Direction: {"LONG (Buy)" if side == "Buy" else "SHORT (Sell)"}
- Position Size: {total_active_qty} units ({active_units_count} filled layers)
- Average Entry Price: {entry_price}
- Current Mark Price: {mark_price}
- Leverage: {original_leverage}x
- Unrealized PnL: {unrealized_pnl} USDT ({pnl_pct:.2f}% on margin)
- Existing open DCA orders: {len(open_dca_orders)} tiers
- Available balance: {balance_info['available_balance']} USDT
- {_trade_outcome_hint(pnl_pct)}

BTC MACRO REGIME:
- Regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}
- Weight CRITICAL_EXIT more heavily if regime strongly opposes trade direction.

MARKET CONTEXT:
- 15m ATR: {atr_15m} ({(atr_15m/mark_price)*100:.3f}% of price)
- 15m RSI: {rsi_15m}
- Recent Swing Highs (resistance): {highs}
- Recent Swing Lows (support): {lows}
- Orderbook Bid/Ask Depth Ratio: {bid_ratio:.2f} (>0.5 = bid-heavy, <0.5 = ask-heavy)

TRADE CYCLE LEDGER (this trade, entry → now):
{cycle_summary}

REVERSAL EVIDENCE (computed from the ledger by Python):
- Level: {reversal_level}
- {reversal_detail}
- CUT_LOSS is currently {"PERMITTED" if cut_loss_allowed else "NOT PERMITTED"} for this audit.

RISK SPECTRUM — STRATEGY PHILOSOPHY:
This strategy deliberately avoids stop-losses by DCAing in small portions. That premise
only holds while the mean-reversion thesis is intact. The danger score measures how far
the trade has drifted from that premise, and every point removes justification for
adding depth.

- DCAing is the preferred recovery tool at FAVORABLE/NEUTRAL scores.
- At STRAINED (6+), adding requires evidence of a bounce — RSI turning back in your
  favour, price reclaiming a level, orderbook flipping. Price merely having moved in
  your favour is NOT bounce evidence.
- At CRITICAL (9+), adding is not justified. Manage the existing grid and let the
  take-profits work — do NOT exit merely because the score is high.
- The danger score is NOT an exit trigger. It only withholds permission to add.
- A position being at a loss is NOT a reason to exit. This system exists to recover
  through small DCA portions, not to collect stop-losses.
- Repeated REPLACEs that made PnL worse are a warning, not proof of reversal. Only
  PROLONGED reversal evidence may justify an exit.

DECISION LOGIC:
- HOLD: Grid appropriately placed. No recalibration needed. Prefer this when unsure.
- REPLACE_GRID: Grid stale, misaligned, or price moved enough that levels are no longer meaningful.
- CRITICAL_EXIT: Acute danger only — liquidation imminent, catastrophic structure break,
  runaway adverse move. Rare.
- SOFT_EXIT: Position is in PROFIT but the market flipped against it — take the win.
  Never use this on a losing position.
- CUT_LOSS: Exit at a controlled loss. ONLY permitted when REVERSAL EVIDENCE = CONFIRMED,
  meaning the market has shown a prolonged, structurally confirmed reversal against this
  position (multiple consecutive adverse audits + real ATR displacement + momentum
  against). One bad tick, one adverse candle, or a small drawdown does NOT qualify.
  If CUT_LOSS is NOT PERMITTED, do not choose it — use HOLD or REPLACE_GRID instead.

FOR REPLACE_GRID — provide structural ZONE ANCHORS (not exact order prices):
- "dca_zones": Price levels where you see meaningful demand (LONG) or supply (SHORT) concentration.
  These are your structural reference points — demand zones, prior swing lows/highs, BB bands.
  Provide up to {MAX_DCA_TIERS} zones. Python will slot the actual orders relative to these zones
  with proper ATR spacing and direction validation applied automatically.
- "tp_zones": For each DCA zone, the structural TP target above (LONG) or below (SHORT).
  Where do you expect price to stall/reverse after bouncing from that demand/supply zone?
  Target the nearest credible resistance (LONG) or support (SHORT) — realistic micro-scalp exits.

Be specific in your reason: cite ATR context, RSI state, swing levels, and orderbook imbalance.
"""

    system_instruction = (
        "You are a self-correcting autonomous scalping risk engine. "
        "Identify structural zones with precision. Do not do arithmetic — "
        "zone identification and structural judgment are your only tasks."
    )

    allowed_actions = ["HOLD", "REPLACE_GRID", "CRITICAL_EXIT", "SOFT_EXIT"]
    if cut_loss_allowed:
        allowed_actions.append("CUT_LOSS")

    schema = {
        "type": "OBJECT",
        "properties": {
                "action":    {"type": "STRING", "enum": allowed_actions},
            "dca_zones": {
                "type":  "ARRAY",
                "items": {"type": "NUMBER"},
            },
            "tp_zones": {
                "type":  "ARRAY",
                "items": {"type": "NUMBER"},
            },
            "reason": {"type": "STRING"},
        },
        "required": ["action", "dca_zones", "tp_zones", "reason"],
    }

    print("🧠 Consulting Gemini Autonomous Grid Engine for strategic decisions...")
    try:
        decision = ask_gemini_structured(prompt, system=system_instruction, schema=schema)
    except Exception as e:
        print(f"⚠️ Grid Decision Engine error: {e}. Defaulting to HOLD position.")
        decision = {
            "action":    "HOLD",
            "dca_zones": [],
            "tp_zones":  [],
            "reason":    f"Fallback to HOLD due to engine communication failure: {str(e)}",
        }
    return decision


def consult_gemini_tp_recalibrate(symbol, side, total_active_qty, unit_qty,
                                   active_units_count, entry_price, mark_price,
                                   original_leverage, unrealized_pnl, pnl_pct,
                                   existing_tp_orders, atr_15m, rsi_15m,
                                   highs, lows, bid_ratio, order_size_usd, btc):
    """
    30-minute TP recalibration consultation.

    Gemini returns structural TARGET ZONES — price levels it identifies as
    meaningful resistance (LONG) or support (SHORT). Python converts these
    to valid, sized, de-duplicated, directionally correct orders.
    """
    existing_tp_summary = [
        {"price": float(o.get("price", 0)), "qty": float(o.get("qty", 0))}
        for o in existing_tp_orders
    ]

    prompt = f"""You are a scalping exit strategist performing a 30-minute review of active take-profit orders on a leveraged position.

POSITION STATE:
- Symbol: {symbol}
- Direction: {"LONG (Buy)" if side == "Buy" else "SHORT (Sell)"}
- Position Size: {total_active_qty} units across {active_units_count} filled layers
- Average Entry Price: {entry_price}
- Current Mark Price: {mark_price}
- Leverage: {original_leverage}x
- Unrealized PnL: {unrealized_pnl} USDT ({pnl_pct:.2f}% on margin)

EXISTING TP ORDERS (currently live on exchange):
{json.dumps(existing_tp_summary, indent=2) if existing_tp_summary else "None"}

BTC MACRO REGIME:
- Regime: {btc['regime']} | Price: ${btc['btc_price']} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}
- If regime opposes trade direction, prefer tighter TPs to lock gains faster.

MARKET CONTEXT:
- 15m ATR: {atr_15m} ({(atr_15m / mark_price) * 100:.3f}% of price)
- 15m RSI: {rsi_15m}
- Swing Highs (resistance): {highs}
- Swing Lows (support): {lows}
- Orderbook Bid/Ask Depth Ratio: {bid_ratio:.2f}

YOUR TASK — structural judgment only:
Assess whether existing TP orders are still aligned with current structure.

- HOLD: TPs are well-placed. No action needed.
- REPLACE: Structure has shifted. Provide {active_units_count} structural TARGET ZONES.

FOR REPLACE — provide structural TARGET ZONES (not exact order prices):
- "tp_target_zones": List of {active_units_count} price levels where you see meaningful
  resistance (LONG) or support (SHORT) — where price is structurally likely to stall.
  Order nearest-to-furthest from current mark price.
  Python will handle direction validation, qty sizing, de-duplication, and rounding.

Do NOT calculate: qty per zone, exact order sizes, staircase arithmetic. Those are handled externally.
"""

    system = (
        "You are a surgical scalping exit engine performing a 30-minute TP audit. "
        "Identify structural levels with precision. Only recommend REPLACE when structure "
        "has genuinely shifted. Do not do arithmetic."
    )

    schema = {
        "type": "OBJECT",
        "properties": {
            "action":          {"type": "STRING", "enum": ["HOLD", "REPLACE"]},
            "tp_target_zones": {"type": "ARRAY", "items": {"type": "NUMBER"}},
            "reason":          {"type": "STRING"},
        },
        "required": ["action", "tp_target_zones", "reason"],
    }

    print("🧠 Consulting Gemini for 30-min TP recalibration...")
    try:
        result = ask_gemini_structured(prompt, system=system, schema=schema)
        print(f"   Verdict: {result.get('action')} | Reason: {result.get('reason', '')}")
        return result
    except Exception as e:
        print(f"⚠️ TP recalibration Gemini call failed: {e}. Defaulting to HOLD.")
        return {"action": "HOLD", "tp_target_zones": [], "reason": f"Fallback to HOLD due to error: {e}"}


# ── RISK ACTIONS ──────────────────────────────────────────────────────────────

def execute_critical_exit(symbol, size, side, position_idx, reason):
    """Executes a critical emergency close via market order."""
    print("🚨 EMERGENCY SYSTEM CUT-OFF TRIGGERED! Closing position via Market Order.")
    close_side = "Sell" if side == "Buy" else "Buy"
    try:
        exchange.cancel_all_orders(symbol)
        r = exchange.place_market_close(symbol, close_side, position_idx, size)
        print(f"✅ Position closed successfully. Exchange Code: {r.get('retCode')}")
        log_risk_action(symbol, "CRITICAL_EXIT", size, r.get("result", {}).get("price", 0.0), reason)
    except Exception as ex:
        print(f"❌ Emergency close rejected: {ex}")


def _build_dca_price(zone_anchor, side, mark_price, atr_15m, tier_index,
                     deployed_prices, tick_size):
    """
    Convert a structural zone anchor from Gemini into a validated, spaced DCA entry price.

    Rules applied (all in Python — Gemini never does this math):
    1. Must be on the correct side of mark (below for LONG, above for SHORT).
    2. Must be at least DCA_MIN_DISTANCE_ATR × ATR from mark.
    3. Must be at least DCA_TIER_SPACING_ATR × ATR from every already-deployed tier.
    4. Rounded to tick_size.
    If the zone_anchor violates rule 1 or 2, we snap it to the minimum safe distance.
    """
    atr_offset_min  = atr_15m * DCA_MIN_DISTANCE_ATR
    atr_offset_tier = atr_15m * DCA_TIER_SPACING_ATR

    if side == "Buy":  # LONG — DCA below mark
        # Snap to minimum safe distance from mark
        max_safe = mark_price - atr_offset_min
        price    = min(zone_anchor, max_safe)
        # Enforce spacing from already-deployed tiers
        for prev in deployed_prices:
            if price > prev - atr_offset_tier:
                price = prev - atr_offset_tier
    else:  # SHORT — DCA above mark
        min_safe = mark_price + atr_offset_min
        price    = max(zone_anchor, min_safe)
        for prev in deployed_prices:
            if price < prev + atr_offset_tier:
                price = prev + atr_offset_tier

    return exchange._round_price(price, tick_size)


def _build_tp_price(tp_zone, dca_price, side, atr_15m, tick_size):
    """
    Convert a structural TP zone anchor into a validated paired TP price.

    Rules:
    1. Must be on the profitable side of the DCA entry (above for LONG, below for SHORT).
    2. Must be at least MIN_TP_PROFIT_ATR × ATR from the DCA entry.
    3. Rounded to tick_size.
    """
    min_profit_dist = atr_15m * MIN_TP_PROFIT_ATR

    if side == "Buy":  # LONG — TP above DCA entry
        min_tp = dca_price + min_profit_dist
        price  = max(tp_zone, min_tp)
    else:  # SHORT — TP below DCA entry
        max_tp = dca_price - min_profit_dist
        price  = min(tp_zone, max_tp)

    return exchange._round_price(price, tick_size)


def execute_replace_grid(symbol, side, position_idx, open_dca_orders, dca_zones, tp_zones,
                         order_size_usd, original_leverage, mark_price, atr_15m,
                         min_qty, qty_step, tick_size):
    """
    Purges the old safety grid and deploys new calibrated DCA layers.

    Takes Gemini's structural zone anchors and:
    - Validates direction (below mark for LONG, above for SHORT)
    - Enforces ATR spacing between tiers
    - Validates that paired TPs are profitable (above DCA entry for LONG, below for SHORT)
    - Enforces minimum profit distance on every TP
    - Sizes quantities from order_size_usd × leverage / price
    - Rounds all prices and quantities to exchange precision
    """
    print("🔄 Recalibrating safety DCA layers...")

    # Purge legacy DCA orders
    for o in open_dca_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as ex:
            print(f"⚠️ Failed to purge old DCA order: {ex}")

    deployed_dca_orders = []
    deployed_prices     = []  # track for inter-tier spacing
    total_deployed_usd  = 0.0

    # Pad zone lists if Gemini returned fewer than requested
    n_tiers = min(len(dca_zones), MAX_DCA_TIERS) if dca_zones else 0
    if n_tiers == 0:
        print("   ⚠️  No DCA zones returned by Gemini. Grid not replaced.")
        return deployed_dca_orders

    for i in range(n_tiers):
        if total_deployed_usd + order_size_usd > MAX_TOTAL_ALLOCATION_USD:
            print(f"   ⛔ Allocation cap ${MAX_TOTAL_ALLOCATION_USD} reached. Skipping tier {i+1} and beyond.")
            break

        raw_zone    = float(dca_zones[i])
        raw_tp_zone = float(tp_zones[i]) if i < len(tp_zones) else None

        # ── Build validated DCA price ────────────────────────────────────────
        dca_price = _build_dca_price(
            raw_zone, side, mark_price, atr_15m, i, deployed_prices, tick_size
        )

        # ── Build validated TP price ─────────────────────────────────────────
        if raw_tp_zone is not None:
            tp_price = _build_tp_price(raw_tp_zone, dca_price, side, atr_15m, tick_size)
        else:
            # Fallback: 0.5 ATR beyond DCA entry
            fallback_offset = atr_15m * 0.5
            raw_fallback    = dca_price + fallback_offset if side == "Buy" else dca_price - fallback_offset
            tp_price        = _build_tp_price(raw_fallback, dca_price, side, atr_15m, tick_size)
            print(f"   ℹ️  Tier {i+1}: no TP zone provided — using ATR fallback TP {tp_price}")

        # ── Sizing ───────────────────────────────────────────────────────────
        position_size_usd = order_size_usd * original_leverage
        if position_size_usd < 5.0:
            position_size_usd = 5.1

        dca_qty = exchange._round_qty(position_size_usd / dca_price, qty_step)
        if dca_qty < min_qty:
            dca_qty = min_qty
        if dca_qty * dca_price < 5.0:
            steps   = math.ceil((5.1 / dca_price) / qty_step)
            dca_qty = round(steps * qty_step, len(str(qty_step).split(".")[-1]))
            if dca_qty < min_qty:
                dca_qty = min_qty

        print(f"   [Tier {i+1}] DCA limit + TP ({exchange.TP_ORDER_TYPE}): "
              f"{dca_qty} units at {dca_price} (TP: {tp_price}) "
              f"[Zone anchor: {raw_zone:.4f}] [Val: ${round(dca_qty * dca_price, 2)}]")

        try:
            r = exchange.place_dca_order(symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                deployed_dca_orders.append({"qty": dca_qty, "entry_price": dca_price})
                deployed_prices.append(dca_price)
                total_deployed_usd += order_size_usd
                log_risk_action(symbol, f"DCA_TIER_{i+1}", dca_qty, dca_price,
                                f"Zone anchor {raw_zone:.4f} → placed at {dca_price} | TP {tp_price}")
            else:
                print(f"   ⚠️ Exchange rejected Tier {i+1}: {r.get('retMsg')} (Code: {r.get('retCode')})")
        except Exception as ex:
            print(f"   ❌ Failed to deploy DCA safety tier {i+1}: {ex}")

    return deployed_dca_orders


def manage_tp_orders(symbol, side, position_idx, active_tp_orders, total_active_qty,
                     unit_qty, active_units_count, entry_price, mark_price,
                     original_leverage, unrealized_pnl, pnl_pct, atr_15m, rsi_15m,
                     highs, lows, bid_ratio, order_size_usd, min_qty, qty_step, tick_size, btc):
    """
    30-minute TP recalibration. Sends full position state and existing TP orders to Gemini.
    Gemini returns structural TARGET ZONES. Python converts these to valid orders:
    - Direction validation (profitable side of mark)
    - Qty sizing from margin/leverage
    - De-duplication via staircase spacing
    - tick_size rounding
    """
    tp_close_side = "Sell" if side == "Buy" else "Buy"

    directional_tp_orders = [
        o for o in active_tp_orders
        if o.get("side") == tp_close_side and
           (o.get("reduceOnly") == True or str(o.get("reduceOnly", "")).lower() == "true")
    ]

    print(f"\n📋 30-min TP recalibration — {len(directional_tp_orders)} existing standalone TP order(s) found.")

    decision      = consult_gemini_tp_recalibrate(
        symbol, side, total_active_qty, unit_qty, active_units_count,
        entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
        directional_tp_orders, atr_15m, rsi_15m, highs, lows, bid_ratio, order_size_usd, btc,
    )
    action        = decision.get("action", "HOLD")
    raw_zones     = decision.get("tp_target_zones", [])
    tp_reason     = decision.get("reason", "")

    if action == "HOLD":
        print("✅ Gemini: existing TPs are well-placed. No changes made.")
        return

    # REPLACE — cancel all existing standalone TPs first
    print(f"🔄 Gemini: replacing TP orders. Cancelling {len(directional_tp_orders)} existing order(s)...")
    for o in directional_tp_orders:
        try:
            exchange.cancel_order(symbol, o["orderId"])
            time.sleep(0.1)
        except Exception as ex:
            print(f"   ⚠️ Failed to cancel TP order {o.get('orderId')}: {ex}")

    # ── Build TP grid from Gemini's structural target zones ───────────────────
    # Python resolves every price: direction guard, minimum profit, spacing, rounding.
    position_size_usd = order_size_usd * original_leverage
    qty_decimals      = len(str(qty_step).split(".")[-1])
    profit_spacing    = (atr_15m * 0.6) if atr_15m else (entry_price * 0.003)
    min_profit_dist   = (atr_15m * MIN_TP_PROFIT_ATR) if atr_15m else (entry_price * 0.002)
    allocated_qty     = 0.0

    tp_grid = []
    for layer_idx in range(active_units_count):
        # ── 1. Resolve price from zone anchor ──────────────────────────────
        p_price = 0.0
        if layer_idx < len(raw_zones):
            candidate = exchange._round_price(float(raw_zones[layer_idx]), tick_size)
            # Direction guard: must be on profitable side of mark
            if side == "Buy" and candidate > mark_price:
                # Additionally enforce minimum profit from entry
                if candidate < entry_price + min_profit_dist:
                    candidate = exchange._round_price(entry_price + min_profit_dist * (layer_idx + 1), tick_size)
                p_price = candidate
            elif side == "Sell" and candidate < mark_price:
                if candidate > entry_price - min_profit_dist:
                    candidate = exchange._round_price(entry_price - min_profit_dist * (layer_idx + 1), tick_size)
                p_price = candidate
            else:
                print(f"   ⚠️ Layer {layer_idx + 1}: zone {candidate} wrong side of mark {mark_price}. Using ATR fallback.")

        if p_price <= 0.0:
            # ATR-based fallback: stagger from entry or mark (whichever is profitable)
            base   = max(entry_price, mark_price) if side == "Buy" else min(entry_price, mark_price)
            offset = profit_spacing * (layer_idx + 1)
            raw    = base + offset if side == "Buy" else base - offset
            p_price = exchange._round_price(raw, tick_size)

        # ── 2. Derive qty from margin size at this price ───────────────────
        if layer_idx == active_units_count - 1:
            layer_qty = round(total_active_qty - allocated_qty, qty_decimals)
        else:
            layer_qty = exchange._round_qty(position_size_usd / p_price, qty_step)

        if layer_qty < min_qty:
            layer_qty = min_qty

        tp_grid.append({"qty": layer_qty, "tp_price": p_price})
        allocated_qty = round(allocated_qty + layer_qty, qty_decimals)

    # ── Staircase de-duplication ──────────────────────────────────────────────
    seen_prices = {}
    for idx, tp_item in enumerate(tp_grid):
        raw_price = tp_item["tp_price"]
        if raw_price in seen_prices:
            seen_prices[raw_price] += 1
            step_offset = (atr_15m * 0.15) if atr_15m else (raw_price * 0.001)
            adjusted    = raw_price + (seen_prices[raw_price] * step_offset) if side == "Buy" \
                          else raw_price - (seen_prices[raw_price] * step_offset)
            tp_grid[idx]["tp_price"] = exchange._round_price(adjusted, tick_size)
        else:
            seen_prices[raw_price] = 0

    # ── Sort: ascending for LONG (nearest first), descending for SHORT ────────
    tp_grid.sort(key=lambda x: x["tp_price"], reverse=(side == "Sell"))

    print(f"🔄 Deploying {len(tp_grid)} recalibrated TP order(s) "
          f"({tp_close_side}, reduceOnly, {exchange.TP_ORDER_TYPE})...")
    for idx, tp_item in enumerate(tp_grid):
        p_qty   = exchange._round_qty(tp_item["qty"], qty_step)
        p_price = exchange._round_price(tp_item["tp_price"], tick_size)
        if p_qty < min_qty:
            p_qty = min_qty

        print(f"   [TP {idx + 1}] {p_qty} units at {p_price} (reduceOnly=True)...")
        try:
            r = exchange.place_tp_order(symbol, tp_close_side, position_idx, p_price, p_qty, qty_step)
            time.sleep(0.1)
            if r.get("retCode") == 0:
                print(f"      ✅ Placed at {p_price}")
                log_risk_action(symbol, f"TP_RECALIBRATE_{idx + 1}", p_qty, p_price,
                                f"30-min recalibration. {tp_reason}")
            else:
                print(f"      ⚠️ Rejected: {r.get('retMsg')} (Code: {r.get('retCode')})")
        except Exception as ex:
            print(f"      ❌ Failed to place TP order {idx + 1}: {ex}")


# ── MAIN ──────────────────────────────────────────────────────────────────────

def execute_strategy():
    config_leverage = getattr(config, "LEVERAGE", None)

    if not getattr(config, "BYBIT_API_KEY", None) or not getattr(config, "BYBIT_API_SECRET", None):
        print("❌ Bybit credentials missing. Update config.py first.")
        return

    original_leverage, order_size_usd = load_trade_leverage(config_leverage)

    # ── Load persistent PM state ──────────────────────────────────────────────
    pm_state = load_pm_state()

    # ── Fetch active positions ────────────────────────────────────────────────
    print("📡 Auditing active positions on exchange...")
    try:
        positions_list = exchange.get_positions()
    except Exception as e:
        print(f"❌ Handshake failed: {e}")
        return

    if not positions_list:
        print("🟢 No active positions found. Position Manager is dormant. Exiting.")
        return

    if len(positions_list) > 1:
        unmanaged = [p.get("symbol", "?") for p in positions_list[1:]]
        print(f"⚠️  {len(unmanaged)} additional position(s) found but NOT managed this cycle: {unmanaged}")
        print(f"   Re-run pm.py after this cycle to manage remaining positions.")

    pos          = positions_list[0]
    symbol       = pos.get("symbol")
    side         = pos.get("side")
    size         = float(pos.get("size", 0.0))
    entry_price  = float(pos.get("avgPrice") or pos.get("entryPrice") or 0.0)
    mark_price   = float(pos.get("markPrice") or 0.0)
    pos_leverage = float(pos.get("leverage") or 10.0)
    unrealized_pnl = float(pos.get("unrealisedPnl") or pos.get("unrealizedPnl") or 0.0)
    position_idx = int(pos.get("positionIdx", 0))

    if original_leverage is None:
        original_leverage = int(pos_leverage)
        print(f"⚠️  No trade artifact found. Using position-reported leverage: {original_leverage}x")

    if entry_price <= 0:
        print("⚠️ Entry price fetched is invalid (0). Aborting to safeguard collateral.")
        return

    # ── Wallet balance ────────────────────────────────────────────────────────
    print("📡 Auditing exchange wallet balance...")
    balance_info = exchange.get_wallet_balance_usdt()
    print(f"   Wallet Balance: ${balance_info['total_wallet_balance']} | Available: ${balance_info['available_balance']}")

    margin  = (size * entry_price) / pos_leverage
    pnl_pct = (unrealized_pnl / margin) * 100 if margin > 0 else 0.0

    print(f"\n⚡ Active Position Found: {symbol} | Side: {side} | Size: {size}")
    print(f"   Entry: {entry_price} | Current Mark: {mark_price}")
    print(f"   Leverage: {pos_leverage}x | Trade Leverage (sizing): {original_leverage}x | "
          f"Margin: ${round(margin, 2)} | Unrealized PnL: {round(pnl_pct, 2)}%")

    # ── Instrument filters ────────────────────────────────────────────────────
    filters   = exchange.get_instrument_info(symbol)
    min_qty   = filters["min_qty"]
    qty_step  = filters["qty_step"]
    tick_size = filters["tick_size"]

    # ── Open orders ───────────────────────────────────────────────────────────
    try:
        open_dca_orders, active_tp_orders = exchange.get_open_orders(symbol)
    except Exception as e:
        print(f"⚠️ Failed to fetch active orders: {e}")
        open_dca_orders, active_tp_orders = [], []

    # Filter DCA orders to matching side only
    open_dca_orders = [o for o in open_dca_orders if o.get("side") == side]

    # ── Live indicators ───────────────────────────────────────────────────────
    print("⚙️  Calculating live indicators & scanning orderbook imbalance...")
    try:
        c15 = exchange.get_klines(symbol, "15", limit=60)
    except RuntimeError as e:
        print(f"❌ Cannot fetch candles: {e}. Aborting to protect position.")
        return

    closes_15   = [c["close"] for c in c15]
    atr_15m     = indicators.calc_atr(c15)
    rsi_15m     = indicators.calc_rsi(closes_15)
    highs, lows = indicators.swing_levels(c15)

    try:
        ob = exchange.get_orderbook(symbol, limit=10)
    except RuntimeError as e:
        print(f"⚠️ Orderbook fetch failed: {e}. Defaulting to neutral bid ratio.")
        ob = {"b": [], "a": []}

    bid_vol   = sum(float(b[1]) for b in ob.get("b", []))
    ask_vol   = sum(float(a[1]) for a in ob.get("a", []))
    bid_ratio = bid_vol / (bid_vol + ask_vol) if (bid_vol + ask_vol) > 0 else 0.5

    # ── Unit sizing ───────────────────────────────────────────────────────────
    base_position_size_usd = order_size_usd * original_leverage
    if base_position_size_usd < 5.0:
        base_position_size_usd = 5.1
    unit_qty = exchange._round_qty(base_position_size_usd / entry_price, qty_step)
    if unit_qty < min_qty:
        unit_qty = min_qty

    total_active_qty   = exchange._round_qty(size, qty_step)
    active_units_count = max(1, math.floor(total_active_qty / unit_qty))

    print(f"   Unit sizing: ${order_size_usd} margin × {original_leverage}x = "
          f"${base_position_size_usd:.2f} → unit_qty={unit_qty} | Active layers: {active_units_count}")

    # ── BTC macro regime ────────────────────────────────────────────
    print("📡 Fetching BTC macro regime...")
    try:
        btc = get_btc_regime()
        print(f"   BTC regime: {btc['regime']} | ${btc['btc_price']:,.2f} | RSI 1h: {btc['rsi_1h']} | ADX 1h: {btc['adx_1h']}")
    except Exception as e:
        print(f"⚠️  BTC regime fetch failed ({e}). Using neutral fallback.")
        btc = {"regime": "UNKNOWN", "btc_price": 0, "rsi_1h": None, "adx_1h": "N/A",
               "ema20_1h": "N/A", "ema50_1h": "N/A", "ema20_4h": "N/A", "ema50_4h": "N/A"}

    # ── Trade-cycle ledger ────────────────────────────────────────────────────
    cycle = start_or_load_cycle(pm_state, symbol, side, entry_price,
                                original_leverage, margin)

    # ── Danger score (the risk spectrum) ──────────────────────────────────────
    danger_total, danger_band, danger_breakdown = compute_danger_score(
        pnl_pct, cycle, side, entry_price, mark_price, rsi_15m,
        atr_15m, size * mark_price, balance_info.get("total_wallet_balance"),
        btc.get("regime"),
    )
    print(f"   🌡️  DANGER {danger_total}/{DANGER_MAX} [{danger_breakdown}]")
    cycle_summary = _cycle_summary(cycle, danger_total, danger_band)

    # ── Reversal evidence gate (only this may justify CUT_LOSS) ───────────────
    reversal_level, reversal_detail = compute_reversal_evidence(
        cycle, side, entry_price, mark_price, atr_15m, rsi_15m, btc.get("regime"),
    )
    cut_loss_allowed = (reversal_level == "CONFIRMED")
    print(f"   🔁  REVERSAL EVIDENCE: {reversal_level} [{reversal_detail}]")

    # ── Consult Gemini grid engine ────────────────────────────────────────────
    decision  = consult_gemini_grid(
        symbol, side, total_active_qty, unit_qty, active_units_count,
        entry_price, mark_price, original_leverage, unrealized_pnl, pnl_pct,
        open_dca_orders, atr_15m, rsi_15m, highs, lows, bid_ratio,
        balance_info, order_size_usd, btc, cycle_summary,
        reversal_level, reversal_detail, cut_loss_allowed,
    )
    action    = decision.get("action", "HOLD")
    dca_zones = decision.get("dca_zones", [])
    tp_zones  = decision.get("tp_zones", [])
    reason    = decision.get("reason", "No structural adjustments required.")

    # ── Guardrails: no exit on noise, no SOFT_EXIT on a loser ─────────────────
    if action == "CUT_LOSS" and not cut_loss_allowed:
        print(f"   🛡️  CUT_LOSS rejected — reversal evidence {reversal_level} "
              f"(requires CONFIRMED). Holding instead.")
        action = "HOLD"
        reason = f"[downgraded CUT_LOSS → HOLD: {reversal_level} reversal evidence] " + reason
    elif action == "SOFT_EXIT" and pnl_pct <= 0:
        print(f"   🛡️  SOFT_EXIT rejected — position is not in profit ({pnl_pct:.2f}%).")
        action = "HOLD"
        reason = f"[downgraded SOFT_EXIT → HOLD: position at a loss] " + reason

    print(f"\n🧠 RISK SENTINEL VERDICT: [{action}]")
    print(f"   Reason: {reason}")
    print(f"   DCA zone anchors: {dca_zones}")
    print(f"   TP zone anchors:  {tp_zones}")

    # ── Execute risk actions ──────────────────────────────────────────────────
    if action in ("CRITICAL_EXIT", "SOFT_EXIT", "CUT_LOSS"):
        append_audit(pm_state, cycle, action, pnl_pct, mark_price, total_active_qty)
        save_pm_state(pm_state)
        execute_critical_exit(symbol, total_active_qty, side, position_idx, reason)
        return

    elif action == "REPLACE_GRID":
        open_dca_orders = execute_replace_grid(
            symbol, side, position_idx, open_dca_orders, dca_zones, tp_zones,
            order_size_usd, original_leverage, mark_price, atr_15m,
            min_qty, qty_step, tick_size,
        )

    append_audit(pm_state, cycle, action, pnl_pct, mark_price, total_active_qty)
    save_pm_state(pm_state)

    # ── 30-min TP recalibration ────────────────────────────────────────────────
    now_ts                = time.time()
    elapsed_since_tp      = now_ts - pm_state.get("last_tp_run", 0)
    position_notional_usd = total_active_qty * mark_price
    min_notional_for_tp   = TP_MIN_UNITS * order_size_usd * original_leverage

    tp_due     = elapsed_since_tp >= TP_RECALIBRATE_INTERVAL
    tp_size_ok = position_notional_usd >= min_notional_for_tp

    if tp_due and tp_size_ok:
        manage_tp_orders(
            symbol, side, position_idx, active_tp_orders, total_active_qty,
            unit_qty, active_units_count, entry_price, mark_price,
            original_leverage, unrealized_pnl, pnl_pct, atr_15m, rsi_15m,
            highs, lows, bid_ratio, order_size_usd, min_qty, qty_step, tick_size, btc,
        )
        pm_state["last_tp_run"] = now_ts
        save_pm_state(pm_state)
    elif not tp_due:
        remaining = int(TP_RECALIBRATE_INTERVAL - elapsed_since_tp)
        print(f"\n⏸️  TP recalibration not due yet ({remaining}s remaining).")
    elif not tp_size_ok:
        print(f"\n⏸️  TP recalibration skipped — position ({position_notional_usd:.2f} USDT) "
              f"below {TP_MIN_UNITS}× unit threshold ({min_notional_for_tp:.2f} USDT). "
              f"Embedded TP on entry order is sufficient.")


if __name__ == "__main__":
    execute_strategy()
