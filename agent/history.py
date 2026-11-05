"""
history.py — on-demand exchange history for the position manager.

Read-only. The manager may call these when it wants to know how this coin,
this side, or recent trades actually behaved. Bybit limits closed-PnL
queries to 7-day windows, so longer ranges are stitched.
"""

import time

from core import exchange


def _pos_side(closing_side: str) -> str:
    return "Short" if closing_side == "Buy" else "Long"


def recent_trades(limit=10):
    rows = []
    cursor = None
    while len(rows) < limit:
        page, cursor = exchange.get_closed_pnl_page(limit=100, cursor=cursor)
        rows.extend(page)
        if not cursor:
            break
    out = []
    for r in rows[:limit]:
        out.append({
            "symbol": r.get("symbol"),
            "position_side": _pos_side(r.get("side", "")),
            "pnl": float(r.get("closedPnl") or 0),
            "entry": float(r.get("avgEntryPrice") or 0),
            "exit": float(r.get("avgExitPrice") or 0),
            "closed_ms": int(r.get("updatedTime") or 0),
        })
    return out


def symbol_history(symbol, days=14):
    now_ms = int(time.time() * 1000)
    start = now_ms - days * 86400 * 1000
    rows = []
    end = now_ms
    while end > start:
        win_start = max(start, end - 7 * 86400 * 1000 + 60_000)
        cursor = None
        while True:
            page, cursor = exchange.get_closed_pnl_page(limit=100, cursor=cursor)
            page = [p for p in page
                    if p.get("symbol") == symbol
                    and win_start <= int(p.get("updatedTime") or 0) <= end]
            rows.extend(page)
            if not cursor:
                break
        end = win_start - 60_000

    rows.sort(key=lambda r: int(r.get("updatedTime") or 0), reverse=True)
    wins = [float(r.get("closedPnl") or 0) for r in rows if float(r.get("closedPnl") or 0) > 0]
    losses = [float(r.get("closedPnl") or 0) for r in rows if float(r.get("closedPnl") or 0) <= 0]
    return {
        "symbol": symbol,
        "trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "total_pnl": round(sum(wins) + sum(losses), 4),
        "avg_win": round(sum(wins) / len(wins), 4) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 4) if losses else 0.0,
        "last": [
            {
                "position_side": _pos_side(r.get("side", "")),
                "pnl": round(float(r.get("closedPnl") or 0), 4),
                "minutes_ago": int((time.time() * 1000 - int(r.get("updatedTime") or 0)) / 60000),
            }
            for r in rows[:5]
        ],
    }


def post_exit(symbol, position_side, entry, exit_ms, hours=24):
    """What price did after an exit: further adverse vs a return to entry."""
    end = exit_ms + hours * 3600 * 1000
    try:
        candles = exchange.get_kline_range(symbol, "15", exit_ms, end, limit=200)
    except Exception as e:
        return {"error": str(e)}
    if not candles:
        return {"candles": 0}

    if position_side == "Long":
        tp = entry * 1.009
        mae = min((c["low"] - entry) / entry * 100 for c in candles)
        first = next((int((c["time"] - exit_ms) / 60000)
                      for c in candles if c["high"] >= tp), None)
        toward = max((c["high"] - entry) / entry * 100 for c in candles)
    else:
        tp = entry * 0.991
        mae = min((entry - c["high"]) / entry * 100 for c in candles)
        first = next((int((c["time"] - exit_ms) / 60000)
                      for c in candles if c["low"] <= tp), None)
        toward = max((entry - c["low"]) / entry * 100 for c in candles)

    return {
        "candles": len(candles),
        "minutes_to_0p9pct_target": first,
        "max_adverse_pct": round(mae, 2),
        "max_favourable_pct": round(toward, 2),
    }
