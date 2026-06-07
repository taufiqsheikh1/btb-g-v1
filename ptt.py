"""
stream_position.py — Live WebSocket position streamer for Bybit V5 with raw diagnostic logging.
This script utilizes Python's logging module to display connection handshakes, authentication,
and subscription packets so you can verify that the socket is active even when no trades are open.

Run standalone:
    python3 stream_position.py
"""

import time
import json
import logging
import os
import sys
from pybit.unified_trading import WebSocket
import config

# STEP 1: Enable verbose console logging to reveal the WebSocket's hidden operations
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("bybit_stream")

# Safely extract your live trade credentials from the centralized config
BYBIT_API_KEY = getattr(config, "BYBIT_API_KEY", getattr(config, "API_KEY", None))
BYBIT_API_SECRET = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))


def on_position_update(message):
    """
    Real-time callback triggered every single time a position update occurs on Bybit.
    This is the exact logical insertion point where we will hardcode the automated
    exit rules and target-profit calculations.
    """
    try:
        data_list = message.get("data", [])
        if not data_list:
            logger.info("ℹ️ Received empty position snapshot (No open positions).")
            return

        print("\n" + "=" * 50)
        print(f"🔔 LIVE WS POSITION UPDATE DETECTED at {time.strftime('%Y-%m-%d %H:%M:%S')}")
        print("=" * 50)

        for pos in data_list:
            symbol = pos.get("symbol")
            side = pos.get("side")
            size = float(pos.get("size", 0))
            entry_price = float(pos.get("entryPrice", 0))
            mark_price = float(pos.get("markPrice", 0))
            leverage = float(pos.get("leverage", 1))
            unrealized_pnl = float(pos.get("unrealisedPnl", 0))
            position_value = float(pos.get("positionValue", 0))

            if size == 0:
                print(f"🧹 Position for {symbol} has been fully CLOSED.")
                continue

            # Calculate true margin dynamically based on the state of the socket stream
            position_margin = position_value / leverage if leverage > 0 else 0.0
            
            # Compute current return on margin to target our 30-40% return objective
            return_on_margin = (unrealized_pnl / position_margin * 100) if position_margin > 0 else 0.0

            direction_label = "LONG 🟢" if side == "Buy" else "SHORT 🔴"
            pnl_marker = "🟢" if unrealized_pnl >= 0 else "🔴"

            print(f"  Symbol           : {symbol} ({direction_label})")
            print(f"  Active Leverage  : {int(leverage)}x")
            print(f"  Current Size     : {size} units (Value: ${round(position_value, 2)} USDT)")
            print(f"  Margin Utilized  : ${round(position_margin, 2)} USDT")
            print(f"  -------------------------------------------")
            print(f"  Entry Price      : {entry_price}")
            print(f"  Mark Price       : {mark_price}")
            print(f"  Unrealized PnL   : {pnl_marker} ${round(unrealized_pnl, 4)} USDT")
            print(f"  Return on Margin : {pnl_marker} {round(return_on_margin, 2)}%")
            print(f"  -------------------------------------------")
            print("  [System Monitor] State is nominal. Awaiting closing rule triggers...")

        print("=" * 50 + "\n")

    except Exception as e:
        logger.error(f"❌ Error processing incoming stream packet: {e}")


def main():
    if not BYBIT_API_KEY or not BYBIT_API_SECRET:
        logger.critical("❌ Critical Config Error: Bybit API credentials are missing in config.py.")
        sys.exit(1)

    logger.info("📡 Initializing private WebSocket stream to Bybit...")
    logger.info("⚡ Establishing continuous connection loop. Press Ctrl+C to exit.")

    try:
        # Create persistent private authenticated connection
        # pybit will automatically spin up background threads to handle connection,
        # authentication, and automatic heartbeat ping-pong frames.
        ws = WebSocket(
            testnet=False,
            channel_type="private",
            api_key=BYBIT_API_KEY,
            api_secret=BYBIT_API_SECRET
        )

        # Subscribe directly to the unified V5 position channel
        ws.position_stream(callback=on_position_update)

        # Keep the main execution process alive while the background socket thread listens for events
        while True:
            time.sleep(1)

    except KeyboardInterrupt:
        logger.info("\n🔌 Disconnecting active WebSocket stream cleanly. Goodbye!")
    except Exception as e:
        logger.critical(f"\n❌ Active connection failed or timed out: {e}")


if __name__ == "__main__":
    main()