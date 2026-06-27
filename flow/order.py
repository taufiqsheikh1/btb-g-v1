"""
order.py — Entry order execution.

Reads decision.json, records cycle_start_balance, syncs leverage,
sizes quantity, and places the initial entry limit order with a
partial TP attached. Writes last_order.json.

Reuses the instrument info the selector already fetched (carried in
decision.json) instead of calling get_instrument_info again — falls
back to a fresh fetch if it's missing (e.g. decision.json from an
older selector run).

Run standalone:
    python3 -m flow.order
"""

import json
from datetime import datetime, timezone
import config
from core import exchange
from paths import DECISION, LAST_ORDER


def run(auto=False):
    """
    auto=False → interactive: shows summary and waits for confirmation.
    auto=True  → looper mode: places immediately, no prompt.
    """
    try:
        with open(DECISION) as f:
            decision = json.load(f)
    except FileNotFoundError:
        print("❌  decision.json not found. Run selector.py first.")
        return None

    if decision.get("verdict") == "SKIP":
        print(f"⛔  Selector verdict was SKIP. Reason: {decision.get('reason')}")
        return None

    symbol         = decision["symbol"]
    direction      = decision["direction"]
    entry          = float(decision["entry"])
    tp             = float(decision["tp"])
    leverage       = int(decision.get("leverage", 10))
    order_size_usd = float(decision.get("margin_size_usd", 1.0))

    if not getattr(config, "BYBIT_API_KEY", None) or not getattr(config, "BYBIT_API_SECRET", None):
        print("❌  Bybit API keys missing in config.py.")
        return None

    # ── Snapshot wallet balance before the order (cycle reference point) ──────
    print(f"\n💰  Snapshotting wallet balance before entry …")
    try:
        balance_info       = exchange.get_wallet_balance_usdt()
        cycle_start_balance = balance_info["total_wallet_balance"]
        print(f"    Cycle start balance: ${cycle_start_balance}")
    except Exception as e:
        print(f"    ⚠️  Balance snapshot failed: {e}. Proceeding without cycle stop guard.")
        cycle_start_balance = 0.0

    # ── Sync leverage ─────────────────────────────────────────────────────────
    exchange.set_leverage(symbol, leverage)

    # ── Instrument filters ────────────────────────────────────────────────────
    # Reuse the instrument info the selector already fetched (carried forward
    # in decision.json) instead of calling the exchange again for the same data.
    instrument_info = decision.get("instrument_info")
    if instrument_info:
        min_qty  = instrument_info["min_qty"]
        qty_step = instrument_info["qty_step"]
        print(f"\n⚙️   Instrument info for {symbol} (reused from selector): "
              f"min_qty={min_qty}  qty_step={qty_step}")
    else:
        print(f"\n⚙️   Fetching instrument info for {symbol} …")
        try:
            filters  = exchange.get_instrument_info(symbol)
            min_qty  = filters["min_qty"]
            qty_step = filters["qty_step"]
            print(f"    min_qty={min_qty}  qty_step={qty_step}")
        except Exception as e:
            print(f"❌  Instrument info failed: {e}")
            return None

    # ── Quantity ──────────────────────────────────────────────────────────────
    qty          = exchange.calc_qty(entry, leverage, order_size_usd, min_qty, qty_step)
    position_idx = exchange.detect_position_mode(symbol, direction)

    # ── Summary ───────────────────────────────────────────────────────────────
    raw_tp   = decision.get("raw_tp", tp)
    pullback = decision.get("tp_pullback_pct", 0)
    rom_pct  = decision.get("rom_pct", "?")

    print(f"\n{'─'*46}")
    print(f"  Order summary")
    print(f"{'─'*46}")
    print(f"  Symbol    : {symbol}")
    print(f"  Direction : {direction}")
    print(f"  Entry     : {entry}")
    print(f"  Raw TP    : {raw_tp}")
    print(f"  Safe TP   : {tp}  ({pullback}% pullback)")
    print(f"  RoM       : {rom_pct}%")
    print(f"  Leverage  : {leverage}×")
    print(f"  Qty       : {qty}  (~${round(qty * entry, 2)} notional)")
    print(f"  TP type   : {exchange.TP_ORDER_TYPE}")
    print(f"  Stop loss : NONE (DCA rescue grid via pm.py)")
    print(f"{'─'*46}")

    if not auto:
        confirm = input("\n  Confirm order? (y/n): ").strip().lower()
        if confirm != "y":
            print("  ❌  Order cancelled.")
            return None
    else:
        print("\n  🤖  Auto mode — placing immediately.")

    # ── Cancel stale orders on other coins ───────────────────────────────────
    exchange.cancel_other_coin_orders(symbol)

    # ── Place entry order ─────────────────────────────────────────────────────
    print(f"\n📤  Placing entry limit order …")
    try:
        result = exchange.place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx)
    except Exception as e:
        print(f"❌  Order placement rejected: {e}")
        return None

    if result.get("retCode") != 0:
        print(f"❌  Bybit error {result.get('retCode')}: {result.get('retMsg')}")
        return None

    order_id = result["result"]["orderId"]
    print(f"\n✅  Order placed — ID: {order_id}")

    # ── Write last_order.json (pm.py reads this) ──────────────────────────────
    last_order = {
        "timestamp":           datetime.now(timezone.utc).isoformat(),
        "order_id":            order_id,
        "symbol":              symbol,
        "direction":           direction,
        "entry":               entry,
        "tp":                  tp,
        "raw_tp":              raw_tp,
        "sl":                  0.0,
        "qty":                 str(qty),
        "leverage":            leverage,
        "order_size_usd":      order_size_usd,
        "cycle_start_balance": cycle_start_balance,
        "status":              "open",
    }
    with open(LAST_ORDER, "w") as f:
        json.dump(last_order, f, indent=2)

    print(f"💾  Saved → logs/last_order.json\n")
    return last_order


if __name__ == "__main__":
    run(auto=False)
