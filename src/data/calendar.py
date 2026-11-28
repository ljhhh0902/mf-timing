"""交易日历：用沪深300指数的交易日作为日历基准。

指数有行情的日期即开市日，天然规避节假日与停牌日不一致的问题。
【自研】
"""

from __future__ import annotations

import pandas as pd


def build_calendar(index_df: pd.DataFrame) -> pd.DatetimeIndex:
    """从指数日线数据提取交易日历。"""
    idx = pd.DatetimeIndex(pd.to_datetime(index_df["date"]))
    return idx.sort_values().unique()


def rebalance_dates(
    calendar: pd.DatetimeIndex, freq: str = "monthly"
) -> pd.DatetimeIndex:
    """调仓日：每个自然月/周/季度的第一个交易日。

    月频与因子衰减周期（约 21 个交易日）匹配，换手与费用可控。
    """
    s = pd.Series(calendar, index=calendar)
    key = {
        "weekly": s.index.to_period("W"),
        "monthly": s.index.to_period("M"),
        "quarterly": s.index.to_period("Q"),
    }[freq]
    first = s.groupby(key).min()
    return pd.DatetimeIndex(first.values)
