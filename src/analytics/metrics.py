"""绩效指标（口径借鉴 quantstats stats.py，代码自研）。

约定：
- nav 为归一化净值序列；整段回测通常从 1.0 起算，
  分段统计（样本内/样本外）请先把该段净值重新归一化到 1.0；
- 年化因子 252；夏普 rf=0；最大回撤返回非正数。

关于"前置 1.0 起点"：
    quantstats 用 phantom baseline 处理"首期即亏损"（净值序列第一个点已经 <1）。
    这里把它改成可选参数 assume_inception，默认关闭。
    原因：分段统计时 nav 的起点是某个中间净值（例如 1.84），若无条件前置 1.0，
    会把"1.0 → 1.84"误算成一个 +84% 的首日收益，导致分段年化严重虚高。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PERIODS = 252


def _to_returns(nav: pd.Series, assume_inception: bool = False) -> pd.Series:
    """净值 → 日收益率序列。

    参数:
        nav: 净值序列（要求为正）
        assume_inception:
            True  表示 nav 的第一行是"成立后第一天"，若其值不等于 1.0，
                  则在前方补一个 1.0 的虚拟起点，使首期亏损被正确计入；
            False（默认）不做任何补点，适合分段净值（起点不是 1.0 的场景）。
    """
    nav = nav.dropna().sort_index()
    if assume_inception and len(nav) and abs(float(nav.iloc[0]) - 1.0) > 1e-9:
        phantom = pd.Series({nav.index[0] - pd.Timedelta(days=1): 1.0})
        nav = pd.concat([phantom, nav]).sort_index()
    return nav.pct_change().dropna()


def cumulative_return(nav: pd.Series) -> float:
    return float(nav.dropna().iloc[-1] / nav.dropna().iloc[0] - 1)


def cagr(nav: pd.Series) -> float:
    """几何年化：gross^(252/n) - 1，gross = (1+r).prod()；gross≤0（爆仓）返回 NaN。"""
    r = _to_returns(nav)
    n = len(r)
    if n == 0:
        return np.nan
    gross = float((1 + r).prod())
    if gross <= 0:
        return np.nan
    return gross ** (PERIODS / n) - 1


def annual_volatility(nav: pd.Series) -> float:
    return float(_to_returns(nav).std(ddof=1) * np.sqrt(PERIODS))


def sharpe(nav: pd.Series, rf: float = 0.0) -> float:
    """mean(r - rf/252) / std(r, ddof=1) * sqrt(252)"""
    r = _to_returns(nav) - rf / PERIODS
    s = r.std(ddof=1)
    if s == 0 or np.isnan(s):
        return np.nan
    return float(r.mean() / s * np.sqrt(PERIODS))


def sortino(nav: pd.Series, rf: float = 0.0) -> float:
    r = _to_returns(nav) - rf / PERIODS
    downside = r[r < 0].std(ddof=1)
    if downside == 0 or np.isnan(downside):
        return np.nan
    return float(r.mean() / downside * np.sqrt(PERIODS))


def drawdown_series(nav: pd.Series, assume_inception: bool = False) -> pd.Series:
    """回撤序列 = 净值 / 历史最高净值 - 1（返回非正数）。

    参数 assume_inception 含义同 _to_returns：
    仅当传入的是"从 1.0 起算的完整回测净值"且首行已亏损时才需要置 True；
    分段净值请保持默认 False，否则会凭空插入一个 1.0 高点、影响回撤计算。
    """
    nav = nav.dropna().sort_index()
    if assume_inception and len(nav) and abs(float(nav.iloc[0]) - 1.0) > 1e-9:
        phantom = pd.Series({nav.index[0] - pd.Timedelta(days=1): 1.0})
        nav = pd.concat([phantom, nav]).sort_index()
    return nav / nav.cummax() - 1


def max_drawdown(nav: pd.Series, assume_inception: bool = False) -> float:
    """最大回撤（非正数）。"""
    dd = drawdown_series(nav, assume_inception=assume_inception)
    return float(dd.min()) if len(dd) else np.nan


def calmar(nav: pd.Series) -> float:
    mdd = abs(max_drawdown(nav))
    if mdd == 0:
        return np.nan
    return float(cagr(nav) / mdd)


def excess_stats(strategy_nav: pd.Series, bench_nav: pd.Series) -> dict:
    """相对基准的超额与信息比率。"""
    rs = _to_returns(strategy_nav)
    rb = _to_returns(bench_nav)
    ex = (rs - rb).dropna()
    te = ex.std(ddof=1) * np.sqrt(PERIODS)
    ann_ex = ex.mean() * PERIODS
    ir = ann_ex / te if te > 0 else np.nan
    return {
        "年化超额": float(ann_ex),
        "跟踪误差": float(te),
        "信息比率": float(ir),
    }


def perf_stats(nav: pd.Series, bench_nav: pd.Series | None = None) -> dict:
    out = {
        "累计收益率": cumulative_return(nav),
        "年化收益率": cagr(nav),
        "年化波动率": annual_volatility(nav),
        "最大回撤": max_drawdown(nav),
        "夏普比率": sharpe(nav),
        "Sortino": sortino(nav),
        "Calmar": calmar(nav),
    }
    if bench_nav is not None:
        out.update(excess_stats(nav, bench_nav))
        out["基准累计收益"] = cumulative_return(bench_nav)
        out["基准年化"] = cagr(bench_nav)
        out["基准最大回撤"] = max_drawdown(bench_nav)
        out["基准夏普"] = sharpe(bench_nav)
    return out


_PCT_ROWS = {
    "累计收益率", "年化收益率", "年化波动率", "最大回撤",
    "年化超额", "跟踪误差", "基准累计收益", "基准年化", "基准最大回撤",
}


def perf_stats_table(nav: pd.Series, bench_nav: pd.Series | None = None) -> pd.DataFrame:
    """格式化为报告用表格（直接构造字符串列，避免对 float 列就地赋值）。"""
    s = perf_stats(nav, bench_nav)
    rows = {}
    for k, v in s.items():
        if v is None or (isinstance(v, float) and np.isnan(v)):
            rows[k] = "-"
        elif k in _PCT_ROWS:
            rows[k] = f"{v:.2%}"
        else:
            rows[k] = f"{v:.3f}"
    return pd.DataFrame(rows, index=["策略"]).T
