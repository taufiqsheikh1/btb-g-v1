"""
pnl.py — Fetch and display Closed PnL history from Bybit.
Retrieves the last 50 closed positions for linear (USDT) contracts.

Run standalone:
    python3 pnl.py
"""

import config
from pybit.unified_trading import HTTP
from datetime import datetime

def run():
    # Load credentials safely
    bybit_api_key = getattr(config, "BYBIT_API_KEY", getattr(config, "API_KEY", None))
    bybit_api_secret = getattr(config, "BYBIT_API_SECRET", getattr(config, "API_SECRET", None))

    if not bybit_api_key or not bybit_api_secret:
        print("❌ Bybit credentials missing in config.py.")
        return

    # Initialize the session just like in order.py and pm.py
    session = HTTP(testnet=False, api_key=bybit_api_key, api_secret=bybit_api_secret)

    print("\n📊 Fetching Closed PnL History (Linear/USDT) ...\n")
    
    try:
        # Fetch up to 50 recent closed positions
        response = session.get_closed_pnl(category="linear", limit=50)
        
        if response.get("retCode") != 0:
            print(f"❌ Bybit Error {response.get('retCode')}: {response.get('retMsg')}")
            return
        
        records = response.get("result", {}).get("list", [])
        
        if not records:
            print("  ℹ️ No closed PnL records found on this account.")
            return

        # Table Header
        print(f"{'─'*85}")
        print(f"  {'Time (Local)':<20} | {'Symbol':<12} | {'Side':<5} | {'Qty':<8} | {'Avg Entry':<10} | {'Closed PnL':>10}")
        print(f"{'─'*85}")

        total_pnl = 0.0

        for r in records:
            # Bybit returns timestamps in milliseconds
            updated_at = int(r.get("updatedTime", 0)) / 1000
            dt_str = datetime.fromtimestamp(updated_at).strftime('%Y-%m-%d %H:%M:%S')
            
            symbol = r.get("symbol", "N/A")
            # Bybit indicates the side of the closing order. 
            side = r.get("side", "N/A")
            qty = r.get("qty", "0")
            entry_price = float(r.get("avgEntryPrice", 0))
            
            # This PnL includes trading fees and funding fees
            pnl = float(r.get("closedPnl", 0))
            total_pnl += pnl
            
            # Format PnL for easy reading
            pnl_str = f"+{pnl:.4f}" if pnl > 0 else f"{pnl:.4f}"
            
            print(f"  {dt_str:<20} | {symbol:<12} | {side:<5} | {qty:<8} | {entry_price:<10.4f} | {pnl_str:>10}")

        # Table Footer
        print(f"{'─'*85}")
        print(f"  {'TOTAL REALIZED PnL (Last ' + str(len(records)) + ' closures):':<66} | {total_pnl:>10.4f} USDT")
        print(f"{'─'*85}\n")

    except Exception as e:
        print(f"❌ Failed to fetch PnL history: {e}")

if __name__ == "__main__":
    run()
