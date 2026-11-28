"""引擎主循环（本项目答辩的核心一页）。

时序设计（借鉴 backtrader cerebro._runnext 的 data→broker→strategy 顺序，
代码自研）：

    for date in 交易日:
        1. broker.execute(date)        # 先用 date 开盘价撮合【昨日】提交的订单
        2. portfolio.snapshot(date)    # 按 date 收盘价记账
        3. if date 是调仓日:
               target = strategy.target_weights(date)   # 策略看 date 收盘数据
               broker.submit(target_to_orders(target))  # 只生成待执行单

策略在 t 日收盘后下的单必然在 t+1 日开盘成交 —— 未来函数在引擎结构上
不可能发生，不依赖策略自觉。
"""

from __future__ import annotations

import logging

import pandas as pd

from src.engine.broker import Broker, FeeModel
from src.engine.portfolio import Portfolio

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, cfg: dict, panel: dict[str, pd.DataFrame]):
        self.cfg = cfg
        self.panel = panel
        bt = cfg["backtest"]
        self.portfolio = Portfolio(bt["init_cash"], t_plus_1=bt.get("t_plus_1", True))
        self.broker = Broker(
            FeeModel(bt["fee"]),
            lot_size=bt.get("lot_size", 100),
            limit_locked=bt.get("limit_locked", True),
        )
        # 估值收盘价：停牌日前向填充（交易禁用由 suspended 掩码控制）
        self.close_ff = panel["close"].ffill()
        self.prev_close = self.close_ff.shift(1)

    def run(
        self,
        strategy,
        start: str,
        end: str,
        rebalance_dates: pd.DatetimeIndex,
    ) -> dict:
        cal = self.close_ff.index
        start_ts, end_ts = pd.to_datetime(start), pd.to_datetime(end)
        window = cal[(cal >= start_ts) & (cal <= end_ts)]
        rebal_set = set(rebalance_dates)

        for i, date in enumerate(window):
            # 1) 撮合昨日订单
            self.broker.execute(
                date,
                self.panel["open"].loc[date],
                self.prev_close.loc[date],
                self.panel["suspended"].loc[date],
                self.portfolio,
            )
            # 2) 收盘记账
            close_p = self.close_ff.loc[date]
            self.portfolio.snapshot(date, close_p)
            # 3) 调仓日：策略出目标权重 → 转订单挂起（次日成交）
            if date in rebal_set and i < len(window) - 1:
                target_w = strategy.target_weights(date)
                if target_w is not None and len(target_w) > 0:
                    orders = self.broker.target_to_orders(
                        target_w, self.portfolio, date, close_p
                    )
                    self.broker.submit(orders)
                    log.info(
                        "%s rebalance: %d orders, nav=%.4f",
                        date.date(), len(orders), self.portfolio.total_value(close_p) / self.portfolio.init_cash,
                    )

        fills = pd.DataFrame([f.__dict__ for f in self.broker.fills])
        return {
            "nav": self.portfolio.nav_series(),
            "daily": pd.DataFrame(self.portfolio.daily).set_index("date"),
            "fills": fills,
            "final_value": self.portfolio.total_value(self.close_ff.loc[window[-1]]),
        }
