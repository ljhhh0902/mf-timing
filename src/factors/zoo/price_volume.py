"""量价因子（3 个）：短期反转、中期动量、低波动。

全部只用收盘价派生，无财务数据依赖，可离线单测。
因子定义为本组自研（经典构造，对应课程 ch3/ch5 方法）。
"""

from __future__ import annotations

import pandas as pd

from src.factors.registry import FactorMeta, register


@register(
    FactorMeta(
        id="REV20",
        theme="reversal",
        direction=1,
        columns_required=("close",),
        min_warmup_bars=20,
        formula="-(close_t / close_{t-20} - 1)",
        desc="20日短期反转：A股短期反转效应强（ch5 动量/反转，ch3 反转指标）",
    )
)
def rev20(ctx: dict) -> pd.DataFrame:
    close = ctx["close"]
    return -(close / close.shift(20) - 1)


@register(
    FactorMeta(
        id="MOM60",
        theme="momentum",
        direction=1,
        columns_required=("close",),
        min_warmup_bars=60,
        formula="close_{t-5} / close_{t-60} - 1",
        desc="60日动量（剔除最近5日，规避短期反转污染，ch5 动量因子）",
    )
)
def mom60(ctx: dict) -> pd.DataFrame:
    close = ctx["close"]
    return close.shift(5) / close.shift(60) - 1


@register(
    FactorMeta(
        id="VOL60",
        theme="lowvol",
        direction=1,
        columns_required=("close",),
        min_warmup_bars=61,
        formula="-std(daily_ret, 60)",
        desc="60日波动率取负：低波动溢价（ch4 低Beta防御性择股案例）",
    )
)
def vol60(ctx: dict) -> pd.DataFrame:
    ret = ctx["close"].pct_change()
    return -ret.rolling(60).std()
