# ==============================================================================
# ① 数据层（Data Layer）
# ------------------------------------------------------------------------------
# 职责：
#     把外部数据源（akshare）变成统一、干净、可复用的本地数据。
#     上层只通过 get_panel() 拿"date × stock"矩阵，不关心数据从哪来、怎么缓存。
#
# 对外接口（唯一契约）：
#     DataLoader.get_panel(fields, start, end, codes=None) -> dict[str, DataFrame]
#         返回各字段矩阵 + suspended（停牌掩码）+ listed_ok（上市天数掩码）
#
# 依赖方向：
#     只依赖 pandas / numpy / akshare / pyarrow，**不 import 任何上层模块**
#     （数据层不应知道策略和回测的存在）。
#
# 文件清单：
#     loader.py    akshare 接入、复权、停牌/上市标记、数据质量校验
#     cache.py     parquet 本地缓存（原子写入、断点续传）
#     calendar.py  交易日历与调仓日生成
#
# 借鉴声明：
#     "一次拉取、本地缓存、统一 panel 接口"的思想借鉴自 qlib DataHandler；
#     未使用其 .bin 存储与表达式服务，本层为 pandas + parquet 自研实现。
# ==============================================================================
"""数据层（①）：数据接入 → 清洗 → 本地缓存 → 统一 panel 接口。

详细分层说明见本文件顶部的横幅注释。
"""

from src.data.loader import DataLoader  # noqa: F401
