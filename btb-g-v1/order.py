"""
order.py — Places order based on gemini_decision.json
Enforces the dynamic leverage set by Gemini before entering orders.
Calculates quantity and handles the 5 USDT minimum order value limit of Bybit.
Places limit orders without Stop Losses (No-SL strategy).
Outputs last_order.json

Run standalone:
    python3 order.py
"""

import json
import math
from datetime import datetime, timezone
from pybit.unified_trading import HTTP
import config

ORDER_SIZE_USD = getattr(config, "ORDER_SIZE_USD", 1)


def get_instrument_info(symbol, session):
    r = session.get_instruments_info(category="linear", symbol=symbol)
    info = r["result"]["list"][0]
    lot  = info["lotSizeFilter"]
    min_qty  = float(lot["minOrderQty"])
    qty_step = float(lot["qtyStep"])
    return min_qty, qty_step


def round_step(value, step):
    """Round value DOWN to nearest step."""
    factor = 1 / step
    return math.floor(value * factor) / factor


def format_qty(qty, qty_step):
    """Format qty with correct decimal places based on step size."""
    if qty_step >= 1:
        return str(int(qty))
    decimals = len(str(qty_step).rstrip("0").split(".")[-1])
    return f"{qty:.{decimals}f}"


def calc_qty(entry_price, leverage, order_size_usd, min_qty, qty_step):
    # Calculate desired position value (margin * leverage)
    position_size = order_size_usd * leverage
    
    # SAFEGUARD: Bybit requires linear contracts to have a minimum value of 5 USDT.
    # If the configured position value is under 5.0 USDT, scale it up to 5.1 USDT to prevent API errors.
    if position_size < 5.0:
        print(f"    ⚠️  Position value (${round(position_size, 2)}) is below Bybit's 5 USDT minimum limit.")
        print("    ⚡  Auto-scaling position value to 5.1 USDT to ensure successful execution.")
        position_size = 5.1

    raw_qty = position_size / entry_price
    qty = round_step(raw_qty, qty_step)
    if qty < min_qty:
        qty = min_qty
    return qty


def set_bybit_leverage(symbol, leverage, session):
    """
    Sets the leverage state on Bybit for the specific symbol.
    Handles 'leverage not modified' (retCode 110043) gracefully.
    """
    print(f"⚙️   Syncing exchange leverage to {leverage}x for {symbol} ...")
    try:
        session.set_leverage(
            category="linear",
            symbol=symbol,
            buyLeverage=str(leverage),
            sellLeverage=str(leverage)
        )
        print("    ✅ Exchange leverage synchronized successfully.")
    except Exception as e:
        if "110043" in str(e) or "leverage not modified" in str(e).lower():
            print("    ℹ️  Exchange leverage is already configured correctly.")
        else:
            print(f"    ⚠️  Leverage sync update warning: {e}")


def cancel_other_coin_orders(symbol, session):
    """
    Checks all open orders across all linear symbols.
    - If open orders exist on coins OTHER than `symbol`, cancels them all.
    - If open orders exist on the same `symbol`, leaves them untouched.
    """
    print(f"\n🔍  Checking for open orders on other coins …")
    try:
        response = session.get_open_orders(category="linear", settleCoin="USDT")
        all_orders = response.get("result", {}).get("list", [])
    except Exception as e:
        print(f"    ⚠️  Could not fetch open orders: {e}")
        return

    # Split orders into same-coin and other-coin buckets
    other_orders = [o for o in all_orders if o.get("symbol") != symbol]
    same_orders  = [o for o in all_orders if o.get("symbol") == symbol]

    if same_orders:
        print(f"    ℹ️  {len(same_orders)} existing order(s) found on {symbol} — keeping them.")

    if not other_orders:
        print(f"    ✅  No open orders found on other coins. Proceeding.")
        return

    # Group by symbol for clean logging
    other_symbols = sorted(set(o["symbol"] for o in other_orders))
    print(f"    ⚠️  Found open orders on other coin(s): {', '.join(other_symbols)}")
    print(f"    🧹  Cancelling {len(other_orders)} order(s) on other coins …")

    cancelled, failed = 0, 0
    for order in other_orders:
        other_symbol = order["symbol"]
        order_id     = order["orderId"]
        try:
            session.cancel_order(
                category="linear",
                symbol=other_symbol,
                orderId=order_id,
            )
            print(f"       ✅  Cancelled order {order_id} on {other_symbol}")
            cancelled += 1
        except Exception as e:
            print(f"       ❌  Failed to cancel order {order_id} on {other_symbol}: {e}")
            failed += 1

    print(f"    🏁  Cleanup complete — {cancelled} cancelled, {failed} failed.")


def run(auto=False):
    """
    auto=False  → interactive mode (manual confirmation prompt, default behaviour).
    auto=True   → looper/automated mode (skips confirmation prompt, places immediately).
    """
    try:
        with open("gemini_decision.json") as f:
            decision = json.load(f)
    except FileNotFoundError:
        print("❌  gemini_decision.json not found. Run gemini_screen.py first.")
        return None

    if decision.get("verdict") == "SKIP":
        print(f"⛔  Last Gemini verdict was SKIP. Reason: {decision.get('reason')}")
        return None

    symbol    = decision["symbol"]
    direction = decision["direction"]
    entry     = float(decision["entry"])
    tp        = float(decision["tp"])
    leverage  = int(decision.get("leverage", 10))  # Read dynamic leverage from Gemini decision

    # Safely extract API key configurations
    bybit_api_key = getattr(config, "BYBIT_API_KEY", getattr(config, "API_KEY", None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))

    if not bybit_api_key or not bybit_api_secret:
        print("❌  Bybit API keys missing in config.py (verify BYBIT_API_KEY and BYBIT_API_SECRET are present)")
        return None

    session = HTTP(
        testnet=False,
        api_key=bybit_api_key,
        api_secret=bybit_api_secret,
    )

    # STEP 1: Sync the dynamically chosen leverage state with Bybit before calculating order size
    set_bybit_leverage(symbol, leverage, session)

    print(f"\n⚙️   Fetching instrument info for {symbol} …")
    try:
        min_qty, qty_step = get_instrument_info(symbol, session)
        print(f"    min_qty={min_qty} | qty_step={qty_step}")
    except Exception as e:
        print(f"❌  Failed to get instrument info: {e}")
        return None

    qty = calc_qty(entry, leverage, ORDER_SIZE_USD, min_qty, qty_step)
    qty_str = format_qty(qty, qty_step)

    side = "Buy" if direction == "LONG" else "Sell"

    # Determine position mode (Hedge Mode vs One-Way Mode) dynamically
    position_idx = 0
    try:
        pos_info = session.get_positions(category="linear", symbol=symbol)
        pos_list = pos_info.get("result", {}).get("list", [])
        # In Hedge Mode, Bybit returns 2 positions for the symbol (one Buy, one Sell)
        if len(pos_list) > 1:
            position_idx = 1 if direction == "LONG" else 2
            print(f"    ℹ️  Hedge Mode detected. Using positionIdx={position_idx}")
        else:
            position_idx = 0
            print(f"    ℹ️  One-Way Mode detected. Using positionIdx=0")
    except Exception as e:
        # Fallback to hedge mode assumption if query fails
        position_idx = 1 if direction == "LONG" else 2
        print(f"    ⚠️  Failed to query position mode: {e}. Defaulting to Hedge Mode idx={position_idx}")

    print(f"\n📋  Order Summary (High-Frequency Scalper Mode)")
    print(f"{'─'*40}")
    print(f"  Symbol    : {symbol}")
    print(f"  Direction : {direction} ({side})")
    print(f"  Entry     : {entry}")
    print(f"  TP Target : {tp}")
    print(f"  Stop Loss : NONE (Managed externally)")
    print(f"  Leverage  : {leverage}x (Dynamic Setup)")
    print(f"  Qty       : {qty_str} (position value ~${round(qty * entry, 2)})")
    print(f"{'─'*40}")

    if auto:
        print("\n  🤖  Auto mode — skipping confirmation prompt.")
    else:
        confirm = input("\n  Confirm order? (y/n): ").strip().lower()
        if confirm != "y":
            print("  ❌  Order cancelled.")
            return None

    # Cancel any open orders on OTHER coins before placing this order.
    # Orders on the same coin (symbol) are intentionally left untouched.
    cancel_other_coin_orders(symbol, session)

    print(f"\n📤  Placing order …")
    try:
        # Note: stopLoss is omitted to comply with the No-SL strategy parameters.
        result = session.place_order(
            category="linear",
            symbol=symbol,
            side=side,
            orderType="Limit",
            qty=qty_str,
            price=str(entry),
            timeInForce="GTC",
            positionIdx=position_idx,
            takeProfit=str(tp),
            tpTriggerBy="MarkPrice",
        )
    except Exception as e:
        print(f"❌  Bybit API Order Placement Rejected: {e}")
        return None

    if result.get("retCode") == 0:
        order_id = result["result"]["orderId"]
        print(f"\n✅  Order placed!")
        print(f"    Order ID : {order_id}")

        last_order = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "order_id":  order_id,
            "symbol":    symbol,
            "direction": direction,
            "entry":     entry,
            "sl":        0.0,
            "tp":        tp,
            "qty":       qty_str,
            "leverage":  leverage,
            "status":    "open",
        }

        with open("last_order.json", "w") as f:
            json.dump(last_order, f, indent=2)

        print(f"💾  Saved order receipt to last_order.json\n")
        return last_order
    else:
        print(f"❌  Order failed. Bybit Error Code: {result.get('retCode')} - {result.get('retMsg')}")
        return None


if __name__ == "__main__":
    run(auto=False)  # Interactive / manual mode when run directly
