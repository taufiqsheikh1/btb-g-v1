"""
order.py — Entry order execution.

Reads gemini_decision.json, syncs leverage, calculates quantity,
and places the initial entry limit order via core/exchange.py.
Outputs last_order.json.

Run standalone:
    python3 -m flow.order
"""

import json
from datetime import datetime, timezone
import config
from core import exchange
from paths import GEMINI_DECISION, LAST_ORDER

def run(auto=False):
    """
    auto=False → interactive mode (manual confirmation prompt).
    auto=True  → looper/automated mode (skips confirmation, places immediately).
    """
    try:
        with open(GEMINI_DECISION) as f:
            decision = json.load(f)
    except FileNotFoundError:
        print("❌  gemini_decision.json not found. Run gemini_screen.py first.")
        return None

    if decision.get("verdict") == "SKIP":
        print(f"⛔  Last Gemini verdict was SKIP. Reason: {decision.get('reason')}")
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

    # Sync leverage on exchange
    exchange.set_leverage(symbol, leverage)

    # Fetch instrument filters
    print(f"\n⚙️   Fetching instrument info for {symbol} …")
    try:
        filters  = exchange.get_instrument_info(symbol)
        min_qty  = filters["min_qty"]
        qty_step = filters["qty_step"]
        print(f"    min_qty={min_qty} | qty_step={qty_step}")
    except Exception as e:
        print(f"❌  Failed to get instrument info: {e}")
        return None

    # Calculate quantity
    qty = exchange.calc_qty(entry, leverage, order_size_usd, min_qty, qty_step)

    # Detect position mode (Hedge vs One-Way)
    position_idx = exchange.detect_position_mode(symbol, direction)

    print(f"\n📋  Order Summary")
    print(f"{'─'*40}")
    print(f"  Symbol    : {symbol}")
    print(f"  Direction : {direction}")
    print(f"  Entry     : {entry}")
    print(f"  TP Target : {tp}  [{exchange.TP_ORDER_TYPE} order]")
    print(f"  Stop Loss : NONE (managed externally)")
    print(f"  Leverage  : {leverage}x")
    print(f"  Qty       : {qty}  (position value ~${round(qty * entry, 2)})")
    print(f"{'─'*40}")

    if auto:
        print("\n  🤖  Auto mode — skipping confirmation prompt.")
    else:
        confirm = input("\n  Confirm order? (y/n): ").strip().lower()
        if confirm != "y":
            print("  ❌  Order cancelled.")
            return None

    # Cancel open orders on other coins before entering
    exchange.cancel_other_coin_orders(symbol)

    print(f"\n📤  Placing entry order …")
    try:
        result = exchange.place_entry_order(symbol, direction, entry, tp, qty, qty_step, position_idx)
    except Exception as e:
        print(f"❌  Bybit API Order Placement Rejected: {e}")
        return None

    if result.get("retCode") == 0:
        order_id = result["result"]["orderId"]
        print(f"\n✅  Order placed!")
        print(f"    Order ID : {order_id}")

        last_order = {
            "timestamp":      datetime.now(timezone.utc).isoformat(),
            "order_id":       order_id,
            "symbol":         symbol,
            "direction":      direction,
            "entry":          entry,
            "sl":             0.0,
            "tp":             tp,
            "qty":            str(qty),
            "leverage":       leverage,
            "order_size_usd": order_size_usd,
            "status":         "open",
        }
        with open(LAST_ORDER, "w") as f:
            json.dump(last_order, f, indent=2)

        print(f"💾  Saved order receipt to last_order.json\n")
        return last_order
    else:
        print(f"❌  Order failed. Bybit Error Code: {result.get('retCode')} - {result.get('retMsg')}")
        return None


if __name__ == "__main__":
    run(auto=False)
