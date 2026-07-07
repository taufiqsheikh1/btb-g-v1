"""
engine.py — Bar-by-bar backtest simulation.

Walks through 1-minute candle data for DOGEUSDT, simulating the full
trading lifecycle:
  - No position → run entry (trend_scalp or other modes)
  - Position open → check fills, compute reversal risk, run PM at
    15-min boundaries or on risk jumps, enforce cycle stop
  - Cooldown after cycle stops (minute-based)

Outputs equity curve and trade log via reporter.py.
"""

from backtest import config as cfg
from backtest.account import SimAccount
import backtest.exchange_sim as exchange
from backtest.entry import run as entry_run
from backtest.pm_runner import execute as pm_execute, PMState
from backtest.reporter import Reporter
from core import indicators
from core.risk_score import calculate_reversal_risk


def _compute_reversal_risk(symbol, candles_15m, position_state, entry_regime, provider, bar_ts, cache, btc_slicer, _, units_count=1):
    closes = [c["close"] for c in candles_15m]
    atr = indicators.calc_atr(candles_15m) or (closes[-1] * 0.005)
    rsi = indicators.calc_rsi(closes)
    vol_spike = indicators.calc_volume_spike(candles_15m)
    s_highs, s_lows = indicators.swing_levels(candles_15m)
    current_regime = _detect_btc_regime(bar_ts, cache, btc_slicer)

    pos_state = {
        "side": position_state["side"],
        "entry_price": position_state["entry_price"],
        "mark_price": position_state["mark_price"],
        "btc_regime_at_entry": entry_regime,
    }
    ind_data = {
        "atr": atr,
        "rsi": rsi,
        "vol_spike": vol_spike,
        "swing_highs": s_highs,
        "swing_lows": s_lows,
        "current_btc_regime": current_regime,
    }
    score, signals = calculate_reversal_risk(candles_15m, pos_state, ind_data, units_count=units_count)
    return score, signals, current_regime


def _detect_btc_regime(bar_ts, cache, slicer):
    """Detect BTC regime using 1h candles via cursor slicer. Cached (refreshes every 60 min)."""
    if cache is not None and bar_ts is not None:
        aged = bar_ts - cache.get("last_ts", 0)
        if aged < 3600000 and cache.get("regime") is not None:
            return cache["regime"]

    c1h = slicer.slice(bar_ts, 100)
    if not c1h:
        return None
    try:
        closes = [c["close"] for c in c1h]
        ema20 = indicators.calc_ema(closes, 20)
        ema50 = indicators.calc_ema(closes, 50)
        rsi = indicators.calc_rsi(closes)
        adx = indicators.calc_adx(c1h)
    except Exception:
        return None

    if None in (ema20, ema50, rsi, adx):
        return None

    price = closes[-1]
    bull = bear = 0
    if ema20 > ema50:
        bull += 1
    else:
        bear += 1
    if rsi > 52:
        bull += 1
    elif rsi < 48:
        bear += 1
    if price > ema20:
        bull += 1
    else:
        bear += 1

    result = "CHOPPY"
    if adx > 20:
        if bull >= 2:
            result = "BULLISH"
        elif bear >= 2:
            result = "BEARISH"

    if cache is not None and bar_ts is not None:
        cache["last_ts"] = bar_ts
        cache["regime"] = result

    return result


class CandleSlicer:
    """Linear-cursor slicer — amortized O(1) per bar instead of O(log n) binary search."""

    def __init__(self, all_candles):
        self._data = all_candles
        self._cursor = 0

    def slice(self, bar_ts, limit):
        cursor = self._cursor
        while cursor < len(self._data) and self._data[cursor]["time"] <= bar_ts:
            cursor += 1
        self._cursor = cursor
        idx = cursor - 1
        if idx < 0:
            return None
        start = max(0, idx - limit + 1)
        return self._data[start:idx + 1]


def run(start_balance=None, max_bars=None, cycle_stop_pct=None):
    from data.provider import Provider

    if cycle_stop_pct is not None:
        import backtest.config as bt_cfg
        bt_cfg.CYCLE_STOP_PCT = cycle_stop_pct

    provider = Provider()
    account = SimAccount(starting_balance=start_balance or cfg.STARTING_BALANCE)
    exchange.init(account, provider)

    reporter = Reporter()

    # Preload all klines into memory
    import time as _time
    _load_t0 = _time.time()
    print("Loading kline data...", flush=True)
    all_c1 = provider.get_klines(cfg.SYMBOL, "1", limit=max_bars + 10 if max_bars else 500000)
    print(f"  → 1m: {len(all_c1)} bars ({_time.time() - _load_t0:.1f}s)", flush=True)
    all_c15 = provider.get_klines(cfg.SYMBOL, "15", limit=200000)
    print(f"  → 15m: {len(all_c15)} bars ({_time.time() - _load_t0:.1f}s)", flush=True)
    all_c1h = provider.get_klines(cfg.SYMBOL, "60", limit=50000)
    print(f"  → 1h: {len(all_c1h)} bars ({_time.time() - _load_t0:.1f}s)", flush=True)
    all_c4h = provider.get_klines(cfg.SYMBOL, "240", limit=20000)
    print(f"  → 4h: {len(all_c4h)} bars ({_time.time() - _load_t0:.1f}s)", flush=True)
    all_btc_1h = provider.get_klines(cfg.BTC_SYMBOL, "60", limit=50000)
    print(f"  → BTC 1h: {len(all_btc_1h)} bars ({_time.time() - _load_t0:.1f}s)", flush=True)

    # Give exchange_sim the preloaded data so PM runner doesn't hit SQLite
    exchange.set_kline_cache(cfg.SYMBOL, "15", all_c15)
    exchange.set_kline_cache(cfg.SYMBOL, "1", all_c1)

    if max_bars:
        all_c1 = all_c1[:max_bars]

    if not all_c1:
        print("No 1m data in database. Run data/downloader.py first.")
        return

    index = 0
    bar_count = len(all_c1)
    pm_state = PMState()

    # Minute-based cooldown
    cooldown_ms_left = 0

    # Create linear-cursor slicers (amortized O(1) per bar)
    c1_slicer = CandleSlicer(all_c1)
    c15_slicer = CandleSlicer(all_c15)
    c1h_slicer = CandleSlicer(all_c1h)
    c4h_slicer = CandleSlicer(all_c4h) if all_c4h else None
    btc1h_slicer = CandleSlicer(all_btc_1h)

    # Make slicers available for _detect_btc_regime
    _btc_regime_cache = {"last_ts": 0, "regime": None}

    entry_btc_regime = None
    trade_context = {}
    last_pm_ts = None
    prev_risk = 0.0

    print(f"Starting backtest on {cfg.SYMBOL}")
    print(f"  Bars: {bar_count}   Balance: ${account.balance}")
    print(f"  Range: {_ts_str(all_c1[0]['time'])} → {_ts_str(all_c1[-1]['time'])}")

    import time as _time
    _t0 = _time.time()
    _last_month = None

    _dbg = {'bars': 0, 'no_pos': 0, 'cooled': 0, 'pending_skip': 0, 'entered': 0, 'pos_after_exit': 0}

    while index < bar_count:
        bar = all_c1[index]
        bar_ts = bar["time"]
        acct = exchange._account
        _dbg['bars'] += 1

        _elapsed = _time.time() - _t0
        _cur_month = _time.strftime("%Y-%m", _time.gmtime(bar_ts / 1000))
        if _cur_month != _last_month:
            _est = ""
            if _elapsed > 5 and index > 0:
                _est = f"  eta_total={_elapsed / index * bar_count / 60:.0f}m"
            print(f"  [{_ts_str(bar_ts)}] {index / bar_count * 100:.1f}%  |  "
                  f"eq=${account.equity():.2f}  |  "
                  f"pos={'open' if acct.has_active_position() else 'none'}  "
                  f"|  trades={len(reporter.trades)}  |  {_elapsed:.0f}s{_est}",
                  flush=True)
            _last_month = _cur_month

        bar_open = bar["open"]
        bar_high = bar["high"]
        bar_low = bar["low"]
        bar_close = bar["close"]

        acct.update_mark(bar_close)

        # Process any market orders queued from previous bar (cycle stop exits)
        acct.process_market_orders(bar_close)

        has_position = acct.has_active_position()

        if not has_position:
            _dbg['no_pos'] += 1

            # Check cooldown
            if cooldown_ms_left > 0:
                cooldown_ms_left -= 60000
                _dbg['cooled'] += 1
                acct.snapshot_equity(index, bar_ts)
                index += 1
                continue

            # Check for pending entry orders and try to fill them
            pending_entry = [o for o in acct.pending_orders
                             if o["symbol"] == cfg.SYMBOL and not o.get("reduceOnly")]
            if pending_entry:
                acct.check_fills(bar_open, bar_high, bar_low, bar_close, index, bar_ts)
                if acct.has_active_position():
                    # Entry filled! Cancel stale entry orders so they don't re-enter
                    for o in list(acct.pending_orders):
                        if o["symbol"] == cfg.SYMBOL and not o.get("reduceOnly"):
                            if o.get("orderId") != acct.pending_orders[-1]["orderId"]:
                                try:
                                    acct.cancel_order(cfg.SYMBOL, o["orderId"])
                                except Exception:
                                    pass
                    pass
                else:
                    # Timeout stale entry orders after N bars
                    entry_timeout = getattr(cfg, 'ENTRY_1M_TICK_TIMEOUT', 5)
                    _dbg['pending_skip'] += 1
                    for order in list(pending_entry):
                        order_age = index - order.get("created_bar", index)
                        if order_age >= entry_timeout:
                            acct.cancel_order(cfg.SYMBOL, order["orderId"])
                            break
                        else:
                            acct.snapshot_equity(index, bar_ts)
                            index += 1
                            continue

            # Only try entry if no position and no pending entry orders
            if not acct.has_active_position():
                pending_still = [o for o in acct.pending_orders
                                 if o["symbol"] == cfg.SYMBOL and not o.get("reduceOnly")]
                if not pending_still:
                    # Run entry
                    c1m = c1_slicer.slice(bar_ts, 60)
                    c15 = c15_slicer.slice(bar_ts, 60)
                    c1h = c1h_slicer.slice(bar_ts, 100)
                    c4h = c4h_slicer.slice(bar_ts, 300) if c4h_slicer else None

                    if cfg.ENTRY_MODE == "trend_scalp":
                        if not c1m or len(c1m) < 20:
                            index += 1
                            continue
                    else:
                        if not c15 or len(c15) < 50:
                            index += 1
                            continue

                    order_size_usd = round(acct.balance * cfg.ORDER_SIZE_PCT / 100, 4)
                    if order_size_usd < 0.05:
                        index += 1
                        continue

                    btc1h = btc1h_slicer.slice(bar_ts, 100) if all_btc_1h else None
                    _dbg['entered'] += 1
                    decision = entry_run(c15, order_size_usd, c1h, c4h, btc1h, candles_1m=c1m)
                    if decision is None or not decision.get("valid"):
                        acct.snapshot_equity(index, bar_ts)
                        index += 1
                        continue

                    try:
                        exchange.set_leverage(decision["symbol"], decision["leverage"])
                        filters = exchange.get_instrument_info(decision["symbol"])
                        min_qty = filters["min_qty"]
                        qty_step = filters["qty_step"]
                        position_idx = 0

                        qty = exchange.calc_qty(
                            decision["entry"], decision["leverage"],
                            order_size_usd, min_qty, qty_step,
                        )

                        result = exchange.place_entry_order(
                            decision["symbol"], decision["direction"],
                            decision["entry"], decision["tp"],
                            qty, qty_step, position_idx,
                        )

                        if result.get("retCode") == 0:
                            # Tag pending order with current bar for timeout tracking
                            for o in acct.pending_orders:
                                if not o.get("reduceOnly") and o.get("created_bar", -1) < 0:
                                    o["created_bar"] = index

                            cycle_start_balance = acct.balance
                            entry_btc_regime = _detect_btc_regime(bar_ts, _btc_regime_cache, btc1h_slicer)

                            trade_context = {
                                "leverage": decision["leverage"],
                                "margin_size_usd": order_size_usd,
                                "cycle_start_balance": cycle_start_balance,
                                "entry": decision["entry"],
                                "tp": decision["tp"],
                                "direction": decision["direction"],
                                "duration_tier": decision.get("duration_tier"),
                                "move_pct": decision.get("move_pct"),
                                "entry_bar": index,
                            }

                            reporter.log_entry(
                                bar_ts, decision["entry"], decision["tp"],
                                decision["direction"], decision["leverage"],
                                order_size_usd, cycle_start_balance,
                                decision.get("duration_tier", "fallback"),
                                entry_btc_regime,
                            )

                            last_pm_ts = bar_ts
                            prev_risk = 0.0
                            pm_state.last_tp_run = 0.0
                        else:
                            reporter.log_skip(bar_ts, "entry_rejected", str(result))
                    except Exception as e:
                        reporter.log_skip(bar_ts, "entry_error", str(e))

        if acct.has_active_position():
            _dbg['pos_after_exit'] += 1
            # Check fills for pending limit orders (entry, DCA, TP)
            acct.check_fills(bar_open, bar_high, bar_low, bar_close, index, bar_ts)

            if not acct.has_active_position():
                dca_fills = acct.reset_dca_fill_count()
                # Position fully closed this bar
                reporter.log_cycle_end(
                    bar_ts, "TP_HIT",
                    trade_context.get("cycle_start_balance", acct.initial_balance),
                    acct.equity(),
                    dca_fills,
                )
                cooldown_ms_left = 0
                exchange.cancel_all_orders(cfg.SYMBOL)
                trade_context = {}
                entry_btc_regime = None
                last_pm_ts = None
                prev_risk = 0.0
                acct.snapshot_equity(index, bar_ts)
                index += 1
                continue

            # Compute reversal risk (always, for risk-jump detection)
            c15 = c15_slicer.slice(bar_ts, 60)
            if c15 and acct.position:
                pos = acct.position

                # Compute units_count for position stress scoring
                order_usd = trade_context.get("margin_size_usd", 0.25)
                lev = trade_context.get("leverage", 10)
                notional_per_unit = max(order_usd * lev, 5.1)
                filters = exchange.get_instrument_info(cfg.SYMBOL)
                qty_step = filters["qty_step"]
                unit_qty_raw = exchange._round_qty(notional_per_unit / pos["entry_price"], qty_step)
                if unit_qty_raw < filters["min_qty"]:
                    unit_qty_raw = filters["min_qty"]
                total_qty = exchange._round_qty(pos["size"], qty_step)
                if unit_qty_raw > 0:
                    units_count = max(1, int(total_qty / unit_qty_raw))
                else:
                    units_count = 1

                risk_score, risk_signals, _ = _compute_reversal_risk(
                    cfg.SYMBOL, c15,
                    {"side": pos["side"], "entry_price": pos["entry_price"],
                     "mark_price": bar_close},
                    entry_btc_regime,
                    provider,
                    bar_ts,
                    _btc_regime_cache,
                    btc1h_slicer,
                    None,
                    units_count=units_count,
                )
                risk_jumped = (risk_score - prev_risk) >= 0.30
            else:
                risk_score = prev_risk
                risk_signals = {}
                risk_jumped = False

            # Determine if PM should run
            minutes_since_pm = (
                (bar_ts - last_pm_ts) / 60000 if last_pm_ts else 999
            )
            pm_due = minutes_since_pm >= 15
            run_pm = pm_due or risk_jumped

            if run_pm:
                result = pm_execute(trade_context, pm_state, risk_score, bar_ts)

                # Tag new orders with current bar for timeout tracking
                for o in acct.pending_orders:
                    if o.get("created_bar", -1) < 0:
                        o["created_bar"] = index

                for evt in result.get("events", []):
                    reporter.log_pm_event(bar_ts, evt)

                if result.get("is_exit"):
                    cooldown_ms_left = cfg.COOLDOWN_MINUTES * 60000

                    # Process the market close immediately at this bar's close
                    acct.process_market_orders(bar_close)

                    # Check if position still open after market close
                    if not acct.has_active_position():
                        dca_fills = acct.reset_dca_fill_count()
                        exchange.cancel_all_orders(cfg.SYMBOL)
                        reporter.log_cycle_end(
                            bar_ts, "CYCLE_STOP",
                            trade_context.get("cycle_start_balance", acct.initial_balance),
                            acct.equity(),
                            dca_fills,
                        )
                        trade_context = {}
                        entry_btc_regime = None
                        last_pm_ts = None
                        prev_risk = 0.0

                last_pm_ts = bar_ts

            prev_risk = risk_score

        reporter.log_equity_snapshot(acct.equity(), trade_context.get("cycle_start_balance", acct.initial_balance))
        acct.snapshot_equity(index, bar_ts)
        index += 1

    reporter.write_equity(account.equity_history)
    reporter.write_trades()
    reporter.print_weekly_summaries()
    reporter.print_monthly_summaries()
    reporter.print_summary()

    print(f"\n_DBG: bars={_dbg['bars']} no_pos={_dbg['no_pos']} pos_after_exit={_dbg['pos_after_exit']} cooled={_dbg['cooled']} pending_skip={_dbg['pending_skip']} entered={_dbg['entered']}", flush=True)

    provider.close()
    return reporter


def _ts_str(ms):
    import datetime
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")
