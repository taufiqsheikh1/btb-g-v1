# Gridient Rescue Backtest — DOGEUSDT

A bar-by-bar 1m backtest of the **trend_scalp + Gridient DCA rescue** strategy. Enter short in bearish trend / long in bullish trend, scalp at 15m ATR × 1.0, and let geometric DCA rescue if price reverses.

## Quick results (30-day, DOGEUSDT)

| Metric | Value |
|--------|-------|
| Trades | 113 |
| Win rate | **96.5%** |
| Gridient involvement | 81% of trades |
| Avg duration | 215 min |
| Final balance | **$102.04** (+2.04%) |
| Max drawdown | 27.3% |
| CYCLE_STOP count | 1 |

The single CYCLE_STOP (-$27.96) wiped out most gains. Without it: +$30 (+30%).

## Documentation

| File | Content |
|------|---------|
| [`STRATEGY.md`](../backtest/STRATEGY.md) | Full strategy architecture: entry, Gridient, PM, engine |
| [`RESULTS.md`](../backtest/RESULTS.md) | Detailed 30-day results, drawdowns, durations, patterns |

## Running

```bash
# 30-day test
PYTHONPATH=. python3 -c "
import sys; sys.argv = ['bt', '--max-bars=43200']
from backtest.engine import run; run(start_balance=100.0, max_bars=43200)
"

# Override cycle stop
PYTHONPATH=. python3 backtest/run.py --cycle-stop 10
```
