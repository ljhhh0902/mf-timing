"""撮合与费用模型（对应课程 ch6 交易执行成本）。

费用（全部进 config，可做含费/不含费对比）：
  佣金 万2.5（最低5元） | 印花税 卖出万5 | 过户费 万0.1 | 滑点 双边万10

成交规则（A股特性，自研）：
  - 市价单次日开盘价成交（exec_price=next_open），天然防未来函数；
  - 100 股整手，买入向下取整；
  - 一字涨停买单拒单、一字跌停卖单拒单（±10%，300/688 开头 ±20%）；
  - T+1 可卖数量由 portfolio 批次管理约束；
  - 先卖后买：卖单成交释放的现金当日可用于买单（现金预演思想借鉴自
    backtrader bbroker.check_submitted，实现自研）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.engine.orders import Fill, Order, OrderStatus, Side
from src.engine.portfolio import Portfolio


class FeeModel:
    def __init__(self, cfg: dict):
        self.commission = float(cfg.get("commission", 0.00025))
        self.commission_min = float(cfg.get("commission_min", 5.0))
        self.stamp_tax = float(cfg.get("stamp_tax", 0.0005))
        self.transfer_fee = float(cfg.get("transfer_fee", 0.00001))
        self.slippage = float(cfg.get("slippage", 0.001))

    def buy_fee(self, amount: float) -> float:
        return max(amount * self.commission, self.commission_min) + amount * self.transfer_fee

    def sell_fee(self, amount: float) -> float:
        return (
            max(amount * self.commission, self.commission_min)
            + amount * self.stamp_tax
            + amount * self.transfer_fee
        )

    def exec_price(self, side: Side, open_price: float) -> float:
        """开盘价 ± 滑点。"""
        if side == Side.BUY:
            return open_price * (1 + self.slippage)
        return open_price * (1 - self.slippage)


def _limit_pct(code: str) -> float:
    """涨跌停幅度：创业板 300xxx / 科创板 688xxx 为 20%，主板 10%。"""
    if code.startswith(("300", "688", "301")):
        return 0.20
    return 0.10


class Broker:
    def __init__(self, fee: FeeModel, lot_size: int = 100, limit_locked: bool = True):
        self.fee = fee
        self.lot_size = lot_size
        self.limit_locked = limit_locked
        self.pending: list[Order] = []
        self.fills: list[Fill] = []

    # ---------- 信号日：目标权重 → 订单 ----------

    def target_to_orders(
        self,
        target_w: pd.Series,
        portfolio: Portfolio,
        date,
        close_prices: pd.Series,
    ) -> list[Order]:
        """把目标权重与当前持仓做差，生成整手订单。

        先卖后买；买单按可用现金等比例缩水（现金预演），再整手取整。
        """
        orders: list[Order] = []
        tv = portfolio.total_value(close_prices)
        cur_w = portfolio.weights(close_prices)

        # --- 卖单：目标为 0 或需要减仓的 ---
        sell_cash_est = 0.0
        for code, cw in cur_w.items():
            tw = float(target_w.get(code, 0.0))
            if tw < cw - 1e-6:
                price = float(close_prices.get(code, np.nan))
                if price != price or price <= 0:
                    continue
                qty = int((cw - tw) * tv / price / self.lot_size) * self.lot_size
                if qty > 0:
                    orders.append(Order(code, Side.SELL, qty, date))
                    sell_cash_est += qty * price * (1 - self.fee.slippage)

        # --- 买单：按目标市值，现金不足则等比例缩水 ---
        cash_avail = portfolio.cash + sell_cash_est
        buys: list[tuple[str, float]] = []
        for code, tw in target_w.items():
            cw = float(cur_w.get(code, 0.0))
            if tw > cw + 1e-6:
                buys.append((code, tw - cw))
        if buys and cash_avail > 0:
            cost_ratio = 1 + self.fee.slippage + self.fee.commission
            # 缩水系数限制在 [0, 1]：
            # 正常情况是"现金不够就按比例少买"；下界 0 用于防御异常输入
            # （例如历史脏数据导致账户现金为负），避免算出负股数反向建仓。
            scale = min(1.0, max(0.0, cash_avail / (sum(w for _, w in buys) * tv * cost_ratio)))
            for code, dw in buys:
                price = float(close_prices.get(code, np.nan))
                if price != price or price <= 0:
                    continue
                qty = int(dw * scale * tv / price / self.lot_size) * self.lot_size
                # 只提交正股数的买单，整手向下取整后为 0 的直接跳过
                if qty > 0:
                    orders.append(Order(code, Side.BUY, qty, date))
        return orders

    def submit(self, orders: list[Order]) -> None:
        self.pending.extend(orders)

    # ---------- 次日：按开盘价撮合 ----------

    def execute(
        self,
        date,
        open_prices: pd.Series,
        prev_close: pd.Series,
        suspended: pd.Series,
        portfolio: Portfolio,
    ) -> list[Order]:
        """在 date 的开盘价撮合所有 pending 订单（先卖后买）。"""
        executed: list[Order] = []
        sells = [o for o in self.pending if o.side == Side.SELL]
        buys = [o for o in self.pending if o.side == Side.BUY]
        self.pending = []

        for order in sells + buys:
            code = order.code
            o = open_prices.get(code, np.nan)
            pc = prev_close.get(code, np.nan)

            if suspended.get(code, True) or o != o or o <= 0:
                order.status, order.reason = OrderStatus.REJECTED, "suspended"
                executed.append(order)
                continue

            if self.limit_locked and pc == pc and pc > 0:
                limit = _limit_pct(code)
                if order.side == Side.BUY and o >= pc * (1 + limit - 0.001):
                    order.status, order.reason = OrderStatus.REJECTED, "limit_up_locked"
                    executed.append(order)
                    continue
                if order.side == Side.SELL and o <= pc * (1 - limit + 0.001):
                    order.status, order.reason = OrderStatus.REJECTED, "limit_down_locked"
                    executed.append(order)
                    continue

            price = self.fee.exec_price(order.side, float(o))
            if order.side == Side.SELL:
                qty = portfolio.apply_sell(date, code, order.qty, price, 0.0)
                if qty <= 0:
                    order.status, order.reason = OrderStatus.REJECTED, "t+1_not_available"
                    executed.append(order)
                    continue
                fee = self.fee.sell_fee(qty * price)
                portfolio.cash -= fee  # 卖出费从已入账金额中扣除
                order.qty = qty
            else:
                fee = self.fee.buy_fee(order.qty * price)
                cost = order.qty * price + fee
                if cost > portfolio.cash + 1e-9:
                    # 现金不足：整手递减直至买得起
                    qty = order.qty
                    while qty > 0:
                        fee = self.fee.buy_fee(qty * price)
                        cost = qty * price + fee
                        if cost <= portfolio.cash + 1e-9:
                            break
                        qty -= self.lot_size
                    if qty <= 0:
                        order.status, order.reason = OrderStatus.REJECTED, "insufficient_cash"
                        executed.append(order)
                        continue
                    order.qty = qty
                portfolio.apply_buy(date, code, order.qty, price, fee)

            order.status = OrderStatus.FILLED
            order.fill_date = date
            order.fill_price = price
            order.fee = fee
            executed.append(order)
            self.fills.append(
                Fill(
                    date=date,
                    code=code,
                    side=order.side.value,
                    qty=order.qty,
                    price=round(price, 4),
                    amount=round(order.qty * price, 2),
                    fee=round(fee, 2),
                    cash_after=round(portfolio.cash, 2),
                    note=order.reason,
                )
            )
        return executed
