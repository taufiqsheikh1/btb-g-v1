"""
main.py — Interactive CLI

Options:
  1. Run pipeline once (auto)  — screener → selector → order
  2. Start looper              — autonomous mode
  3. View PnL history          — fetch and display closed trades
  4. Exit

Run:
    python3 main.py
"""

import traceback
import os
import sys

# Allow importing from scripts/ without __init__.py
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))

from core import screener
from flow import selector, order, pnl
import summary
import looper


def run_pipeline_once():
    print("\n  🚀  Running pipeline (once) …\n")

    print("[1/3] 🔍  Screener …")
    try:
        result = screener.run()
        if not result:
            print("  ⛔  Screener returned no candidates.")
            return
        print(f"  ✅  {len(result)} candidate(s) found.")
    except Exception as e:
        print(f"  ❌  Screener failed: {e}")
        traceback.print_exc()
        return

    print("\n[2/3] 📐  Selector …")
    try:
        decision = selector.run()
        if not decision:
            print("  ⛔  No trade selected.")
            return
        print(f"  ✅  {decision['symbol']} {decision['direction']} "
              f"RoM:{decision.get('rom_pct')}%  conf:{decision.get('confidence')}/100")
    except Exception as e:
        print(f"  ❌  Selector failed: {e}")
        traceback.print_exc()
        return

    print("\n[3/3] 📤  Order …")
    try:
        result = order.run(auto=True)
        if result:
            print(f"  ✅  Order placed — ID: {result.get('order_id')}")
        else:
            print("  ⛔  Order not placed.")
    except Exception as e:
        print(f"  ❌  Order failed: {e}")
        traceback.print_exc()


def view_pnl():
    print("\n  📈  Fetching PnL history …\n")
    try:
        pnl.run()
    except Exception as e:
        print(f"  ❌  PnL fetch failed: {e}")


def view_summary():
    try:
        summary.run(today_only=False, detail=True)
    except Exception as e:
        print(f"  ❌  Summary failed: {e}")


def show_menu():
    print(f"\n{'═'*42}")
    print(f"  🤖  BTB-G — Algo Scalping Bot")
    print(f"{'═'*42}")
    print("  [1]  Run pipeline once (auto)")
    print("  [2]  Start looper (autonomous)")
    print("  [3]  View PnL history")
    print("  [4]  View monitoring summary")
    print("  [5]  Exit")
    print(f"{'═'*42}")


def main():
    while True:
        show_menu()
        choice = input("  Choice: ").strip()

        if choice == "1":
            run_pipeline_once()
        elif choice == "2":
            print("\n  Starting looper — press Ctrl+C to stop.\n")
            try:
                looper.run()
            except KeyboardInterrupt:
                print("\n  🛑  Looper stopped.")
        elif choice == "3":
            view_pnl()
        elif choice == "4":
            view_summary()
        elif choice == "5":
            print("\n  Goodbye.\n")
            break
        else:
            print("  Invalid choice.")


if __name__ == "__main__":
    main()
