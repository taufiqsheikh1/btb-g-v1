"""
Backtest runner — entry point.

Usage:
    python -m backtest.run
    python -m backtest.run --balance 200
    python -m backtest.run --help
"""

import sys
import argparse
from backtest.engine import run


def main():
    parser = argparse.ArgumentParser(description="BTB-G Gridient Rescue Backtest")
    parser.add_argument("--balance", type=float, default=100.0,
                        help="Starting balance in USDT (default: 100)")
    parser.add_argument("--bars", type=int, default=None,
                        help="Limit to first N bars (default: all)")
    parser.add_argument("--cycle-stop", type=float, default=None,
                        help="Override cycle stop percentage (e.g. 5.0 for 5%%, 10.0 for 10%%)")
    parser.add_argument("--report-only", action="store_true",
                        help="Show summary from existing logs without re-running")
    args = parser.parse_args()

    if args.report_only:
        _show_existing_summary()
        return

    run(start_balance=args.balance, max_bars=args.bars, cycle_stop_pct=args.cycle_stop)


def _show_existing_summary():
    import csv
    import os

    trades_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "logs", "backtest_trades.csv"
    )
    if not os.path.exists(trades_path):
        print("No existing backtest results found.")
        return

    with open(trades_path, newline="") as f:
        reader = csv.DictReader(f)
        trades = list(reader)

    if not trades:
        print("No trades in existing results.")
        return

    total = len(trades)
    wins = [t for t in trades if float(t.get("pnl_usd", 0)) > 0]
    total_pnl = sum(float(t.get("pnl_usd", 0)) for t in trades)
    win_rate = len(wins) / total * 100 if total else 0

    print(f"\n{'='*60}")
    print(f"  PREVIOUS BACKTEST SUMMARY")
    print(f"{'='*60}")
    print(f"  Total trades: {total}")
    print(f"  Win rate:     {win_rate:.1f}%")
    print(f"  Total PnL:    ${total_pnl:.2f}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
