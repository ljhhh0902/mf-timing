# ==============================================================================
# ④ 展示层（Presentation Layer）—— 指标 / 图表 / 归因
# ------------------------------------------------------------------------------
# 职责：
#     把 ③ 回测层产出的"净值序列 + 成交记录"变成作业要求的成果材料：
#     指标表、归一化净值对比图、回撤图、月度热力图、因子 IC 图、归因表。
#
# 对外接口（纯函数，输入输出都是普通 pandas 对象）：
#     metrics.perf_stats / perf_stats_table(nav, bench_nav) -> dict / DataFrame
#     plots.plot_nav_vs_benchmark / plot_drawdown / plot_monthly_heatmap / ...
#     attribution.return_decomposition / capm_regression / ff3_regression
#
# 依赖方向：
#     **不 import 回测层与策略层**，只接收净值与成交数据 ——
#     这是"模块解耦"最直接的证据，指标函数可以脱离引擎单独测试。
#
# 文件清单：
#     metrics.py      指标口径（Sharpe/MaxDD/CAGR/Sortino/Calmar/信息比率）
#     plots.py        matplotlib 出图（净值对比含买卖点、回撤、月度热力图、IC、分层）
#     attribution.py  超额收益三层分解 + CAPM/FF3 回归
#
# 借鉴声明：
#     指标口径与报告结构借鉴 quantstats（Apache-2.0），代码自研。
# ==============================================================================
"""展示层（④）：指标、图表、归因。

详细分层说明见本文件顶部的横幅注释。
"""

from src.analytics.metrics import perf_stats, perf_stats_table  # noqa: F401
