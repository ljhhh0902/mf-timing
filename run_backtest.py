"""CLI 入口：一次运行完成「回测 + 指标 + 全套图表 + 因子检验报告」。

用法：
    python run_backtest.py                      # 正式回测（多因子选股，默认关闭择时）
    python run_backtest.py --smoke              # 5 只股票买入持有冒烟（工程自检，输出到 reports_smoke/）

产出（正式模式写 reports/，冒烟模式写 reports_smoke/，两者互不覆盖）：
    nav.csv / daily.csv / fills.csv      原始结果（净值、每日账户、成交明细）
    metrics.csv                          指标表（策略 vs 基准）
    ic_summary.csv                       因子 IC 检验摘要（样本内）
    figures/nav.png                      归一化净值对比（含买卖点、样本内外分界）
    figures/drawdown.png                 回撤对比
    figures/monthly.png                  月度收益热力图
    figures/ic_<因子>.png                各入选因子 IC 序列
    figures/layered_<因子>.png           各入选因子分层回测
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).parent))

from src.analytics import plots                       # 图表模块
from src.analytics.metrics import perf_stats, perf_stats_table
from src.data.calendar import rebalance_dates
from src.data.loader import DataLoader
from src.engine.engine import Engine
from src.strategy.base import BuyHoldStrategy

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
)
log = logging.getLogger("run")


def bench_nav(loader: DataLoader, start: str, end: str) -> pd.Series:
    """基准净值（沪深300），与回测区间对齐，起点归一化到 1.0。"""
    idx = loader.load_index().set_index("date")["close"]
    win = idx[(idx.index >= pd.to_datetime(start)) & (idx.index <= pd.to_datetime(end))]
    return win / win.iloc[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="configs/default.yaml")
    # --smoke：工程自检开关。开启后不做任何因子计算，只拿池内 5 只股票做等权
    #          买入持有，用于在 1 分钟内验证「数据 → 撮合 → 记账 → 指标/图表」
    #          整条链路是否正常。它检验的是引擎，不是策略业绩。
    ap.add_argument("--smoke", action="store_true", help="5 只股票买入持有冒烟测试")
    # --timing：消融实验用。强制开启择时（覆盖配置中的 enabled=false），
    #           用于复现"择时是否真的加分"的对比实验，结果单独放一个输出目录。
    ap.add_argument("--timing", action="store_true", help="消融实验：强制开启择时")
    # --out：输出目录。默认值按模式自动选择（见下方解析后的赋值）：
    #        正式回测 → reports/，冒烟测试 → reports_smoke/。
    #        这样设计是为了防止「跑一次 --smoke 就把正式回测结果覆盖成
    #        5 只股票买入持有的数字」（这是本项目实际踩过的坑）。
    ap.add_argument(
        "--out", default=None,
        help="结果输出目录（默认：正式 reports/，冒烟 reports_smoke/）",
    )
    # 以下三个参数只用于**样本内**参数实验（报告里的"参数与样本处理"一节），
    # 不传则完全使用 configs/default.yaml 的设置。
    ap.add_argument("--end", default=None, help="覆盖回测结束日（做样本内实验时用）")
    ap.add_argument("--top-pct", type=float, default=None, help="覆盖选股比例（如 0.3）")
    ap.add_argument(
        "--combine-method", choices=["equal", "icir"], default=None,
        help="覆盖因子合成方式",
    )
    args = ap.parse_args()

    # 输出目录的默认值按模式区分：
    #   冒烟测试绝不能写进 reports/，否则 nav/fills/metrics/figures 会被
    #   5 只股票的工程自检结果覆盖，导致仓库里的正式成果失真。
    if args.out is None:
        args.out = "reports_smoke" if args.smoke else "reports"

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    if args.timing:
        # 只改内存中的配置，不修改磁盘上的配置文件，保证实验可追溯
        cfg["timing"]["enabled"] = True
        log.info("消融实验：已强制开启择时")
    if args.end:
        cfg["data"]["end"] = args.end
        log.info("参数实验：回测结束日覆盖为 %s", args.end)
    if args.top_pct:
        cfg["combine"]["top_pct"] = args.top_pct
        log.info("参数实验：选股比例覆盖为 %.0f%%", args.top_pct * 100)
    if args.combine_method:
        cfg["combine"]["method"] = args.combine_method
        log.info("参数实验：因子合成方式覆盖为 %s", args.combine_method)
    start, end = cfg["data"]["start"], cfg["data"]["end"]
    out_dir = Path(args.out)
    fig_dir = out_dir / "figures"
    out_dir.mkdir(exist_ok=True)
    fig_dir.mkdir(parents=True, exist_ok=True)

    # ==================== ① 数据层：加载行情面板 ====================
    # 说明：panel 是 dict[字段] = date×stock 矩阵，另含 suspended/listed_ok 两个掩码。
    #       数据层内部已处理复权、停牌、上市天数与质量校验，上层不再关心数据来源。
    loader = DataLoader(cfg)

    # ==================== ② 计算层：组装策略（因子 → 信号） ====================
    if args.smoke:
        # -------------------- 冒烟测试分支 --------------------
        # 为什么这么设计：
        #   1. 只取前 5 只股票：数据量最小，拉取/对齐的边界问题能快速暴露；
        #   2. 用买入持有：策略行为完全可预期，出问题时一定是引擎而非策略的锅；
        #   3. 复用正式的引擎与指标代码：冒烟通过 = 正式回测的骨架也没问题。
        #
        # 冒烟通过的判定标准（人工核对，四条都满足才算引擎正确）：
        #   ① 第一个调仓日出现约 5 笔买入成交，之后不应再有卖出成交；
        #      （若少于 5 笔，通常是被停牌/一字涨停规则正确拒单，属正常）
        #   ② 建仓次日现金接近 0，残差应等于「整手取整的零头 + 佣金/过户费」；
        #   ③ 期末净值 ≈ 这 5 只股票等权买入持有的理论净值（只差交易费用）；
        #   ④ 不应出现"当日买入当日卖出"的成交（T+1 生效）。
        #
        # 注意：冒烟结果只是工程验证，不能当作策略业绩写进技术报告。
        codes = loader.get_universe(limit=5)          # 只取池内前 5 只，减少数据量
        log.info("smoke universe: %s", codes)
        panel = loader.get_panel(["open", "close", "volume", "amount"], start, end, codes)
        strategy = BuyHoldStrategy(codes, n=5)        # 等权买入持有，见 strategy/base.py
    else:
        # -------------------- 正式回测分支 --------------------
        # 全池 300 只 + 多因子选股 + 择时；策略内部会做因子预处理与样本内 IC 筛选
        from src.strategy.mf_strategy import MFStrategy

        codes = loader.get_universe()
        panel = loader.get_panel(["open", "close", "volume", "amount"], start, end, codes)
        strategy = MFStrategy(cfg, loader, panel)

    # ==================== ③ 回测层：撮合与记账 ====================
    # 调仓日按配置频率（默认月频）取每个自然周期的第一个交易日；
    # 引擎内部保证"t 日出信号、t+1 开盘成交"，冒烟与正式回测走同一套时序。
    rebal = rebalance_dates(loader.calendar, cfg["combine"]["rebalance"])
    engine = Engine(cfg, panel)
    result = engine.run(strategy, start, end, rebal)

    # ==================== ④ 展示层：结果落盘与指标 ====================
    # 注意：以下代码只消费 result 里的净值与成交记录，
    #       不修改任何持仓/订单状态 —— 展示与回测互不影响。
    result["nav"].to_csv(out_dir / "nav.csv")
    result["daily"].to_csv(out_dir / "daily.csv")
    if len(result["fills"]):
        result["fills"].to_csv(out_dir / "fills.csv", index=False)

    # ---------------- 指标表（④ 展示层：指标口径见 analytics/metrics.py） ----------------
    bnav = bench_nav(loader, start, end)
    table = perf_stats_table(result["nav"], bnav)
    table.to_csv(out_dir / "metrics.csv")
    print("\n===== 回测结果 =====")
    print(table.to_string())

    # 主要指标单独存 JSON，方便后面 Streamlit / 报告直接读取
    stats = perf_stats(result["nav"], bnav)
    (out_dir / "metrics.json").write_text(
        json.dumps({k: (None if pd.isna(v) else float(v)) for k, v in stats.items()},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # ---------------- 图表（展示层，只吃净值与成交） ----------------
    # 这三张图两种模式都会生成：冒烟模式用于确认图表链路正常（数值本身无业务含义），
    # 正式模式则是作业要求的「归一化净值曲线 + 关键买卖点」等结果材料。
    in_end = cfg["sample"]["in_sample_end"]
    trades = result["fills"] if len(result["fills"]) else None
    plots.plot_nav_vs_benchmark(
        result["nav"], bnav, fig_dir / "nav.png",
        trades=trades, in_sample_end=in_end,
    )
    plots.plot_drawdown(result["nav"], bnav, fig_dir / "drawdown.png")
    plots.plot_monthly_heatmap(result["nav"], fig_dir / "monthly.png")

    # ---------------- 因子检验结果（仅多因子模式） ----------------
    # 冒烟模式用的是 BuyHoldStrategy，没有 IC/分层数据，所以这里显式跳过；
    # 用 hasattr 做二次保险，避免以后更换策略实现时这里报 AttributeError。
    if not args.smoke and hasattr(strategy, "ic_report"):
        ic_df = pd.DataFrame(strategy.ic_report).T
        # 「是否入选」作为新增列（不能作为新行：行需要与列数对齐，容易出错）
        ic_df["入选"] = ["✓" if fid in strategy.selected else "" for fid in ic_df.index]
        ic_df.to_csv(out_dir / "ic_summary.csv")
        print("\n===== 因子 IC 检验（样本内） =====")
        print(ic_df.round(4).to_string())

        # 每个入选因子一张 IC 图 + 一张分层图
        for fid in strategy.selected:
            plots.plot_ic(
                strategy.ic_series[fid], fig_dir / f"ic_{fid}.png",
                factor_name=fid, in_sample_end=in_end,
            )
            if fid in strategy.layered:
                plots.plot_layered_nav(
                    strategy.layered[fid], fig_dir / f"layered_{fid}.png",
                    title=f"{fid} 分层回测（G1 低分 → G5 高分）",
                )

    print(f"\n成交笔数: {len(result['fills'])}  期末净值: {result['nav'].iloc[-1]:.4f}")
    print(f"结果目录: {out_dir.resolve()}")
    print(f"图表目录: {fig_dir.resolve()}")


if __name__ == "__main__":
    main()
    
