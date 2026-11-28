"""订单对象。

只用市价单（次日开盘价成交）；side: buy/sell；status 记录生命周期，
便于成交明细落盘与答辩时展示订单流转。
【自研】
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderStatus(str, Enum):
    CREATED = "created"      # t 日收盘后生成（待执行）
    FILLED = "filled"        # t+1 开盘已成交
    REJECTED = "rejected"    # 拒单：现金不足 / 停牌 / 一字涨跌停 / 非整手余量


@dataclass
class Order:
    code: str
    side: Side
    qty: int                     # 股数（已按整手处理）
    created_date: object         # 生成日（信号日）
    status: OrderStatus = OrderStatus.CREATED
    fill_date: object = None
    fill_price: float = 0.0
    fee: float = 0.0
    reason: str = ""             # 拒单原因

    @property
    def amount(self) -> float:
        return self.qty * self.fill_price


@dataclass
class Fill:
    """一笔成交记录（落盘用）。"""
    date: object
    code: str
    side: str
    qty: int
    price: float
    amount: float
    fee: float
    cash_after: float
    note: str = field(default="")
