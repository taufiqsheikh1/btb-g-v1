"""
reporter.py — Equity curve, trade log, and summary statistics.

Outputs:
  - logs/backtest_equity.csv   — bar-by-bar equity curve
  - logs/backtest_trades.csv   — per-cycle trade log
  - Terminal summary           — total PnL, win rate, Gridient stats
"""

import os
import csv
import json
from datetime import datetime


class Reporter:
    def __init__(self):
        self.equity_curve = []
        self.trades = []
        self.pm_events = []
        self.skips = []
        self._current_trade = None

    # ── log entry ──────────────────────────────────────────────────────────

    def log_entry(self, timestamp, entry, tp, direction, leverage,
                  margin, start_balance, tier, btc_regime):
        self._current_trade = {
            "entry_time": _ts(timestamp),
            "entry_price": entry,
            "tp_initial": tp,
            "direction": direction,
            "leverage": leverage,
            "margin": margin,
            "start_balance": start_balance,
            "duration_tier": tier,
            "btc_regime_at_entry": btc_regime,
            "exit_time": None,
            "exit_price": None,
            "outcome": None,
            "pnl_usd": None,
            "gridient_tiers_deployed": 0,
            "dca_fill_count": 0,
            "max_drawdown_pct": None,
            "reversal_risk_max": None,
        }

    def log_cycle_end(self, timestamp, outcome, start_balance, end_equity, dca_fills=0):
        if self._current_trade:
            self._current_trade["exit_time"] = _ts(timestamp)
            self._current_trade["outcome"] = outcome
            self._current_trade["pnl_usd"] = round(end_equity - start_balance, 4)
            self._current_trade["dca_fill_count"] = dca_fills
            if self._current_trade.get("max_drawdown_pct") is None:
                dd = ((start_balance - end_equity) / start_balance * 100) if start_balance else 0
                self._current_trade["max_drawdown_pct"] = round(dd, 2)
            self.trades.append(self._current_trade)
            self._current_trade = None

    def log_equity_snapshot(self, equity, cycle_start_balance):
        if self._current_trade and cycle_start_balance > 0:
            dd = (cycle_start_balance - equity) / cycle_start_balance * 100
            prev = self._current_trade.get("max_drawdown_pct") or 0
            if dd > prev:
                self._current_trade["max_drawdown_pct"] = round(dd, 2)

    def log_pm_event(self, timestamp, event):
        self.pm_events.append({"time": _ts(timestamp), **event})

        if self._current_trade and event.get("type") == "grid_deployed":
            self._current_trade["gridient_tiers_deployed"] = max(
                self._current_trade.get("gridient_tiers_deployed", 0),
                event.get("tiers", 0),
            )
            prev_risk = self._current_trade.get("reversal_risk_max") or 0
            risk = event.get("reversal_risk", 0)
            if risk > prev_risk:
                self._current_trade["reversal_risk_max"] = risk

        if self._current_trade and event.get("type") == "cycle_stop":
            self._current_trade["exit_time"] = _ts(timestamp)
            self._current_trade["outcome"] = "CYCLE_STOP"
            self._current_trade["pnl_usd"] = event.get("pnl", 0)

    def log_skip(self, timestamp, reason, detail=""):
        self.skips.append({"time": _ts(timestamp), "reason": reason, "detail": detail})

    # ── outputs ────────────────────────────────────────────────────────────

    def write_equity(self, equity_history):
        log_dir = _log_dir()
        path = os.path.join(log_dir, "backtest_equity.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["bar_idx", "timestamp", "equity"])
            for bar_idx, ts, eq in equity_history:
                w.writerow([bar_idx, _ts(ts), round(eq, 4)])
        print(f"Equity curve → logs/backtest_equity.csv ({len(equity_history)} rows)")

    def write_trades(self):
        log_dir = _log_dir()
        path = os.path.join(log_dir, "backtest_trades.csv")
        with open(path, "w", newline="") as f:
            if not self.trades:
                f.write("No trades.\n")
                return
            w = csv.DictWriter(f, fieldnames=self.trades[0].keys())
            w.writeheader()
            w.writerows(self.trades)
        print(f"Trade log → logs/backtest_trades.csv ({len(self.trades)} trades)")

        # Also write PM events
        evt_path = os.path.join(log_dir, "backtest_pm_events.json")
        with open(evt_path, "w") as f:
            json.dump(self.pm_events, f, indent=2)

    def print_summary(self):
        total = len(self.trades)
        if total == 0:
            print("\nNo trades executed.")
            return

        wins = [t for t in self.trades if t.get("pnl_usd", 0) > 0]
        losses = [t for t in self.trades if t.get("pnl_usd", 0) <= 0]
        total_pnl = sum(t.get("pnl_usd", 0) for t in self.trades)
        win_rate = len(wins) / total * 100 if total else 0

        grid_trades = [t for t in self.trades if t.get("gridient_tiers_deployed", 0) > 0]
        grid_rescued = [t for t in grid_trades if t.get("pnl_usd", 0) > 0]
        grid_rescue_rate = len(grid_rescued) / len(grid_trades) * 100 if grid_trades else 0

        stops = [t for t in self.trades if t.get("outcome") == "CYCLE_STOP"]
        tps = [t for t in self.trades if t.get("outcome") == "TP_HIT"]
        forced = [t for t in self.trades if t.get("outcome") == "FORCED_CLOSE"]

        entry_balance = self.trades[0].get("start_balance", 100)
        final_pnl = sum(t.get("pnl_usd", 0) for t in self.trades)

        # Drawdown analysis
        dd_buckets = {"0-2%": 0, "2-5%": 0, "5-10%": 0, "10-20%": 0, "20%+": 0}
        for t in self.trades:
            dd = t.get("max_drawdown_pct") or 0
            if dd < 2:
                dd_buckets["0-2%"] += 1
            elif dd < 5:
                dd_buckets["2-5%"] += 1
            elif dd < 10:
                dd_buckets["5-10%"] += 1
            elif dd < 20:
                dd_buckets["10-20%"] += 1
            else:
                dd_buckets["20%+"] += 1

        max_dd_trade = max(self.trades, key=lambda t: t.get("max_drawdown_pct") or 0)
        avg_dd = sum(t.get("max_drawdown_pct") or 0 for t in self.trades) / total if total else 0

        # Duration analysis
        durations = []
        for t in self.trades:
            if t.get("entry_time") and t.get("exit_time"):
                try:
                    et = datetime.strptime(t["entry_time"], "%Y-%m-%d %H:%M")
                    xt = datetime.strptime(t["exit_time"], "%Y-%m-%d %H:%M")
                    minutes = (xt - et).total_seconds() / 60
                    durations.append(max(0, minutes))
                except (ValueError, TypeError):
                    pass
        avg_duration = sum(durations) / len(durations) if durations else 0
        longest = max(durations) if durations else 0
        shortest = min(durations) if durations else 0

        # Gridient details
        grid_with_fills = [t for t in grid_trades if t.get("dca_fill_count", 0) > 0]
        avg_tiers = sum(t.get("gridient_tiers_deployed", 0) for t in self.trades) / total if total else 0

        # Direction breakdown
        longs = [t for t in self.trades if t.get("direction") == "LONG"]
        shorts = [t for t in self.trades if t.get("direction") == "SHORT"]
        long_pnl = sum(t.get("pnl_usd", 0) for t in longs)
        short_pnl = sum(t.get("pnl_usd", 0) for t in shorts)

        print(f"\n{'='*60}")
        print(f"  BACKTEST SUMMARY")
        print(f"{'='*60}")
        print(f"  Starting balance:   ${entry_balance:>10.2f}")
        print(f"  Final PnL:          ${final_pnl:>10.2f}")
        print(f"  Final balance:      ${entry_balance + final_pnl:>10.2f}")
        print(f"{'─'*60}")
        print(f"  Trading cycles:     {total:>10}")
        print(f"  Win rate:           {win_rate:>9.1f}%")
        print(f"  TP_HIT:             {len(tps):>10}")
        print(f"  CYCLE_STOP:         {len(stops):>10}")
        print(f"  FORCED_CLOSE:       {len(forced):>10}")
        print(f"{'─'*60}")
        print(f"  Avg trade duration: {avg_duration:>9.0f} min")
        print(f"  Shortest:           {shortest:>9.0f} min")
        print(f"  Longest:            {longest:>9.0f} min")
        print(f"{'─'*60}")
        print(f"  Max drawdown:       {max_dd_trade.get('max_drawdown_pct', 0):>9.1f}%")
        print(f"  Avg drawdown:       {avg_dd:>9.1f}%")
        print(f"  Drawdown distribution:")
        levels = ["0-2%", "2-5%", "5-10%", "10-20%", "20%+"]
        bar_len = 25
        max_count = max(dd_buckets.values()) or 1
        for level in levels:
            count = dd_buckets[level]
            bars = int(count / max_count * bar_len) if max_count > 0 else 0
            print(f"    {level:>6}: {'█' * bars}{'░' * (bar_len - bars)} {count:>4}")
        print(f"{'─'*60}")
        print(f"  Gridient involved:  {len(grid_trades):>10}")
        print(f"  Gridient rescues:   {grid_rescue_rate:>9.1f}%")
        print(f"  Avg DCA tiers:      {avg_tiers:>9.1f}")
        print(f"  Trades with DCA fills: {len(grid_with_fills):>5}")
        print(f"{'─'*60}")
        print(f"  LONG  trades: {len(longs):>4}  PnL: ${long_pnl:.2f}")
        print(f"  SHORT trades: {len(shorts):>4}  PnL: ${short_pnl:.2f}")
        print(f"{'='*60}")

        if self.trades:
            print(f"\n  Per-trade breakdown:")
            print(f"  {'#':>3}  {'Entry':>16}  {'Exit':>16}  {'Dir':>4}  {'PnL':>8}  {'Outcome':>12}  {'Max DD':>7}  {'Grid':>5}  {'Dur':>6}")
            for i, t in enumerate(self.trades, 1):
                pnl_s = f"${t.get('pnl_usd', 0):.2f}"
                dd_s = f"{t.get('max_drawdown_pct', 0):.1f}%"
                grid_tiers = t.get("gridient_tiers_deployed", 0)
                # Duration
                dur_s = ""
                if t.get("entry_time") and t.get("exit_time"):
                    try:
                        et = datetime.strptime(t["entry_time"], "%Y-%m-%d %H:%M")
                        xt = datetime.strptime(t["exit_time"], "%Y-%m-%d %H:%M")
                        minutes = max(0, (xt - et).total_seconds() / 60)
                        dur_s = f"{int(minutes)}m"
                    except (ValueError, TypeError):
                        dur_s = ""
                print(f"  {i:>3}  {t.get('entry_time', ''):>16}  {t.get('exit_time', ''):>16}  "
                      f"{t.get('direction', ''):>4}  {pnl_s:>8}  {t.get('outcome', ''):>12}  {dd_s:>7}  {grid_tiers:>5}  {dur_s:>6}")


    def print_monthly_summaries(self):
        """Print PnL breakdown grouped by calendar month of exit_time."""
        from collections import defaultdict
        monthly = defaultdict(list)
        for t in self.trades:
            exit_ts = t.get("exit_time")
            if exit_ts and len(exit_ts) >= 7:
                month = exit_ts[:7]  # "YYYY-MM"
                monthly[month].append(t)

        if not monthly:
            return

        print(f"\n{'='*60}")
        print(f"  MONTHLY BREAKDOWN")
        print(f"{'='*60}")
        print(f"  {'Month':>7}  {'Trades':>6}  {'Win%':>5}  {'TP_HIT':>6}  {'STOP':>4}  "
              f"{'Grid':>4}  {'PnL':>8}  {'Start':>8}  {'End':>8}")
        print(f"{'─'*60}")
        cumulative = self.trades[0].get("start_balance", 100) if self.trades else 100
        for month in sorted(monthly.keys()):
            trades = monthly[month]
            n = len(trades)
            wins = sum(1 for t in trades if t.get("pnl_usd", 0) > 0)
            pnl = sum(t.get("pnl_usd", 0) for t in trades)
            tps = sum(1 for t in trades if t.get("outcome") == "TP_HIT")
            stops = sum(1 for t in trades if t.get("outcome") == "CYCLE_STOP")
            grid = sum(1 for t in trades if t.get("gridient_tiers_deployed", 0) > 0)
            end_bal = cumulative + pnl
            print(f"  {month:>7}  {n:>6}  {wins/n*100:>4.0f}%  {tps:>6}  {stops:>4}  "
                  f"{grid:>4}  ${pnl:>+7.2f}  ${cumulative:>7.2f}  ${end_bal:>7.2f}")
            cumulative = end_bal
        print(f"{'='*60}")

    def print_weekly_summaries(self):
        """Print PnL breakdown grouped by ISO week of exit_time."""
        from collections import defaultdict
        weekly = defaultdict(list)
        for t in self.trades:
            exit_ts = t.get("exit_time", "")
            if not exit_ts or len(exit_ts) < 10:
                continue
            try:
                dt = datetime.strptime(exit_ts[:10], "%Y-%m-%d")
            except (ValueError, OSError):
                continue
            week_key = dt.strftime("%Y-W%V")  # ISO week
            weekly[week_key].append(t)

        if not weekly:
            return

        print(f"\n{'='*80}")
        print(f"  WEEKLY BREAKDOWN")
        print(f"{'='*80}")
        print(f"  {'Week':>8}  {'Range':>12}  {'Cycles':>6}  {'Win%':>5}  "
              f"{'TP':>5}  {'STOP':>4}  {'PnL':>8}  {'Balance':>9}")
        print(f"{'─'*80}")
        cumulative = self.trades[0].get("start_balance", 100) if self.trades else 100
        for week in sorted(weekly.keys()):
            trades = weekly[week]
            n = len(trades)
            wins = sum(1 for t in trades if t.get("pnl_usd", 0) > 0)
            pnl = sum(t.get("pnl_usd", 0) for t in trades)
            tps = sum(1 for t in trades if t.get("outcome") == "TP_HIT")
            stops = sum(1 for t in trades if t.get("outcome") == "CYCLE_STOP")
            end_bal = cumulative + pnl

            # week date range
            exits = sorted([t.get("exit_time", "")[:10] for t in trades])
            range_str = f"{exits[0][5:]}→{exits[-1][5:]}" if exits else ""

            print(f"  {week:>8}  {range_str:>12}  {n:>6}  {wins/n*100:>4.0f}%  "
                  f"{tps:>5}  {stops:>4}  ${pnl:>+7.2f}  ${end_bal:>8.2f}")
            cumulative = end_bal
        print(f"{'='*80}")

def _ts(ms):
    try:
        return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError):
        return str(ms)


def _log_dir():
    d = os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs")
    os.makedirs(d, exist_ok=True)
    return d
