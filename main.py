"""
main.py — Dashboard

Options:
  1. SGSO workflow (once, auto) — screen → Gemini → order
  2. Start looper               — keeps running autonomously
  3. View PnL history           — fetch and display closed PnL
  4. Exit

Run:
    python3 main.py
"""

import traceback
from core import screener
from flow import gemini_screen, order, pnl
import looper


def run_sgso_once():
    """Run the full SGSO pipeline once in auto mode."""
    print("\n  🚀  Running SGSO workflow …\n")

    print("[1/3] 🔍  Running screener …")
    try:
        result = screener.run()
        if not result:
            print("  ⛔  Screener returned no candidates. Stopping.")
            return
        print("  ✅  Screener done.")
    except Exception as e:
        print(f"  ❌  Screener error: {e}")
        traceback.print_exc()
        return

    print("\n[2/3] 🤖  Running Gemini screen …")
    try:
        decision = gemini_screen.run()
        if not decision:
            print("  ⛔  Gemini returned no decision. Stopping.")
            return
        print(f"  ✅  Decision: {decision.get('symbol')} {decision.get('direction')} "
              f"| Entry={decision.get('entry')} TP={decision.get('tp')} Lev={decision.get('leverage')}x")
    except Exception as e:
        print(f"  ❌  Gemini error: {e}")
        traceback.print_exc()
        return

    print("\n[3/3] 📤  Placing order …")
    try:
        res = order.run(auto=True)
        if res:
            print(f"  ✅  Order placed: {res.get('order_id')}")
        else:
            print("  ⚠️   Order returned no result (SKIP or error).")
    except Exception as e:
        print(f"  ❌  Order error: {e}")
        traceback.print_exc()


def print_menu():
    print("\n" + "═" * 44)
    print("  📊  BTB-G DASHBOARD")
    print("═" * 44)
    print("  [1]  SGSO workflow — run once (auto)")
    print("  [2]  Start looper — run continuously")
    print("  [3]  View PnL history")
    print("  [4]  Exit")
    print("═" * 44)


def main():
    while True:
        print_menu()
        choice = input("  Select: ").strip()

        if choice == "1":
            run_sgso_once()
            input("\n  Press Enter to return to menu …")

        elif choice == "2":
            print("\n  🔄  Starting looper … (Ctrl+C to stop)\n")
            try:
                looper.main()
            except KeyboardInterrupt:
                print("\n  🛑  Looper stopped. Returning to menu.\n")

        elif choice == "3":
            try:
                pnl.run()
            except Exception as e:
                print(f"  ❌  PnL error: {e}")
                traceback.print_exc()
            input("\n  Press Enter to return to menu …")

        elif choice == "4":
            print("\n  Bye!\n")
            break

        else:
            print("  Invalid option — enter 1, 2, 3, or 4.")


if __name__ == "__main__":
    main()
