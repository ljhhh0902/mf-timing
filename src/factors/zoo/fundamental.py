"""基本面因子（4 个）：BP、EP_TTM、ROE、SIZE。

时点纪律（防未来函数，报告与答辩要点）：
- 估值类（PB/PE/总市值）为日频披露值，当日可用；
- ROE 为年度值，按"报告期 + 4 个月"滞后（年报 4 月底前披露完毕），
  由数据层构建成日频矩阵 roe_pit 后传入。

因子定义为本组自研（对应课程 ch5 价值/质量因子与 FF 规模因子）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.factors.registry import FactorMeta, register


@register(
    FactorMeta(
        id="BP",
        theme="value",
        direction=1,
        columns_required=("pb",),
        min_warmup_bars=0,
        formula="1 / PB",
        desc="账面市值比：价值因子（ch5）",
    )
)
def bp(ctx: dict) -> pd.DataFrame:
    pb = ctx["pb"].where(ctx["pb"] > 0)
    return 1.0 / pb


@register(
    FactorMeta(
        id="EP_TTM",
        theme="value",
        direction=1,
        columns_required=("pe_ttm",),
        min_warmup_bars=0,
        formula="1 / PE(TTM)",
        desc="盈利收益率：价值因子（ch5）；负 PE（亏损股）置为缺失",
    )
)
def ep_ttm(ctx: dict) -> pd.DataFrame:
    pe = ctx["pe_ttm"].where(ctx["pe_ttm"] > 0)
    return 1.0 / pe


@register(
    FactorMeta(
        id="ROE",
        theme="quality",
        direction=1,
        columns_required=("roe_pit",),
        min_warmup_bars=0,
        formula="ROE(年度, 披露滞后4个月)",
        desc="净资产收益率：质量因子（ch5），PIT 滞后防未来函数",
    )
)
def roe(ctx: dict) -> pd.DataFrame:
    return ctx["roe_pit"]


@register(
    FactorMeta(
        id="SIZE",
        theme="size",
        direction=1,
        columns_required=("total_mv",),
        min_warmup_bars=0,
        formula="-ln(总市值)",
        desc="规模因子：小市值溢价（ch5 Fama-French SMB）",
    )
)
def size(ctx: dict) -> pd.DataFrame:
    return -np.log(ctx["total_mv"].where(ctx["total_mv"] > 0))
