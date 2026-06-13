"""
main.py — Dashboard
Runs the full workflow: screen → Gemini → order
Or run individual steps. Supports automated end-to-end execution.

Run:
    python3 main.py
"""

import importlib
import json
import os

MENU = {
    "1": ("Run manual-confirm workflow (screen → Gemini → order)", "full_manual"),
    "2": ("Run fully automated auto-trade loop (screener → Gemini → auto-order)", "full_auto"),
    "3": ("Run screener only",                                  "screener"),
    "4": ("Run Gemini screen only",                             "gemini_screen"),
    "5": ("Place order only (uses existing decision)",          "order"),
    "6": ("Show last decision",                                 "show_decision"),
    "7": ("Show last order",                                    "show_order"),
    "8": ("Run Position Manager (autonomous risk engine)",      "pm"),
}


def print_menu():
    print("\n" + "═" * 54)
    print("  📊  TRADING DASHBOARD")
    print("═" * 54)
    for key, (label, _) in MENU.items():
        print(f"  [{key}] {label}")
    print("  [0] Exit")
    print("═" * 54)


def run_module(name):
    mod = importlib.import_module(name)
    importlib.reload(mod)
    return mod.run()


def show_json(filename):
    if not os.path.exists(filename):
        print(f"  ❌  {filename} not found.")
        return
    with open(filename) as f:
        data = json.load(f)
    print(f"\n  📄  {filename}:")
    print("  " + json.dumps(data, indent=4).replace("\n", "\n  "))


def run_full_workflow(auto_confirm=False):
    """Executes the complete trade scouting and execution pipeline."""
    print("\n  🚀  Running screener task …")
    screen_result = run_module("screener")
    if not screen_result:
        print("  ⛔  Screener yielded no candidate. Workflow stopped.")
        return

    print("\n  🧠  Running Gemini screening on top coin …")
    decision = run_module("gemini_screen")
    if not decision:
        print("  ⛔  Gemini decision failed. No order placed.")
        return

    print("\n  💰  Executing order module …")
    if auto_confirm:
        print("  ⚡  Auto-Order mode enabled! Bypassing confirmation prompt.")
        # Temporarily bypass the confirmation input inside order.py
        import builtins
        original_input = builtins.input
        builtins.input = lambda _: "y"  # Force yes to prompt
        try:
            run_module("order")
        finally:
            builtins.input = original_input
    else:
        run_module("order")


def main():
    while True:
        print_menu()
        choice = input("  Select: ").strip()

        if choice == "0":
            print("\n  Bye!\n")
            break

        elif choice == "1":
            print("\n  🚀 Running full manual workflow …")
            run_full_workflow(auto_confirm=False)

        elif choice == "2":
            print("\n  🤖 Running fully automated trade pipeline …")
            run_full_workflow(auto_confirm=True)

        elif choice == "3":
            run_module("screener")

        elif choice == "4":
            run_module("gemini_screen")

        elif choice == "5":
            run_module("order")

        elif choice == "6":
            show_json("gemini_decision.json")

        elif choice == "7":
            show_json("last_order.json")

        elif choice == "8":
            print("\n  🔄 Running Position Manager (Autonomous Risk Engine) …")
            try:
                import pm
                importlib.reload(pm)
                pm.execute_strategy()
            except Exception as e:
                print(f"  ❌ Position Manager error: {e}")

        else:
            print("  Invalid option.")
            continue

        input("\n  Press Enter to return to menu …")


if __name__ == "__main__":
    main()
