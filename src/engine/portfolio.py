"""持仓与账户记账。

- 持仓按"批次（lot）"管理，每个批次记录买入日，用于 T+1 可卖数量判断：
  当日买入的批次当日不可卖，此前的批次全部可卖。
- 估值：cash + Σ qty × 当日收盘价；停牌股用最近可得收盘价（数据层已前向填充
  收盘价用于估值，suspended 掩码只用于禁止交易）。
【自研】
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Position:
    code: str
    lots: deque = field(default_factory=deque)  # deque[(buy_date, qty, cost_price)]

    @property
    def qty(self) -> int:
        return sum(q for _, q, _ in self.lots)

    @property
    def cost_price(self) -> float:
        q = self.qty
        if q == 0:
            return 0.0
        return sum(qq * p for _, qq, p in self.lots) / q

    def available_qty(self, today, t_plus_1: bool = True) -> int:
        if not t_plus_1:
            return self.qty
        return sum(q for d, q, _ in self.lots if d < today)

    def add(self, date, qty: int, price: float) -> None:
        self.lots.append((date, qty, price))

    def remove(self, qty: int) -> None:
        """FIFO 卖出（先进先出，与券商记账口径一致）。"""
        remain = qty
        while remain > 0 and self.lots:
            d, q, p = self.lots[0]
            take = min(q, remain)
            q -= take
            remain -= take
            if q == 0:
                self.lots.popleft()
            else:
                self.lots[0] = (d, q, p)


class Portfolio:
    def __init__(self, init_cash: float, t_plus_1: bool = True):
        self.cash = float(init_cash)
        self.init_cash = float(init_cash)
        self.t_plus_1 = t_plus_1
        self.positions: dict[str, Position] = {}
        self.daily: list[dict] = []

    # ---- 交易应用 ----

    def apply_buy(self, date, code: str, qty: int, price: float, fee: float) -> None:
        self.cash -= qty * price + fee
        self.positions.setdefault(code, Position(code)).add(date, qty, price)

    def apply_sell(self, date, code: str, qty: int, price: float, fee: float) -> float:
        """返回实际卖出股数（受 T+1 可卖数量约束）。"""
        pos = self.positions.get(code)
        if pos is None:
            return 0
        sellable = min(qty, pos.available_qty(date, self.t_plus_1))
        if sellable <= 0:
            return 0
        pos.remove(sellable)
        self.cash += sellable * price - fee
        if pos.qty == 0:
            del self.positions[code]
        return sellable

    # ---- 估值 ----

    def market_value(self, close_prices: pd.Series) -> float:
        v = 0.0
        for code, pos in self.positions.items():
            p = close_prices.get(code)
            if p is not None and p == p:  # not NaN
                v += pos.qty * float(p)
            else:
                v += pos.qty * pos.cost_price  # 极端兜底：无价格时按成本估
        return v

    def total_value(self, close_prices: pd.Series) -> float:
        return self.cash + self.market_value(close_prices)

    def weights(self, close_prices: pd.Series) -> pd.Series:
        tv = self.total_value(close_prices)
        if tv <= 0:
            return pd.Series(dtype=float)
        w = {
            c: pos.qty * float(close_prices.get(c, pos.cost_price)) / tv
            for c, pos in self.positions.items()
        }
        return pd.Series(w)

    def snapshot(self, date, close_prices: pd.Series) -> None:
        self.daily.append(
            {
                "date": date,
                "cash": self.cash,
                "market_value": self.market_value(close_prices),
                "total_value": self.total_value(close_prices),
                "n_positions": len(self.positions),
            }
        )

    def nav_series(self) -> pd.Series:
        df = pd.DataFrame(self.daily).set_index("date")
        return df["total_value"] / self.init_cash
