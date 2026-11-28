"""图表模块（展示层）。

设计原则：
    1. 只接收「净值序列 / 成交记录」这类纯数据，不 import 引擎或策略代码 ——
       保证展示层与计算层解耦，图表可以在 notebook 里单独复用；
    2. 每张图对应作业的一个硬性要求：
         nav_vs_benchmark  归一化净值对比（策略 vs 沪深300，均从 1.0 起算）
         drawdown          回撤填充图
         monthly_heatmap   月度收益热力图
         ic_series         因子 IC 序列与累计 IC
         layered_nav       分层回测 5 组净值（因子单调性）
    3. 中文字体在 Windows 下自动选择（微软雅黑/黑体），避免图上出现方块。
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # 无界面后端：服务器/脚本环境也能出图
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib import font_manager

# ---------------------------------------------------------------- 全局样式

# 中文字体候选：Windows 自带；找不到则退回默认（会显示方块，但不影响数值）
_FONT_CANDIDATES = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Arial Unicode MS"]


def _setup_style() -> None:
    """初始化绘图样式：中文字体、负号、网格、配色。"""
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in _FONT_CANDIDATES:
        if name in installed:
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False   # 负号正常显示
    plt.rcParams["figure.dpi"] = 130
    plt.rcParams["axes.grid"] = True
    plt.rcParams["grid.alpha"] = 0.25
    plt.rcParams["axes.spines.top"] = False
    plt.rcParams["axes.spines.right"] = False


_setup_style()

COLOR_STRAT = "#1f6feb"   # 策略：蓝
COLOR_BENCH = "#8b949e"   # 基准：灰
COLOR_BUY = "#d1242f"     # 买入：红（A股习惯：红涨）
COLOR_SELL = "#1a7f37"    # 卖出：绿


def _ensure_dir(path: str | Path) -> Path:
    """确保输出目录存在，返回 Path。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _normalize(s: pd.Series) -> pd.Series:
    """归一化到 1.0 起算（作业要求：策略与基准都从 1.0 开始）。"""
    s = s.dropna().sort_index()
    return s / s.iloc[0]


# ---------------------------------------------------------------- 净值对比图


def plot_nav_vs_benchmark(
    strategy_nav: pd.Series,
    bench_nav: pd.Series,
    out_path: str | Path,
    title: str = "策略 vs 沪深300：归一化净值",
    trades: pd.DataFrame | None = None,
    in_sample_end: str | None = None,
) -> Path:
    """归一化净值对比图（作业硬性要求）。

    参数：
        strategy_nav  策略净值序列（起点 1.0）
        bench_nav     基准净值序列
        trades        成交明细（含 date / side 两列）；传入则在净值曲线上标注买卖点
        in_sample_end 样本内截止日；传入则画一条竖线分隔样本内/样本外
    """
    nav = _normalize(strategy_nav)
    bench = _normalize(bench_nav.reindex(nav.index).ffill().dropna())

    fig, ax = plt.subplots(figsize=(11, 5.2))
    ax.plot(nav.index, nav.values, color=COLOR_STRAT, lw=1.8, label="策略净值")
    ax.plot(bench.index, bench.values, color=COLOR_BENCH, lw=1.4, label="沪深300（基准）")

    # 买卖点：按交易日聚合，净买入画红色上三角，净卖出画绿色下三角
    if trades is not None and len(trades) > 0:
        t = trades.copy()
        t["date"] = pd.to_datetime(t["date"])
        # 用成交股数方向判断净买卖（买为正、卖为负）
        t["signed"] = np.where(t["side"] == "buy", t["qty"], -t["qty"])
        net = t.groupby("date")["signed"].sum()
        buy_days = net[net > 0].index.intersection(nav.index)
        sell_days = net[net < 0].index.intersection(nav.index)
        ax.scatter(
            buy_days, nav.reindex(buy_days), marker="^", s=26,
            color=COLOR_BUY, zorder=5, label="净买入日",
        )
        ax.scatter(
            sell_days, nav.reindex(sell_days), marker="v", s=26,
            color=COLOR_SELL, zorder=5, label="净卖出日",
        )

    # 样本内/样本外分界线
    if in_sample_end:
        split = pd.to_datetime(in_sample_end)
        if nav.index[0] <= split <= nav.index[-1]:
            ax.axvline(split, color="#bf8700", ls="--", lw=1.2, alpha=0.9)
            ax.text(split, ax.get_ylim()[1], " 样本内 | 样本外", va="top",
                    color="#bf8700", fontsize=9)

    # 终点标注累计收益，方便一眼读出结论
    ax.annotate(
        f"{nav.iloc[-1]:.2f}x",
        xy=(nav.index[-1], nav.iloc[-1]), xytext=(6, 0),
        textcoords="offset points", color=COLOR_STRAT, fontsize=9, va="center",
    )
    ax.annotate(
        f"{bench.iloc[-1]:.2f}x",
        xy=(bench.index[-1], bench.iloc[-1]), xytext=(6, 0),
        textcoords="offset points", color=COLOR_BENCH, fontsize=9, va="center",
    )

    ax.set_title(title, fontsize=13)
    ax.set_ylabel("净值（起点 = 1.0）")
    ax.legend(loc="upper left", frameon=False)
    fig.tight_layout()
    p = _ensure_dir(out_path)
    fig.savefig(p)
    plt.close(fig)
    return p


# ---------------------------------------------------------------- 回撤图


def plot_drawdown(
    strategy_nav: pd.Series,
    bench_nav: pd.Series,
    out_path: str | Path,
    title: str = "回撤对比",
) -> Path:
    """回撤填充图：策略与基准的历史回撤（负值）。"""

    def _dd(nav: pd.Series) -> pd.Series:
        nav = nav.dropna().sort_index()
        # 前置 1.0 起点，处理首期即亏损的情况
        phantom = pd.Series({nav.index[0] - pd.Timedelta(days=1): 1.0})
        nav = pd.concat([phantom, nav])
        return (nav / nav.cummax() - 1) * 100

    dd_s = _dd(strategy_nav)
    dd_b = _dd(bench_nav.reindex(dd_s.index).ffill().dropna())

    fig, ax = plt.subplots(figsize=(11, 3.8))
    ax.fill_between(dd_b.index, dd_b.values, 0, color=COLOR_BENCH, alpha=0.35, label="沪深300")
    ax.fill_between(dd_s.index, dd_s.values, 0, color=COLOR_STRAT, alpha=0.45, label="策略")
    ax.plot(dd_s.index, dd_s.values, color=COLOR_STRAT, lw=1.0)

    # 标注策略最大回撤点
    trough = dd_s.idxmin()
    ax.scatter([trough], [dd_s.min()], color=COLOR_STRAT, s=24, zorder=5)
    ax.annotate(
        f"最大回撤 {dd_s.min():.1f}%",
        xy=(trough, dd_s.min()), xytext=(8, -2), textcoords="offset points",
        fontsize=9, color=COLOR_STRAT,
    )

    ax.set_title(title, fontsize=13)
    ax.set_ylabel("回撤（%）")
    ax.legend(loc="lower left", frameon=False)
    fig.tight_layout()
    p = _ensure_dir(out_path)
    fig.savefig(p)
    plt.close(fig)
    return p


# ---------------------------------------------------------------- 月度热力图


def plot_monthly_heatmap(
    nav: pd.Series,
    out_path: str | Path,
    title: str = "月度收益率热力图",
) -> Path:
    """月度收益热力图：行=年份，列=月份，单元格=当月收益（%）。"""
    nav = nav.dropna().sort_index()
    monthly = nav.resample("ME").last().pct_change().dropna()  # 月末收益
    if monthly.empty:
        return _ensure_dir(out_path)

    table = pd.DataFrame(
        {
            "year": monthly.index.year,
            "month": monthly.index.month,
            "ret": monthly.values * 100,
        }
    ).pivot(index="year", columns="month", values="ret")

    # 补齐 1-12 月，避免热力图列数不一致
    table = table.reindex(columns=range(1, 13))

    fig, ax = plt.subplots(figsize=(10, max(2.6, 0.42 * len(table) + 1.4)))
    vmax = np.nanmax(np.abs(table.values)) or 1.0
    im = ax.imshow(table.values, cmap="RdYlGn", aspect="auto", vmin=-vmax, vmax=vmax)

    ax.set_xticks(range(12))
    ax.set_xticklabels([f"{m}月" for m in range(1, 13)])
    ax.set_yticks(range(len(table.index)))
    ax.set_yticklabels(table.index.astype(int))

    # 单元格数值标注
    for i in range(table.shape[0]):
        for j in range(table.shape[1]):
            v = table.values[i, j]
            if not np.isnan(v):
                ax.text(j, i, f"{v:.1f}", ha="center", va="center",
                        fontsize=7.5, color="#222")

    ax.set_title(title, fontsize=13)
    ax.grid(False)
    fig.colorbar(im, ax=ax, shrink=0.8, label="月收益（%）")
    fig.tight_layout()
    p = _ensure_dir(out_path)
    fig.savefig(p)
    plt.close(fig)
    return p


# ---------------------------------------------------------------- 因子 IC 图


def plot_ic(
    ic_series: pd.Series,
    out_path: str | Path,
    factor_name: str = "factor",
    in_sample_end: str | None = None,
) -> Path:
    """IC 序列图：上图为逐期 RankIC 柱状，下图为累计 IC 曲线。

    累计 IC 单调上行代表因子方向稳定；若长期走平，说明因子可能已失效。
    """
    ic = ic_series.dropna().sort_index()
    if ic.empty:
        return _ensure_dir(out_path)

    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 5.2), sharex=True,
        gridspec_kw={"height_ratios": [2, 1]},
    )
    colors = np.where(ic.values >= 0, COLOR_BUY, COLOR_SELL)
    ax1.bar(ic.index, ic.values, color=colors, width=12, alpha=0.75)
    ax1.axhline(0, color="#444", lw=0.8)
    ax1.axhline(ic.mean(), color="#bf8700", ls="--", lw=1.1,
                label=f"IC 均值 {ic.mean():.3f}")
    ax1.set_ylabel("RankIC")
    ax1.set_title(f"{factor_name} 因子 IC 表现（ICIR={ic.mean() / ic.std(ddof=1) * np.sqrt(12):.2f}）",
                  fontsize=12)
    ax1.legend(frameon=False, loc="upper left")

    ax2.plot(ic.index, ic.cumsum().values, color=COLOR_STRAT, lw=1.5)
    ax2.axhline(0, color="#444", lw=0.8)
    ax2.set_ylabel("累计 IC")

    if in_sample_end:
        split = pd.to_datetime(in_sample_end)
        for ax in (ax1, ax2):
            ax.axvline(split, color="#bf8700", ls="--", lw=1.0, alpha=0.9)
        ax1.text(split, ax1.get_ylim()[1], " 样本内 | 样本外", va="top",
                 color="#bf8700", fontsize=8.5)

    fig.tight_layout()
    p = _ensure_dir(out_path)
    fig.savefig(p)
    plt.close(fig)
    return p


# ---------------------------------------------------------------- 分层净值


def plot_layered_nav(
    layered: pd.DataFrame,
    out_path: str | Path,
    title: str = "因子分层回测（G1 得分最低 → G5 得分最高）",
) -> Path:
    """分层净值图：检验因子单调性（G5 应显著跑赢 G1）。"""
    if layered is None or len(layered) == 0:
        return _ensure_dir(out_path)

    fig, ax = plt.subplots(figsize=(10, 4.6))
    cmap = plt.get_cmap("viridis")
    for i, col in enumerate(layered.columns):
        ax.plot(layered.index, layered[col].values,
                color=cmap(i / max(len(layered.columns) - 1, 1)),
                lw=1.6, label=col)
    ax.set_title(title, fontsize=12)
    ax.set_ylabel("净值")
    ax.legend(frameon=False, ncol=len(layered.columns), loc="upper left")
    fig.tight_layout()
    p = _ensure_dir(out_path)
    fig.savefig(p)
    plt.close(fig)
    return p
