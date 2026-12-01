"""MF-Timing Web 应用（Streamlit）。

定位：
    这是"带后端的 Web 应用"——点击「运行回测」后由 app/backend.py 调用真实的
    回测引擎现场计算，不是预先渲染好的静态页面。

参数策略（重要）：
    参数分两类，处理方式不同：

    1) 策略参数（只读）：因子集合、入选门槛、合成方式、选股比例、单票上限、
       调仓频率、择时开关、回测区间。这些已由样本内消融实验确定并冻结，
       侧边栏只做展示。原因：现场改这些等于换了一个策略，页面结果会与
       README/技术报告对不上。需要做这类对比实验时走命令行入口
       （如 python run_backtest.py --top-pct 0.30 --out reports/ablation_top30）。

    2) 执行环境（可调）：初始资金、佣金、印花税、滑点。这四项是**券商条件**，
       不改变因子、排序、调仓中的任何一步，只影响记账基数与交易成本，
       因此解冻不会"改变策略"。它们用于回答"佣金提高一倍会怎样"这类
       成本敏感性/稳健性问题，是答辩现场证明"真实内核"最直观的入口。

    触发方式：
        页面不自动计算，需在侧边栏点击「运行回测」。
        界面会明确提示当前是否为报告默认配置（非默认时进入"实验室模式"）。

页面结构（5 个标签页）：
    1. 回测概览：归一化净值对比 + 回撤 + 月度热力图 + 分段绩效表
    2. 因子检验：样本内 IC 表 + 全样本 IC 曲线 + 分层回测
    3. 持仓与交易：期末持仓、成交明细、换手统计
    4. 收益归因：三层分解 + CAPM/FF3 回归
    5. 数据与说明：数据覆盖情况 + 策略口径与局限性说明

运行方式：
    streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

# 让 `streamlit run app/streamlit_app.py` 能 import 到项目根目录下的 src/
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import backend  # noqa: E402
from src.analytics.metrics import perf_stats  # noqa: E402

# ---------------------------------------------------------------- 页面基础设置

st.set_page_config(
    page_title="MF-Timing | A股多因子选股回测",
    page_icon="📈",
    layout="wide",
)

# 统一的配色（与 matplotlib 出图保持一致，答辩时视觉统一）
C_STRAT = "#1f6feb"
C_BENCH = "#8b949e"
C_EQ = "#bf8700"
C_BUY = "#d1242f"
C_SELL = "#1a7f37"


# ---------------------------------------------------------------- 侧边栏参数


def sidebar_params() -> tuple[backend.BacktestRequest, bool]:
    """渲染侧边栏：策略参数只读展示 + 执行环境可调 + 运行按钮。

    为什么这样切分（答辩口径）：
        策略参数（因子集合、选股比例、调仓频率、择时开关等）是在样本内
        由消融实验确定的，现场改动等于换成另一个策略，会让页面数字与
        README / 技术报告对不上，因此冻结为只读。

        执行环境（初始资金、佣金、印花税、滑点）属于**券商条件**，
        不参与因子计算、排序和调仓的任何一个环节，只改变记账基数与
        交易成本。解冻它们不构成"改变策略"，只用于成本敏感性分析。

    实现细节：
        只读区的展示值取自 build_config(req)，即"实际送进回测引擎的配置"，
        而不是手写常量，避免界面显示与真实执行参数出现偏差。

    返回：
        (req, run_clicked)
        req          本次要执行的请求（策略参数为默认，执行环境为界面值）
        run_clicked  用户是否点击了「运行回测」
    """
    req = backend.BacktestRequest()      # 默认值 = 最终冻结的策略参数
    cfg = backend.build_config(req)      # 实际生效配置（请求覆盖 + yaml 基线）

    # 枚举值翻译成中文，避免界面出现 equal / monthly 这类英文代号
    combine_cn = {"equal": "等权", "icir": "ICIR 加权"}.get(
        cfg["combine"]["method"], cfg["combine"]["method"]
    )
    rebalance_cn = {"monthly": "月频", "weekly": "周频", "quarterly": "季频"}.get(
        cfg["combine"]["rebalance"], cfg["combine"]["rebalance"]
    )
    timing_cn = "开启" if cfg["timing"]["enabled"] else "关闭"
    fee = cfg["backtest"]["fee"]

    st.sidebar.title("回测参数")
    st.sidebar.caption("策略参数已冻结（只读）；执行环境可调，不改变策略逻辑。")

    # ---------- 区间 ----------
    st.sidebar.markdown("**区间**")
    st.sidebar.markdown(f"""
- 回测区间：`{cfg['data']['start']}` ~ `{cfg['data']['end']}`
- 样本内截止：`{cfg['sample']['in_sample_end']}`
- 股票池：沪深300 成分股（剔除上市不足 {cfg['data']['min_listed_days']} 个交易日）
""")

    # ---------- 策略 ----------
    st.sidebar.markdown("**策略**")
    factors_cn = "、".join(cfg["factors"]["enabled"])
    st.sidebar.markdown(f"""
- 候选因子（{len(cfg['factors']['enabled'])} 个）：{factors_cn}
- 入选门槛：样本内 |ICIR| ≥ {cfg['factors']['ic_min_abs_icir']}
- 合成方式：{combine_cn}（横截面 Z 值加总）
- 选股比例：Top {cfg['combine']['top_pct']:.0%}，单票上限 {cfg['combine']['max_weight']:.0%}
- 调仓频率：{rebalance_cn}
- 择时模块：{timing_cn}（消融实验显示开启会降低夏普）
""")

    # ---------- 策略参数（只读） ----------
    st.sidebar.caption(
        "策略参数与执行规则已冻结，仅供查看，不支持修改。"
    )
    st.sidebar.markdown(f"""
- 初始资金：{cfg['backtest']['init_cash']:,.0f} 元
- 成交价：t 日信号 / t+1 开盘价成交
- 交易规则：{cfg['backtest']['lot_size']} 股整手、T+1、一字涨跌停不成交
- 佣金：{fee['commission'] * 10000:.1f}‱（最低 {fee['commission_min']:.0f} 元）
- 印花税：卖出 {fee['stamp_tax'] * 10000:.1f}‱；过户费 {fee['transfer_fee'] * 10000:.1f}‱
- 滑点：双边 {fee['slippage'] * 10000:.1f}‱
""")

    # ---------- 执行环境（唯一允许调整的一组） ----------
    # 为什么只放这四项：
    #   它们全部属于"券商条件"，不参与因子计算、横截面排序、调仓日决策，
    #   因此调整后策略逻辑完全不变，只是记账基数与摩擦成本变了。
    #   这也让缓存键（只含因子相关参数）保持不变，重算只需秒级。
    st.sidebar.markdown("**执行环境（可调）**")
    st.sidebar.caption(
        "券商条件，不改变策略逻辑。用于观察交易成本对最终净值的影响。"
    )

    init_cash = st.sidebar.number_input(
        "初始资金（元）",
        min_value=100_000, max_value=100_000_000,
        value=int(req.init_cash), step=100_000,
        help="只改变记账基数；收益率类指标基本不受影响。",
    )
    commission_bp = st.sidebar.slider(
        "佣金（万分之）",
        min_value=0.0, max_value=30.0,
        value=float(req.commission * 10000), step=0.5,
        help="默认 2.5‱；另设最低 5 元。",
    )
    stamp_tax_bp = st.sidebar.slider(
        "印花税（万分之，仅卖出）",
        min_value=0.0, max_value=20.0,
        value=float(req.stamp_tax * 10000), step=0.5,
        help="默认 5‱，只在卖出时收取。",
    )
    slippage_bp = st.sidebar.slider(
        "滑点（万分之，双边）",
        min_value=0.0, max_value=50.0,
        value=float(req.slippage * 10000), step=1.0,
        help="默认 10‱，按成交额比例双边计。",
    )

    # 把界面值写回请求对象（策略参数保持默认，不传）
    req = replace(
        req,
        init_cash=float(init_cash),
        commission=commission_bp / 10000.0,
        stamp_tax=stamp_tax_bp / 10000.0,
        slippage=slippage_bp / 10000.0,
    )

    # ---------- 是否仍是报告默认配置（防止现场误读结果） ----------
    dft = backend.BacktestRequest()
    is_default = (
        abs(req.init_cash - dft.init_cash) < 1e-6
        and abs(req.commission - dft.commission) < 1e-12
        and abs(req.stamp_tax - dft.stamp_tax) < 1e-12
        and abs(req.slippage - dft.slippage) < 1e-12
    )
    if is_default:
        st.sidebar.success("当前为报告默认配置，结果可与 README 直接对比。")
    else:
        st.sidebar.warning(
            "已调整执行环境（实验室模式）：成本结构与报告不同，"
            "指标不应与 README 直接比较。"
        )

    run_clicked = st.sidebar.button(
        "运行回测", type="primary", use_container_width=True
    )
    st.sidebar.caption(
        "首次运行需计算因子（约 1 分钟）；之后只改执行环境为秒级。"
    )

    # ---------- 参数依据（折叠面板，答辩时可展开说明） ----------
    with st.sidebar.expander("参数是怎么定下来的", expanded=False):
        st.markdown("""
- **因子筛选**：7 个候选按样本内 |ICIR| ≥ 0.30 筛选，
  保留 EP_TTM、REV20、ROE、VOL60
- **选股比例**：20/30/40/50% 样本内年化 20.8/19.4/19.3/18.6%，取 20%
- **合成方式**：ICIR 加权与等权收益持平，等权更稳健
- **调仓频率**：月频年化 16.2% vs 周频 12.3%，取月频
- **择时**：开启后年化 16.2%→7.6%、夏普 0.92→0.74，故关闭
- 完整实验记录见技术报告 4.5 节
        """)

    return req, run_clicked


# ---------------------------------------------------------------- 图表函数


def _title(text: str) -> dict:
    """统一的图表标题样式（左上对齐、15px、贴顶）。

    为什么封装成函数：本页 5 张 Plotly 图若各自手写 title 参数字典，
    后续调整字号、对齐方式或留白时要改 5 处，容易漏改导致风格不一致。
    集中一处定义后，图表只需传入标题文案即可保持统一外观。

    参数：
        text 标题文案（中文，需自解释，让读者不看正文也知道图在讲什么）
    返回：
        可直接赋给 go.Figure.update_layout(title=...) 的参数字典

    尺寸约定：
        字号 14px、垂直位置 0.985（顶部留约 1.5% 空隙），
        配合各图 margin 的 l=30 左留白，保证标题既不贴边也不被裁切；
        字号比正文略大即可，过大会在并排两列的窄容器里超出可视宽度。
    """
    return dict(
        text=text,
        x=0.0,            # 水平位置：0 表示贴左边缘（实际位置由 margin.l 决定）
        xanchor="left",   # 以文字左端对齐 x 坐标
        y=0.985,          # 垂直位置：略低于画布顶部，避免文字上沿被裁
        yanchor="top",    # 以文字顶端对齐 y 坐标
        font=dict(size=14),
    )


def _segmented_table(nav: pd.Series, bench: pd.Series, in_sample_end: str) -> pd.DataFrame:
    """按作业要求把回测切成「全样本 / 样本内 / 样本外」三段分别报告指标。

    实现要点（答辩时可解释口径）：
        1. **段内重新归一化**：每段都用自己的段首净值做分母，使该段的
           「累计收益率」只反映这一段的表现，不会把前一段的涨幅带进来；
        2. **两段严格不重叠**：样本内取 <= 分界日，样本外取分界日次日之后，
           避免分界当天被两段重复计算；
        3. **短段保护**：不足 20 个交易日的段直接跳过，防止年化指标在
           极少样本上被放大成失真数字；
        4. **基准对齐**：基准先按策略净值日期 reindex + 前向填充，再剔除
           基准缺失的日期，保证两边收益率逐日可比。

    参数：
        nav           策略日频净值（整段，从 1.0 起算）
        bench         基准日频净值（-1 起算均可，内部会重新归一化）
        in_sample_end 样本内截止日（字符串，如 "2021-12-31"）
    返回：
        DataFrame，行=区间（全样本/样本内/样本外），列=策略与基准的核心指标
    """
    split = pd.to_datetime(in_sample_end)
    first, last = nav.index[0], nav.index[-1]

    # 三段的日期窗口；样本外从分界日的次日开始，保证与样本内不重叠
    segs = [
        ("全样本", first, last),
        ("样本内", first, min(split, last)),
        ("样本外", min(split + pd.Timedelta(days=1), last), last),
    ]

    rows: dict[str, dict] = {}
    for name, seg_start, seg_end in segs:
        seg_nav = nav[(nav.index >= seg_start) & (nav.index <= seg_end)].dropna()
        if len(seg_nav) < 20:
            continue

        # 基准对齐：先按策略日期取齐并前向填充，再剔除基准本身缺失的日子
        seg_bench = bench.reindex(seg_nav.index).ffill()
        valid = seg_bench.notna()
        seg_nav, seg_bench = seg_nav[valid], seg_bench[valid]
        if len(seg_nav) < 20:
            continue

        # 段内归一化：策略与基准都以段首为 1.0
        seg_nav = seg_nav / seg_nav.iloc[0]
        seg_bench = seg_bench / seg_bench.iloc[0]

        s = perf_stats(seg_nav, seg_bench)
        rows[name] = {
            "策略累计收益": s["累计收益率"],
            "基准累计收益": s["基准累计收益"],
            "策略年化": s["年化收益率"],
            "基准年化": s["基准年化"],
            "策略最大回撤": s["最大回撤"],
            "基准最大回撤": s["基准最大回撤"],
            "策略夏普": s["夏普比率"],
            "基准夏普": s["基准夏普"],
            "年化超额": s["年化超额"],
            "信息比率": s["信息比率"],
        }

    df = pd.DataFrame(rows).T
    if df.empty:
        return df

    # 百分比列与数值列分别格式化，避免混排出现科学计数法
    pct_cols = [
        "策略累计收益", "基准累计收益", "策略年化", "基准年化",
        "策略最大回撤", "基准最大回撤", "年化超额",
    ]
    for c in pct_cols:
        df[c] = df[c].map(lambda v: f"{v:.2%}")
    for c in ["策略夏普", "基准夏普", "信息比率"]:
        df[c] = df[c].map(lambda v: f"{v:.3f}")
    return df


def fig_nav(result: dict) -> go.Figure:
    """归一化净值对比图：策略 vs 基准，叠加买卖点与样本内外分界。

    作业明确要求「策略与基准均归一化至 1.0 起算」，这里显式做一次除法归一化：
    策略 nav 本身以初始资金为基准（首日若已扣费用会略低于 1.0），
    再归一化可保证两条曲线的起点都精确等于 1.0，横向对比不失真。
    """
    nav = result["nav"].dropna()
    nav = nav / nav.iloc[0]
    bench = result["bench"].reindex(nav.index).ffill().dropna()
    bench = bench / bench.iloc[0]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(x=nav.index, y=nav.values, name="策略净值",
                   line=dict(color=C_STRAT, width=2))
    )
    fig.add_trace(
        go.Scatter(x=bench.index, y=bench.values, name="沪深300",
                   line=dict(color=C_BENCH, width=1.5))
    )

    # 买卖点：按交易日聚合净买卖方向
    fills = result["fills"]
    if fills is not None and len(fills) > 0:
        f = fills.copy()
        f["date"] = pd.to_datetime(f["date"])
        f["signed"] = np.where(f["side"] == "buy", f["qty"], -f["qty"])
        net = f.groupby("date")["signed"].sum()
        buy_days = net[net > 0].index.intersection(nav.index)
        sell_days = net[net < 0].index.intersection(nav.index)
        fig.add_trace(go.Scatter(
            x=buy_days, y=nav.reindex(buy_days), mode="markers", name="净买入日",
            marker=dict(symbol="triangle-up", color=C_BUY, size=8),
        ))
        fig.add_trace(go.Scatter(
            x=sell_days, y=nav.reindex(sell_days), mode="markers", name="净卖出日",
            marker=dict(symbol="triangle-down", color=C_SELL, size=8),
        ))

    # 样本内外分界
    split = pd.to_datetime(result.get("in_sample_end", "2021-12-31"))
    if nav.index[0] <= split <= nav.index[-1]:
        fig.add_vline(x=split, line=dict(color=C_EQ, dash="dash", width=1.2))
        # 分界文字放在绘图区顶部内侧，避免与顶部图例抢位置
        fig.add_annotation(x=split, y=0.98, yref="paper", yanchor="top",
                           text="样本内 | 样本外", showarrow=False,
                           font=dict(color=C_EQ, size=11))

    fig.update_layout(
        title=_title("策略 vs 沪深300：归一化净值曲线（起点 = 1.0）"),
        height=530,
        # l=30 给左对齐标题留白；t=100 保证标题行与图例、绘图区互不挤压
        margin=dict(l=30, r=20, t=100, b=10),
        yaxis_title="净值（起点 = 1.0）",
        hovermode="x unified",
        # 图例横排在绘图区正上方，标题贴画布顶部，两者错开不遮挡
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    return fig


def fig_segment_compare(result: dict) -> go.Figure:
    """样本内 vs 样本外「分段各自归一化」的并排对比图。

    为什么需要这张图（答辩口径，务必与 fig_nav 区分开）：
        fig_nav      全样本只归一化一次（起点 1.0），看的是"一路持有下来账户怎么走"，
                     样本外那段接续样本内的净值（例如从 2.0 继续往上），不做重置；
        本图          把样本内、样本外**各自除以段首净值**，两段都从 1.0 重新起算，
                     这样两段才能放在同一把尺子上比较"形态"——谁波动更大、
                     谁回撤更深、谁修复得更快。

    横轴为什么不用日期：
        两段长度不同（样本内约 6 年、样本外约 3 年），用自然日期横轴时短的一段
        会被长的一段压扁。改用"段内第 N 个交易日"后，两段都从 0 开始，
        比较的是相对节奏，与绝对时间无关。

    读数注意（答辩时若被问"这两条线能不能直接比大小"）：
        累计收益不可比（段长不同）；可比的是形态、波动、回撤深度、夏普（见分段绩效表）。

    参数：
        result 后端回测结果字典，需含 nav（策略净值）、bench（基准净值）、in_sample_end
    返回：
        go.Figure，含 4 条线：样本内·策略 / 样本内·沪深300 / 样本外·策略 / 样本外·沪深300，
        实线表示样本内，虚线表示样本外。
    """
    # 1) 取数并对齐：策略与基准先按同一套交易日取齐，保证逐日可比
    nav = result["nav"].dropna().sort_index()
    bench = result["bench"].reindex(nav.index).ffill().dropna()
    nav = nav.reindex(bench.index).dropna()

    # 2) 分界日：与分段绩效表使用同一个口径（样本内 <= 分界日，样本外 > 分界日）
    split = pd.to_datetime(result.get("in_sample_end", "2021-12-31"))

    # 3) 两段的布尔掩码；写在一起便于核对"两段严格不重叠"
    segments = [
        ("样本内", nav.index <= split),
        ("样本外", nav.index > split),
    ]

    fig = go.Figure()

    for name, mask in segments:
        seg_s = nav[mask]      # 该段的策略净值（仍是全样本累计值，未归一化）
        seg_b = bench[mask]    # 该段的基准净值
        if len(seg_s) < 2:
            # 段内不足 2 个交易日无法画线，直接跳过（与分段表的 20 日保护同理）
            continue

        # 4) 段内归一化：各自以段首为 1.0，消除前一段涨幅的"前缀污染"
        seg_s = seg_s / seg_s.iloc[0]
        seg_b = seg_b / seg_b.iloc[0]

        # 5) 相对时间轴：0,1,2,...（段内第 N 个交易日），让两段从同一原点出发
        x = np.arange(len(seg_s))

        # 6) 用线型区分样本：实线=样本内，虚线=样本外；颜色继续沿用统一配色
        dash = None if name == "样本内" else "dash"

        fig.add_trace(go.Scatter(
            x=x, y=seg_s.values, name=f"{name} · 策略",
            line=dict(color=C_STRAT, width=2, dash=dash),
        ))
        fig.add_trace(go.Scatter(
            x=x, y=seg_b.values, name=f"{name} · 沪深300",
            line=dict(color=C_BENCH, width=1.4, dash=dash),
        ))

    # 7) 1.0 基准线：方便一眼看出两段各自是"净赚"还是"净亏"
    fig.add_hline(y=1.0, line=dict(color="#d0d7de", width=1, dash="dot"))

    fig.update_layout(
        title=_title("样本内 vs 样本外：双段归一化对比（横轴 = 段内第 N 个交易日）"),
        height=470,
        # t=110 给「标题 + 两行图例」留足空间，避免标题被裁切
        margin=dict(l=30, r=20, t=110, b=10),
        xaxis_title="段内第 N 个交易日（每段各自从 0 开始）",
        yaxis_title="段内归一化净值（段首 = 1.0）",
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left",
                    x=0, font=dict(size=11)),
    )
    return fig


def fig_drawdown(result: dict) -> go.Figure:
    """回撤对比图：策略与基准的负回撤填充。"""
    def _dd(nav: pd.Series) -> pd.Series:
        nav = nav.dropna().sort_index()
        phantom = pd.Series({nav.index[0] - pd.Timedelta(days=1): 1.0})
        nav = pd.concat([phantom, nav])
        return (nav / nav.cummax() - 1) * 100

    dd_s = _dd(result["nav"])
    dd_b = _dd(result["bench"].reindex(result["nav"].index).ffill())

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dd_b.index, y=dd_b.values, name="沪深300",
                             fill="tozeroy", line=dict(color=C_BENCH, width=1)))
    fig.add_trace(go.Scatter(x=dd_s.index, y=dd_s.values, name="策略",
                             fill="tozeroy", line=dict(color=C_STRAT, width=1.2)))
    fig.update_layout(
        title=_title("策略 vs 沪深300：回撤对比"),
        height=380,
        margin=dict(l=30, r=20, t=86, b=10),
        yaxis_title="回撤（%）",
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    return fig


def fig_monthly(nav: pd.Series) -> go.Figure:
    """月度收益热力图：行=年份，列=月份。"""
    monthly = nav.resample("ME").last().pct_change().dropna() * 100
    table = pd.DataFrame({
        "year": monthly.index.year,
        "month": monthly.index.month,
        "ret": monthly.values,
    }).pivot(index="year", columns="month", values="ret").reindex(columns=range(1, 13))

    fig = go.Figure(go.Heatmap(
        z=table.values,
        x=[f"{m}月" for m in range(1, 13)],
        y=table.index.astype(str),
        colorscale="RdYlGn",
        zmid=0,
        text=np.round(table.values, 1),
        texttemplate="%{text}",
        colorbar=dict(title="%"),
    ))
    fig.update_layout(
        title=_title("策略月度收益率热力图"),
        height=390,
        margin=dict(l=30, r=20, t=80, b=10),
    )
    return fig


def fig_ic(ic: pd.Series, name: str) -> go.Figure:
    """单个因子的 IC：上柱状（逐期）、下折线（累计）。"""
    ic = ic.dropna()
    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True,
        row_heights=[0.65, 0.35], vertical_spacing=0.06,
        subplot_titles=("逐期 RankIC", "累计 IC"),
    )
    colors = np.where(ic.values >= 0, C_BUY, C_SELL)
    fig.add_trace(
        go.Bar(x=ic.index, y=ic.values, marker_color=colors, name="RankIC"),
        row=1, col=1,
    )
    fig.add_hline(y=float(ic.mean()), line=dict(color=C_EQ, dash="dash"),
                  row=1, col=1)
    fig.add_trace(
        go.Scatter(x=ic.index, y=ic.cumsum().values, name="累计 IC",
                   line=dict(color=C_STRAT)),
        row=2, col=1,
    )
    fig.update_layout(
        title=_title(f"{name} 因子 IC 检验（全样本）"),
        height=470,
        # t=115 给「总标题 + 两个子图标题」两级标题留出空间
        margin=dict(l=30, r=20, t=115, b=10),
        showlegend=False,
    )
    return fig


def fig_layered(layered: pd.DataFrame, name: str) -> go.Figure:
    """分层回测净值（G1 低分 → G5 高分）。"""
    fig = go.Figure()
    for col in layered.columns:
        fig.add_trace(go.Scatter(x=layered.index, y=layered[col],
                                 name=col, mode="lines"))
    fig.update_layout(
        title=_title(f"{name} 因子分层回测（G1 低分 → G5 高分）"),
        height=400,
        margin=dict(l=30, r=20, t=92, b=10),
        yaxis_title="净值",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    return fig


# ---------------------------------------------------------------- 标签页


def tab_overview(result: dict, req: backend.BacktestRequest) -> None:
    """标签页 1：净值对比 + 回撤 + 月度热力图 + 分段绩效。

    说明：原先顶部的四个指标卡片已按需求移除；核心指标仍完整保留在
    「分段绩效对比」表与「完整指标表」中，不影响作业要求的指标呈现。
    """
    stats = result["stats"]

    st.plotly_chart(fig_nav(result), use_container_width=True)
    st.caption(
        "三角标记为净买入日（红）/ 净卖出日（绿）；虚线为样本内与样本外的分界。"
        "悬停可查看任意交易日的策略与基准净值。"
    )

    # ---- 分段绩效表：作业要求「样本内与样本外两段分别报告」 ----
    st.markdown("**分段绩效对比（策略 vs 沪深300）**")
    seg = _segmented_table(
        result["nav"], result["bench"],
        result.get("in_sample_end", "2021-12-31"),
    )
    if len(seg):
        st.dataframe(seg, use_container_width=True)
        st.caption(
            "各段均以段首净值重新归一化为 1.0 起算。"
            f"样本内（截至 {result.get('in_sample_end', '2021-12-31')}）用于因子筛选与参数确定；"
            "该日之后为样本外，完全未参与任何调参，是对策略的最终验证。"
        )

    # ---- 双段对比图：两段各自从 1.0 起，横轴改为段内交易日 ----
    # 与上方分段绩效表配套：表给数字，图给形态，二者口径完全一致（同一分界日、同一归一化方式）
    st.markdown("**样本内 vs 样本外：双段归一化对比**")
    st.plotly_chart(fig_segment_compare(result), use_container_width=True)
    st.caption(
        "两段各自除以段首净值归一化为 1.0，横轴是「段内第 N 个交易日」，"
        "因此可直接比较形态、波动与回撤修复速度；实线为样本内，虚线为样本外。"
        "注意：本图纵轴的 1.0 对应各自段首，不能与上方全样本净值曲线混读；"
        "两段长度不同，累计收益不可直接比较，请比较年化、夏普与最大回撤（见上表）。"
    )

    c1, c2 = st.columns([1.15, 1])
    with c1:
        st.plotly_chart(fig_drawdown(result), use_container_width=True)
    with c2:
        st.plotly_chart(fig_monthly(result["nav"]), use_container_width=True)

    with st.expander("完整指标表（策略 vs 沪深300）", expanded=False):
        st.dataframe(stats, use_container_width=True)


def tab_factors(result: dict) -> None:
    """标签页 2：因子 IC 检验结果 + 分层单调性。"""
    art = result["artifacts"]

    ic_df = pd.DataFrame(art.ic_report).T
    ic_df["入选"] = ["✓" if f in art.selected else "" for f in ic_df.index]
    st.markdown("**样本内 IC 检验**（门槛：|ICIR| ≥ 0.30）")
    st.dataframe(ic_df.round(4), use_container_width=True)

    st.caption(
        "方向说明：入选因子的方向按 IC 符号统一；未入选因子不参与合成。"
    )

    if not art.selected:
        st.warning("没有因子通过门槛，请降低 ic_min_abs_icir 或增加候选因子。")
        return

    picked = st.selectbox("选择因子查看详情", art.selected)
    c1, c2 = st.columns(2)
    with c1:
        if picked in art.ic_series:
            st.plotly_chart(fig_ic(art.ic_series[picked], picked),
                            use_container_width=True)
    with c2:
        if picked in art.layered and len(art.layered[picked]):
            st.plotly_chart(fig_layered(art.layered[picked], picked),
                            use_container_width=True)


def tab_holdings(result: dict, req: backend.BacktestRequest) -> None:
    """标签页 3：期末持仓、成交明细与换手。"""
    panel_close = backend.get_panel(req.start, req.end)["close"]
    last_close = panel_close.iloc[-1]

    hold = backend.holdings_from_fills(result["fills"], last_close)
    st.markdown(f"**期末持仓（{result['nav'].index[-1].date()}，共 {len(hold)} 只）**")
    if len(hold):
        show = hold.copy()
        show["期末价"] = show["期末价"].round(2)
        show["市值"] = show["市值"].round(0)
        show["权重"] = (show["权重"] * 100).round(2).astype(str) + "%"
        st.dataframe(show, use_container_width=True, height=320)
    else:
        st.info("没有持仓记录。")

    st.markdown("**成交明细（最近 300 条）**")
    fills = result["fills"]
    if fills is not None and len(fills):
        st.dataframe(fills.tail(300), use_container_width=True, height=320)
        # 换手：总成交额 / 平均总资产 / 年数
        years = (result["nav"].index[-1] - result["nav"].index[0]).days / 365.25
        avg_value = float(result["daily"]["total_value"].mean())
        turnover = float(fills["amount"].sum()) / avg_value / years
        st.caption(
            f"累计成交额 {fills['amount'].sum():,.0f} 元；"
            f"平均总资产 {avg_value:,.0f} 元；"
            f"年化单边换手约 {turnover:.1f} 倍。"
        )
    else:
        st.info("没有成交记录。")


def tab_attribution(result: dict, req: backend.BacktestRequest) -> None:
    """标签页 4：超额收益概览 + 三层分解 + CAPM/FF3 回归。

    页面结构按「超额多少 → 从哪里来 → 能否被风险因子解释」排列：
        1. 指标卡片：年化超额 / 跟踪误差 / 信息比率（来自绩效统计，无需重算）；
        2. 三层分解：超额 = 池子效应 + 选股效应；
        3. 风险因子回归：CAPM / FF3，检验 alpha 是否显著。
    """
    stats = result["stats"]

    # ---- 超额收益概览：与下方来源分解放在同一页，形成完整的归因叙事 ----
    # 这三个指标已在回测结束时算好（存在 stats 里），不依赖归因按钮，
    # 因此放在按钮之前展示，切换页面即可看到，不受「点击才计算」影响。
    c1, c2, c3 = st.columns(3)
    c1.metric("年化超额", stats.loc["年化超额", "策略"])
    c2.metric("跟踪误差", stats.loc["跟踪误差", "策略"])
    c3.metric("信息比率", stats.loc["信息比率", "策略"])

    st.markdown(
        "把超额收益拆成「池子效应」与「选股效应」，并用 CAPM/FF3 检验"
        "收益能否被市场、规模、价值因子解释。"
    )
    if st.button("运行归因分析", type="primary"):
        nav_json = result["nav"].to_json()
        with st.spinner("正在构造 FF3 因子并回归…"):
            res = backend.get_attribution(req.start, req.end, nav_json)
        st.session_state["attr_result"] = res

    res = st.session_state.get("attr_result")
    if not res:
        st.info("点击上方按钮生成归因结果（约 10–20 秒）。")
        return

    st.markdown("**1）超额收益三层分解（月频算术平均，年化 %）**")
    st.dataframe(res["decomp"], use_container_width=True)

    st.markdown("**2）风险因子回归**")
    reg = pd.DataFrame({"CAPM": res["capm"], "FF3": res["ff3"]})
    st.dataframe(reg.round(4), use_container_width=True)

    with st.expander("FF3 因子统计（月度均值/波动）", expanded=False):
        f = res["factors"]
        desc = pd.DataFrame({
            "均值(%)": f.mean() * 100,
            "波动(%)": f.std() * 100,
            "样本月数": len(f),
        }).round(3)
        st.dataframe(desc, use_container_width=True)


def tab_data(result: dict, req: backend.BacktestRequest) -> None:
    """标签页 5：数据覆盖 + 实时行情演示 + 策略口径与局限说明。"""
    st.markdown("**本地数据缓存覆盖**")
    st.dataframe(backend.get_data_coverage(), use_container_width=True)

    # ---- 实时行情（演示，不参与回测）----
    # 隔离说明：只读拉取快照，不写 data_cache、不进引擎，
    # 因此无论是否点击都不影响回测结果与报告数字。
    st.markdown("**实时行情（演示，不参与回测）**")
    st.caption(
        "答辩演示用：拉取股票池最新快照。首选东方财富（约 5 秒），遇限流自动切换"
        "新浪源（约 30 秒，请耐心等待）。快照为未复权价，仅作展示，不写入历史缓存、"
        "不参与回测，不影响任何报告数字。"
    )
    if st.button("获取实时快照"):
        from src.data.realtime import fetch_spot

        codes = list(backend.get_panel(req.start, req.end)["close"].columns)
        with st.spinner("正在拉取实时快照…"):
            spot, msg = fetch_spot(codes)
        if spot.empty:
            st.warning(msg)
        else:
            st.success(msg)
            st.dataframe(spot.head(30), use_container_width=True)
            st.caption("按涨跌幅降序显示前 30 只（池内共 300 只）。不构成投资建议。")

    st.markdown("**回测口径**")
    st.markdown(
        f"""
- 股票池：沪深300 当前成分股（{len(backend.get_panel(req.start, req.end)['close'].columns)} 只）
- 区间：{req.start} ~ {req.end}；样本内截止 {req.in_sample_end}
- 调仓：{req.rebalance}；选股比例 {req.top_pct:.0%}；单票上限 {req.max_weight:.0%}
- 成交：t 日收盘出信号，t+1 日开盘价成交（防未来函数）
- 规则：T+1、100 股整手、一字涨跌停不可成交、停牌禁交易
- 费用：佣金 {req.commission*10000:.1f}‱（最低 5 元）、印花税卖出 5‱、过户费 0.1‱、滑点 {req.slippage*10000:.1f}‱
        """
    )

    st.markdown("**已知局限（报告中同样披露）**")
    st.markdown(
        """
1. **幸存者偏差**：使用当前成分股回测历史，会高估收益；已通过剔除次新股部分缓解。
2. **财务数据时点**：ROE 按"报告期 + 4 个月"滞后，是披露日的近似。
3. **涨跌停处理**：简化为"一字板不可成交"，未模拟盘中打开涨停的情形。
4. **收益归因结论**：FF3 回归显示 alpha 不显著，超额主要来自池内等权结构；
   本策略的价值在于同等收益下更低回撤，而非因子挖掘出的超额收益。
        """
    )


# ---------------------------------------------------------------- 主流程


def main() -> None:
    st.title("MF-Timing：A股多因子选股回测系统")
    st.caption(
        "沪深300 成分股 · 多因子截面选股 · 自研事件驱动回测引擎 · "
        "t 日信号 / t+1 开盘成交"
    )

    # 侧边栏：策略参数只读展示 + 执行环境可调 + 运行按钮
    req, run_clicked = sidebar_params()

    # 触发式运行（不自动计算）：
    #   1. 只有点击「运行回测」才真正调用引擎，避免每次切换控件都重算；
    #   2. 结果存进 session_state，之后切换标签页直接复用，
    #      因为 Streamlit 每次交互都会重新执行整个脚本；
    #   3. 归因结果依赖净值，换了参数就必须清掉旧归因，否则会串台。
    if run_clicked:
        with st.status("正在运行回测…", expanded=True) as status:
            st.write("1/3 加载行情数据与因子预处理结果（有磁盘缓存）")
            try:
                result = backend.run_backtest(req)
            except Exception as e:
                status.update(label="回测失败", state="error")
                st.exception(e)
                st.info(
                    "若提示数据缺失，请先运行 `python scripts/download_data.py` 补齐本地缓存。"
                )
                return
            st.write("2/3 撮合与记账完成")
            st.write("3/3 计算指标与图表数据")
            status.update(label="回测完成", state="complete", expanded=False)
        result["in_sample_end"] = req.in_sample_end
        st.session_state["result"] = result
        st.session_state["req"] = req
        st.session_state.pop("attr_result", None)   # 参数变了，旧归因作废

    result = st.session_state.get("result")
    if result is None:
        st.info(
            "左侧可调整**执行环境**（初始资金 / 佣金 / 印花税 / 滑点），"
            "策略参数已冻结只读。设置好后点击「运行回测」。"
        )
        return

    # 实际参与计算的那份请求（而不是本轮界面上的值），保证标签页与图表口径一致
    used_req = st.session_state.get("req", req)
    if used_req != req:
        st.warning(
            "执行环境已修改，当前展示的仍是上一次结果。点击左侧「运行回测」更新。"
        )

    t1, t2, t3, t4, t5 = st.tabs(
        ["回测概览", "因子检验", "持仓与交易", "收益归因", "数据与说明"]
    )
    with t1:
        tab_overview(result, used_req)
    with t2:
        tab_factors(result)
    with t3:
        tab_holdings(result, used_req)
    with t4:
        tab_attribution(result, used_req)
    with t5:
        tab_data(result, used_req)


if __name__ == "__main__":
    main()

