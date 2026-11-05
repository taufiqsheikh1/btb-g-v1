#!/usr/bin/env python3
"""
btb.py — the position manager's hands.

Small, validated commands the dsh agent calls while managing one position.
Every order is checked here (side, tick, quantity, $5.10 floor, profitable
target side, ladder budget) and carries a retry-safe orderLinkId.

Commands:
  look
  add    --price P --tp T [--qty Q]
  target --price P --qty Q [--order-id ID]
  cancel --order-id ID
  trim   --qty Q
  leave
  note   --text "..."
  wake   --minutes N
  history --symbol S [--days N]
  status
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime, timezone

import config
from core import exchange, indicators
from core.screener import get_btc_regime
from paths import LAST_ORDER, AGENT_NOTES, AGENT_ARCHIVE
import agent.anchor as anchor_mod

DRY = bool(getattr(config, "AGENT_DRY_RUN", True))
MIN_ORDER_USD = 5.1
MIN_TP_ATR = 0.3
MIN_ADD_ATR = 0.25
MAX_BUDGET_PCT = float(getattr(config, "AGENT_MAX_ADD_BUDGET_PCT", 15.0))


# ── helpers ──────────────────────────────────────────────────────────────────

def _json(payload):
    print(json.dumps(payload, indent=2, default=str))


def _position():
    positions = exchange.get_positions()
    return positions[0] if positions else None


def _require_position():
    p = _position()
    if not p:
        _json({"error": "no open position"})
        sys.exit(1)
    return p


def _anchor_for(p):
    a = anchor_mod.load()
    if not a or a.get("symbol") != p.get("symbol") or a.get("side") != p.get("side"):
        _json({"error": "no anchor for this position"})
        sys.exit(1)
    return a


def _unit():
    """Margin per layer and leverage from the trade receipt, with fallbacks."""
    margin = None
    lev = None
    try:
        with open(LAST_ORDER) as f:
            d = json.load(f)
        margin = float(d.get("order_size_usd") or 0) or None
        lev = int(float(d.get("leverage") or 0)) or None
    except Exception:
        pass
    if not margin:
        margin = round(float(getattr(config, "ORDER_SIZE_PCT", 0.25)) / 100 * 100, 4)
    if not lev:
        lev = int(getattr(config, "LEVERAGE", 10))
    return margin, lev


def _notional_target(margin, lev):
    return max(MIN_ORDER_USD, margin * lev)


def _qty_for(price, margin, lev, min_qty, qty_step):
    raw = _notional_target(margin, lev) / price
    qty = exchange._round_qty(raw, qty_step)
    if qty < min_qty:
        qty = min_qty
    if qty * price < 5.0:
        decimals = len(str(qty_step).rstrip("0").split(".")[-1]) if qty_step < 1 else 0
        steps = math.ceil((MIN_ORDER_USD / price) / qty_step)
        qty = round(steps * qty_step, decimals)
        if qty < min_qty:
            qty = min_qty
    return qty


def _pending_notional(p):
    """Notional already queued as extra layers (the base position excluded)."""
    total = 0.0
    try:
        dcas, _ = exchange.get_open_orders(p["symbol"])
        for o in dcas:
            if o.get("side") == p.get("side"):
                total += float(o.get("qty", 0)) * float(o.get("price", 0))
    except Exception:
        pass
    return total


def _budget_cap_usd(wallet):
    """Ladder budget: a share of equity, but never less than three units —
    the exchange minimum dominates on small accounts."""
    margin, lev = _unit()
    return max(MAX_BUDGET_PCT / 100 * wallet, 3 * max(MIN_ORDER_USD, margin * lev))


def _dry_record(a, desc):
    a.setdefault("dry_actions", []).append({
        "at": datetime.now(timezone.utc).isoformat(),
        "wake": a.get("wake"),
        "action": desc,
    })
    anchor_mod.save(a)


def _ok(result, what, a, desc):
    if DRY:
        _dry_record(a, desc)
        print(f"DRY: {desc}")
        return True
    if result.get("retCode") == 0:
        anchor_mod.note(f"{what}: {desc} (order {result.get('result', {}).get('orderId', '?')})")
        print(f"OK: {desc}")
        return True
    print(f"REJECTED: {result.get('retMsg')} (code {result.get('retCode')})", file=sys.stderr)
    return False


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_look(_args):
    p = _require_position()
    symbol = p["symbol"]
    entry = float(p.get("avgPrice") or 0)
    mark = float(p.get("markPrice") or 0)
    size = float(p.get("size") or 0)
    lev = float(p.get("leverage") or 0)
    upnl = float(p.get("unrealisedPnl") or p.get("unrealizedPnl") or 0)
    margin = (size * entry) / lev if lev else 0
    a = anchor_mod.load() or {}
    wallet = exchange.get_wallet_balance_usdt()

    c15 = exchange.get_klines(symbol, "15", limit=60)
    c1h = exchange.get_klines(symbol, "60", limit=60)
    c4h = exchange.get_klines(symbol, "240", limit=60)
    atr = indicators.calc_atr(c15)
    rsi15 = indicators.calc_rsi([c["close"] for c in c15])
    rsi1h = indicators.calc_rsi([c["close"] for c in c1h])
    ema20_1h = indicators.calc_ema([c["close"] for c in c1h], 20)
    ema50_1h = indicators.calc_ema([c["close"] for c in c1h], 50)
    ema20_4h = indicators.calc_ema([c["close"] for c in c4h], 20)
    ema50_4h = indicators.calc_ema([c["close"] for c in c4h], 50)
    ob = exchange.get_orderbook(symbol, limit=10)
    bidv = sum(float(b[1]) for b in ob.get("b", []))
    askv = sum(float(a2[1]) for a2 in ob.get("a", []))
    try:
        btc = get_btc_regime()
    except Exception:
        btc = {"regime": "UNKNOWN"}

    dcas, tps = exchange.get_open_orders(symbol)
    ladder = []
    for o in dcas:
        if o.get("side") == p.get("side"):
            ladder.append({
                "kind": "buy", "order_id": o.get("orderId"),
                "price": float(o.get("price") or 0),
                "qty": float(o.get("qty") or 0),
                "tp": float(o.get("takeProfit") or 0) or None,
            })
    targets = [{
        "order_id": o.get("orderId"),
        "price": float(o.get("price") or 0),
        "qty": float(o.get("qty") or 0),
    } for o in tps if o.get("side") != p.get("side")]

    notes_tail = ""
    try:
        with open(AGENT_NOTES) as f:
            notes_tail = f.read()[-2000:]
    except FileNotFoundError:
        pass

    _json({
        "wake": a.get("wake"),
        "intent": a.get("intent", ""),
        "dry_run": DRY,
        "position": {
            "symbol": symbol, "side": p.get("side"), "size": size,
            "entry": entry, "mark": mark, "leverage": lev,
            "upnl": round(upnl, 4),
            "pnl_pct_on_margin": round(upnl / margin * 100, 2) if margin else 0,
            "liq": float(p.get("liqPrice") or 0) or None,
            "age_minutes": int((time.time() - float(a.get("opened_at") or time.time())) / 60),
        },
        "account": wallet,
        "ladder": {"pending": ladder, "targets": targets},
        "market": {
            "atr_15m": atr, "atr_pct": round(atr / mark * 100, 3) if mark else None,
            "rsi_15m": rsi15, "rsi_1h": rsi1h,
            "ema20_1h": ema20_1h, "ema50_1h": ema50_1h,
            "ema20_4h": ema20_4h, "ema50_4h": ema50_4h,
            "trend_1h": ("up" if ema20_1h and ema50_1h and ema20_1h > ema50_1h else "down"),
            "trend_4h": ("up" if ema20_4h and ema50_4h and ema20_4h > ema50_4h else "down"),
            "btc_regime": btc.get("regime"),
            "funding": exchange.get_ticker(symbol).get("fundingRate"),
            "bid_ratio": round(bidv / (bidv + askv), 3) if (bidv + askv) else None,
        },
        "budget": {
            "pending_usd": round(_pending_notional(p), 2),
            "cap_usd": round(_budget_cap_usd(wallet["total_wallet_balance"]), 2),
        },
        "notes_tail": notes_tail,
        "dry_actions": a.get("dry_actions", [])[-8:],
    })


def cmd_add(args):
    p = _require_position()
    a = _anchor_for(p)
    symbol = p["symbol"]
    side = p["side"]
    mark = float(p.get("markPrice") or 0)
    entry = float(p.get("avgPrice") or 0)
    f = exchange.get_instrument_info(symbol)
    min_qty, qty_step, tick = f["min_qty"], f["qty_step"], f["tick_size"]
    atr = indicators.calc_atr(exchange.get_klines(symbol, "15", limit=60))
    price = exchange._round_price(float(args.price), tick)
    tp = exchange._round_price(float(args.tp), tick)

    if side == "Buy":
        if price >= mark:
            _json({"error": f"buy layer {price} must be below mark {mark}"}); sys.exit(1)
        if mark - price < atr * MIN_ADD_ATR:
            _json({"error": f"too close to mark (< {MIN_ADD_ATR} ATR)"}); sys.exit(1)
        if tp <= price or tp < price + atr * MIN_TP_ATR:
            _json({"error": "target must be above the layer and >= 0.3 ATR away"}); sys.exit(1)
    else:
        if price <= mark:
            _json({"error": f"sell layer {price} must be above mark {mark}"}); sys.exit(1)
        if price - mark < atr * MIN_ADD_ATR:
            _json({"error": f"too close to mark (< {MIN_ADD_ATR} ATR)"}); sys.exit(1)
        if tp >= price or tp > price - atr * MIN_TP_ATR:
            _json({"error": "target must be below the layer and >= 0.3 ATR away"}); sys.exit(1)

    margin, lev = _unit()
    floor_qty = _qty_for(price, margin, lev, min_qty, qty_step)
    qty = max(float(args.qty), floor_qty) if args.qty else floor_qty
    qty = exchange._round_qty(qty, qty_step)
    if qty * price < 5.0:
        floor_qty = _qty_for(price, margin, lev, min_qty, qty_step)
        qty = max(qty, floor_qty)

    wallet = exchange.get_wallet_balance_usdt()["total_wallet_balance"]
    used = _pending_notional(p)
    cap = _budget_cap_usd(wallet)
    if used + qty * price > cap:
        _json({"error": f"ladder budget {used + qty * price:.2f} > cap {cap:.2f} USDT"}); sys.exit(1)

    link = anchor_mod.next_link_id(a, "a")
    desc = f"add {qty} {side} @ {price} tp {tp}"
    if DRY:
        _dry_record(a, desc)
        _json({"dry": True, "action": desc}); return
    r = exchange.place_dca_order(symbol, side, int(p.get("positionIdx", 0)),
                                 price, tp, qty, qty_step, link_id=link)
    if _ok(r, "ADD", a, desc):
        a.setdefault("orders", []).append({
            "kind": "layer", "order_id": r.get("result", {}).get("orderId"),
            "price": price, "qty": qty, "tp": tp})
        anchor_mod.save(a)


def cmd_target(args):
    p = _require_position()
    a = _anchor_for(p)
    symbol = p["symbol"]
    side = p["side"]
    mark = float(p.get("markPrice") or 0)
    f = exchange.get_instrument_info(symbol)
    tick, qty_step = f["tick_size"], f["qty_step"]
    atr = indicators.calc_atr(exchange.get_klines(symbol, "15", limit=60))
    price = exchange._round_price(float(args.price), tick)
    qty = exchange._round_qty(float(args.qty), qty_step)
    close_side = "Sell" if side == "Buy" else "Buy"

    # A target only has to be better than the current price — that covers both
    # profit targets and soft exits taken at a small loss.
    buf = max(atr * 0.15, tick)
    if side == "Buy" and price < mark + buf:
        _json({"error": f"target must be >= {buf:.6g} above mark {mark}"}); sys.exit(1)
    if side == "Sell" and price > mark - buf:
        _json({"error": f"target must be <= {buf:.6g} below mark {mark}"}); sys.exit(1)

    desc = f"target {qty} @ {price}" + (f" (move {args.order_id})" if args.order_id else "")
    if DRY:
        _dry_record(a, desc)
        _json({"dry": True, "action": desc}); return
    if args.order_id:
        try:
            exchange.cancel_order(symbol, args.order_id)
        except Exception as e:
            print(f"move: cancel failed ({e}); placing new anyway", file=sys.stderr)
    r = exchange.place_tp_order(symbol, close_side, int(p.get("positionIdx", 0)),
                                price, qty, qty_step, link_id=anchor_mod.next_link_id(a, "t"))
    _ok(r, "TARGET", a, desc)


def cmd_cancel(args):
    p = _require_position()
    a = _anchor_for(p)
    desc = f"cancel {args.order_id}"
    if DRY:
        _dry_record(a, desc); _json({"dry": True, "action": desc}); return
    exchange.cancel_order(p["symbol"], args.order_id)
    anchor_mod.note(desc)
    print(f"OK: {desc}")


def cmd_trim(args):
    p = _require_position()
    a = _anchor_for(p)
    side = p["side"]
    f = exchange.get_instrument_info(p["symbol"])
    qty = min(exchange._round_qty(float(args.qty), f["qty_step"]), float(p["size"]))
    close_side = "Sell" if side == "Buy" else "Buy"
    desc = f"trim {qty}"
    if DRY:
        _dry_record(a, desc); _json({"dry": True, "action": desc}); return
    r = exchange.place_market_close(p["symbol"], close_side, int(p.get("positionIdx", 0)),
                                    qty, link_id=anchor_mod.next_link_id(a, "x"))
    _ok(r, "TRIM", a, desc)


def cmd_leave(_args):
    p = _require_position()
    a = _anchor_for(p)
    side = p["side"]
    close_side = "Sell" if side == "Buy" else "Buy"
    desc = "LEAVE at market"
    if DRY:
        _dry_record(a, desc); _json({"dry": True, "action": desc}); return
    exchange.cancel_all_orders(p["symbol"])
    r = exchange.place_market_close(p["symbol"], close_side, int(p.get("positionIdx", 0)),
                                    float(p["size"]), link_id=anchor_mod.next_link_id(a, "z"))
    _ok(r, "LEAVE", a, desc)


def cmd_note(args):
    anchor_mod.note(args.text)
    print("OK: note")


def cmd_wake(args):
    a = anchor_mod.load()
    if not a:
        _json({"error": "no anchor"}); sys.exit(1)
    minutes = anchor_mod.clamp_wake(
        args.minutes,
        int(getattr(config, "AGENT_WAKE_MIN", 5)),
        int(getattr(config, "AGENT_WAKE_MAX", 60)),
    )
    a["next_wake"] = time.time() + minutes * 60
    a["intent"] = args.intent or a.get("intent", "")
    anchor_mod.save(a)
    print(f"OK: next wake in {minutes}m")


def cmd_history(args):
    from agent import history
    out = {"symbol": args.symbol, "recent": history.symbol_history(args.symbol, days=args.days)}
    _json(out)


def cmd_status(_args):
    _json({"dry_run": DRY, "anchor": anchor_mod.load()})


def main():
    ap = argparse.ArgumentParser(prog="btb")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("look")
    sub.add_parser("status")
    sub.add_parser("leave")

    a = sub.add_parser("add"); a.add_argument("--price", required=True); a.add_argument("--tp", required=True); a.add_argument("--qty")
    a = sub.add_parser("target"); a.add_argument("--price", required=True); a.add_argument("--qty", required=True); a.add_argument("--order-id")
    a = sub.add_parser("cancel"); a.add_argument("--order-id", required=True)
    a = sub.add_parser("trim"); a.add_argument("--qty", required=True)
    a = sub.add_parser("note"); a.add_argument("--text", required=True)
    a = sub.add_parser("wake"); a.add_argument("--minutes", required=True); a.add_argument("--intent")
    a = sub.add_parser("history"); a.add_argument("--symbol", required=True); a.add_argument("--days", type=int, default=14)

    args = ap.parse_args()
    {
        "look": cmd_look, "status": cmd_status, "leave": cmd_leave,
        "add": cmd_add, "target": cmd_target, "cancel": cmd_cancel,
        "trim": cmd_trim, "note": cmd_note, "wake": cmd_wake, "history": cmd_history,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
