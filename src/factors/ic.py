"""因子检验：RankIC / ICIR / 分层回测（课程 ch5A 横截面法）。

标签：t 日因子值 vs t+1 至 t+horizon 的累计收益（与月频调仓对齐，
且从 t+1 起算 —— 与引擎"次日开盘成交"的执行假设一致，防未来函数）。

RankIC 用"双排名后算 Pearson"等价 Spearman，向量化实现。
【借鉴】RankIC/ICIR/分层检验的口径参考 qlib contrib/eva/alpha.py；
【自研】全部计算与向量化实现。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def forward_return(close: pd.DataFrame, horizon: int = 21) -> pd.DataFrame:
    """t+1 买入持有至 t+1+horizon 的收益（与 T+1 执行对齐）。"""
    p1 = close.shift(-1)
    p2 = close.shift(-1 - horizon)
    return p2 / p1 - 1


def rank_ic_series(factor: pd.DataFrame, fwd_ret: pd.DataFrame) -> pd.Series:
    """逐日截面 Spearman 秩相关（先各自按日排名，再按日算 Pearson）。"""
    fr = factor.rank(axis=1)
    rr = fwd_ret.rank(axis=1)
    fc = fr.sub(fr.mean(axis=1), axis=0)
    rc = rr.sub(rr.mean(axis=1), axis=0)
    num = (fc * rc).sum(axis=1)
    den = np.sqrt((fc**2).sum(axis=1) * (rc**2).sum(axis=1))
    return (num / den.replace(0, np.nan)).dropna()


def ic_stats(ic: pd.Series, periods_per_year: int = 12) -> dict:
    """IC 摘要：均值 / ICIR（年化）/ IC>0 占比。

    口径说明（答辩常被追问，务必按这里解释）：
        输入的 ic 是**日频**截面 RankIC 序列（每个交易日一个值），
        但标签是未来 21 日收益、与月频调仓对齐，相邻交易日的 IC 高度重叠、
        并不是独立样本。因此本项目采用"月度等价"口径做年化：
            ICIR = mean(IC) / std(IC) × sqrt(12)
        即把日频 IC 序列当作月度信号的代理，用于**因子间横向比较与门槛筛选**。
        它不是"按 252 个独立交易日年化"的口径 —— 那样会因重叠样本高估 ICIR；
        若改用 sqrt(252)，所有因子 ICIR 会同比例放大，筛选门槛需重新标定，
        会改变因子入选名单与全部回测结果，故本项目保持 sqrt(12) 并在报告中注明。
    """
    ic = ic.dropna()
    if len(ic) < 12:
        return {"IC均值": np.nan, "ICIR": np.nan, "IC>0占比": np.nan, "样本数": len(ic)}
    std = ic.std(ddof=1)
    return {
        "IC均值": float(ic.mean()),
        "ICIR": float(ic.mean() / std * np.sqrt(periods_per_year)) if std > 0 else np.nan,
        "IC>0占比": float((ic > 0).mean()),
        "样本数": len(ic),
    }


def layered_nav(
    factor: pd.DataFrame,
    close: pd.DataFrame,
    rebalance_dates: pd.DatetimeIndex,
    n_groups: int = 5,
    horizon: int = 21,
) -> pd.DataFrame:
    """分层回测：每个调仓日按因子分 n_groups 组等权，持有一个 horizon。

    返回各组净值曲线（含交易成本前的理论值，用于检验单调性）。
    第 1 组应显著跑赢第 n 组，且组间收益单调 —— 因子有效的核心证据。
    """
    fwd = forward_return(close, horizon)
    group_rets: dict[int, list] = {g: [] for g in range(n_groups)}
    dates = []

    for dt in rebalance_dates:
        if dt not in factor.index:
            continue
        f = factor.loc[dt].dropna()
        r = fwd.loc[dt]
        if len(f) < n_groups * 5:
            continue
        groups = pd.qcut(f, n_groups, labels=False, duplicates="drop")
        dates.append(dt)
        for g in range(n_groups):
            codes = groups[groups == g].index
            group_rets[g].append(float(r[codes].mean()))

    nav = pd.DataFrame(
        {f"G{g+1}": (1 + pd.Series(v, index=dates)).cumprod() for g, v in group_rets.items()}
    )
    return nav
