"""
SimAccount — Virtual trading account for backtesting.

Tracks cash balance, open position, pending orders, order fills,
and equity curve.  Mimics Bybit's unified trading account behavior
for USDT linear perpetuals (cross margin, one-way mode).

Fees:
  - Maker (limit fill): 0.01%  (0.0001)
  - Taker (market fill): 0.06% (0.0006)

Fill logic per bar (call check_fills each 5-min bar):
  - Limit buy:  fills if low  <= price <= high
  - Limit sell: fills if low  <= price <= high
  - TP (reduceOnly sell for LONG): fills if high >= price
  - TP (reduceOnly buy  for SHORT): fills if low  <= price
  - Market order: fills immediately at current price
"""

import time
import uuid
import math
from backtest import config as cfg


class SimAccount:
    def __init__(self, starting_balance=None):
        self.balance = starting_balance if starting_balance is not None else cfg.STARTING_BALANCE
        self.initial_balance = self.balance
        self.position = None       # dict or None
        self.pending_orders = []   # list of SimOrder dicts
        self.filled_orders = []    # trade history
        self.equity_history = []   # [(bar_idx, timestamp, equity), ...]
        self.leverage = 10
        self._order_seq = 0
        self.dca_fill_count = 0

    def reset_dca_fill_count(self):
        count = self.dca_fill_count
        self.dca_fill_count = 0
        return count
        self.filled_orders = []    # trade history
        self.equity_history = []   # [(bar_idx, timestamp, equity), ...]
        self.leverage = 10
        self._order_seq = 0

    # ── balance snapshot (mimics exchange.get_wallet_balance_usdt) ─────────

    def get_wallet_balance_usdt(self):
        equity = self.balance + (self.unrealized_pnl() or 0.0)
        return {
            "total_wallet_balance": round(equity, 2),
            "available_balance":    round(self.balance, 2),
            "total_equity":         round(equity, 2),
            "total_perp_upl":       round(self.unrealized_pnl() or 0.0, 2),
            "cum_realised_pnl":     round(self.cum_realised_pnl(), 2),
        }

    def equity(self):
        return self.balance + (self.unrealized_pnl() or 0.0)

    def unrealized_pnl(self):
        p = self.position
        if not p or not p.get("mark_price") or not p.get("entry_price"):
            return 0.0
        size = p["size"]
        side = 1 if p["side"] == "Buy" else -1
        return (p["mark_price"] - p["entry_price"]) * size * side

    def cum_realised_pnl(self):
        return sum(o.get("pnl", 0.0) for o in self.filled_orders)

    # ── position access ───────────────────────────────────────────────────

    def get_positions(self):
        p = self.position
        if not p or p.get("size", 0) <= 0:
            return []
        return [{
            "positionIdx": 0,
            "symbol": cfg.SYMBOL,
            "side": p["side"],
            "size": str(p["size"]),
            "avgPrice": str(p["entry_price"]),
            "markPrice": str(p.get("mark_price", p["entry_price"])),
            "leverage": str(p.get("leverage", self.leverage)),
            "unrealisedPnl": str(self.unrealized_pnl()),
            "createdTime": str(p.get("created_time", 0)),
            "updatedTime": str(p.get("updated_time", 0)),
        }]

    def has_active_position(self):
        return bool(self.position and self.position.get("size", 0) > 0)

    # ── order placement ───────────────────────────────────────────────────

    def _next_id(self):
        self._order_seq += 1
        return f"sim_{self._order_seq}_{uuid.uuid4().hex[:6]}"

    def place_entry_order(self, symbol, direction, entry, tp, qty, qty_step, position_idx):
        side = "Buy" if direction == "LONG" else "Sell"
        oid = self._next_id()
        order = {
            "orderId": oid,
            "symbol": symbol,
            "side": side,
            "orderType": "Limit",
            "qty": qty,
            "price": entry,
            "tp": tp,
            "direction": direction,
            "positionIdx": position_idx,
            "reduceOnly": False,
            "filled": 0.0,
            "status": "New",
            "created_bar": -1,
        }
        self.pending_orders.append(order)
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": oid, "orderLinkId": ""},
        }

    def place_dca_order(self, symbol, side, position_idx, dca_price, tp_price, dca_qty, qty_step):
        oid = self._next_id()
        order = {
            "orderId": oid,
            "symbol": symbol,
            "side": side,
            "orderType": "Limit",
            "qty": dca_qty,
            "price": dca_price,
            "tp": tp_price,
            "dca": True,
            "positionIdx": position_idx,
            "reduceOnly": False,
            "filled": 0.0,
            "status": "New",
            "created_bar": -1,
        }
        self.pending_orders.append(order)
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": oid, "orderLinkId": ""},
        }

    def place_tp_order(self, symbol, tp_close_side, position_idx, p_price, p_qty, qty_step):
        oid = self._next_id()
        order = {
            "orderId": oid,
            "symbol": symbol,
            "side": tp_close_side,
            "orderType": cfg.TP_ORDER_TYPE,
            "qty": p_qty,
            "price": p_price,
            "positionIdx": position_idx,
            "reduceOnly": True,
            "filled": 0.0,
            "status": "New",
            "created_bar": -1,
        }
        self.pending_orders.append(order)
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": oid, "orderLinkId": ""},
        }

    def place_market_close(self, symbol, close_side, position_idx, size):
        oid = self._next_id()
        order = {
            "orderId": oid,
            "symbol": symbol,
            "side": close_side,
            "orderType": "Market",
            "qty": size,
            "price": 0,
            "positionIdx": position_idx,
            "reduceOnly": True,
            "filled": 0.0,
            "status": "New",
            "created_bar": -1,
        }
        self.pending_orders.append(order)
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"orderId": oid, "orderLinkId": ""},
        }

    # ── order management ──────────────────────────────────────────────────

    def cancel_order(self, symbol, order_id):
        self.pending_orders = [o for o in self.pending_orders if o["orderId"] != order_id]

    def cancel_all_orders(self, symbol):
        self.pending_orders = [o for o in self.pending_orders if o["symbol"] != symbol]

    def cancel_other_coin_orders(self, symbol):
        self.pending_orders = [o for o in self.pending_orders if o["symbol"] == symbol]

    def get_open_orders(self, symbol):
        dca = []
        tp = []
        for o in self.pending_orders:
            if o["symbol"] != symbol:
                continue
            info = {
                "orderId": o["orderId"],
                "symbol": o["symbol"],
                "side": o["side"],
                "orderType": o["orderType"],
                "qty": str(o["qty"]),
                "price": str(o["price"]),
                "reduceOnly": str(o["reduceOnly"]).lower(),
                "orderStatus": o["status"],
            }
            if o.get("reduceOnly"):
                tp.append(info)
            else:
                dca.append(info)
        return dca, tp

    # ── leverage ──────────────────────────────────────────────────────────

    def set_leverage(self, symbol, leverage):
        self.leverage = leverage
        if self.position:
            self.position["leverage"] = leverage

    def detect_position_mode(self, symbol, direction):
        return 0

    # ── fill simulation ───────────────────────────────────────────────────

    def process_market_orders(self, current_price):
        """Execute market orders immediately at current_price."""
        for o in list(self.pending_orders):
            if o["orderType"] != "Market":
                continue
            self._execute_order(o, current_price, is_taker=True)

    def check_fills(self, bar_open, bar_high, bar_low, bar_close, bar_idx, bar_ts):
        """Check all pending limit orders for fills on this bar."""
        for o in list(self.pending_orders):
            if o["orderType"] == "Market":
                continue
            if o["orderType"] == "Limit":
                if o.get("reduceOnly") and o.get("created_bar", -1) == bar_idx:
                    continue  # TP placed same bar — can't fill until next bar
                self._check_limit_fill(o, bar_open, bar_high, bar_low, bar_close, bar_idx, bar_ts)

    def _check_limit_fill(self, order, bar_open, bar_high, bar_low, bar_close, bar_idx, bar_ts):
        price = order["price"]
        if order.get("reduceOnly"):
            # TP / reduceOnly orders
            if order["side"] == "Sell":
                crossed = bar_high >= price or (bar_open <= price <= bar_close)
                if crossed:
                    self._execute_order(order, price, is_taker=False, bar_idx=bar_idx)
            else:
                crossed = bar_low <= price or (bar_open >= price >= bar_close)
                if crossed:
                    self._execute_order(order, price, is_taker=False, bar_idx=bar_idx)
        else:
            buy_order = order["side"] == "Buy"
            if buy_order:
                crossed = bar_low <= price or (bar_open >= price >= bar_close)
            else:
                crossed = bar_high >= price or (bar_open <= price <= bar_close)
            if crossed:
                self._execute_order(order, price, is_taker=False, bar_idx=bar_idx)

    def _execute_order(self, order, fill_price, is_taker, bar_idx=None):
        fee_rate = cfg.TAKER_FEE if is_taker else cfg.MAKER_FEE
        qty = order["qty"]
        notional = qty * fill_price
        fee = notional * fee_rate

        self.pending_orders = [o for o in self.pending_orders if o["orderId"] != order["orderId"]]
        order["filled"] = qty
        order["fill_price"] = fill_price
        order["fee"] = round(fee, 6)
        order["status"] = "Filled"

        if order.get("reduceOnly"):
            self._close_position(order, fill_price, fee)
        else:
            self._open_or_add(order, fill_price, fee, bar_idx=bar_idx)

        self.filled_orders.append(order)

    def _open_or_add(self, order, fill_price, fee, bar_idx=None):
        p = self.position
        if p is None:
            self.position = {
                "symbol": order["symbol"],
                "side": order["side"],
                "size": order["qty"],
                "entry_price": fill_price,
                "mark_price": fill_price,
                "leverage": self.leverage,
                "created_time": 0,
                "updated_time": 0,
            }
            if order.get("direction"):
                self.position["direction"] = order["direction"]
        else:
            self.dca_fill_count += 1
            new_size = p["size"] + order["qty"]
            p["entry_price"] = (
                (p["size"] * p["entry_price"] + order["qty"] * fill_price) / new_size
            )
            p["size"] = new_size

        self.balance = round(self.balance - fee, 6)

        if order.get("tp"):
            tp_close_side = "Sell" if order["side"] == "Buy" else "Buy"
            self.place_tp_order(
                order["symbol"], tp_close_side, order.get("positionIdx", 0),
                order["tp"], order["qty"], cfg.SOL_QTY_STEP,
            )
            if bar_idx is not None:
                for o in self.pending_orders:
                    if o.get("reduceOnly") and o.get("created_bar", -1) < 0:
                        o["created_bar"] = bar_idx

    def _close_position(self, order, fill_price, fee):
        p = self.position
        if not p:
            return

        close_qty = min(order["qty"], p["size"])
        entry_price = p["entry_price"]
        side_sign = 1 if p["side"] == "Buy" else -1
        pnl = (fill_price - entry_price) * close_qty * side_sign
        pnl -= fee

        p["size"] = round(p["size"] - close_qty, 8)

        if p["size"] <= 1e-8:
            # Full close: PnL only — margin was never deducted in UTA
            self.balance = round(self.balance + pnl, 6)
            self.position = None
        else:
            # Partial close: PnL only
            self.balance = round(self.balance + pnl, 6)

        order["pnl"] = round(pnl, 6)

    def update_mark(self, mark_price):
        if self.position:
            self.position["mark_price"] = mark_price

    def snapshot_equity(self, bar_idx, timestamp):
        self.equity_history.append((bar_idx, timestamp, self.equity()))

    def get_instrument_info(self, symbol):
        return {
            "min_qty": cfg.SOL_MIN_QTY,
            "qty_step": cfg.SOL_QTY_STEP,
            "tick_size": cfg.SOL_TICK_SIZE,
            "max_leverage": cfg.SOL_MAX_LEVERAGE,
        }
