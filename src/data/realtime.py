"""实时行情接口（演示用途，与历史回测数据完全隔离）。

定位：
    这是「附加查询」而不是「数据源替换」——回测、因子、报告数字全部基于
    已缓存的日频历史数据（data_cache/），本模块只在页面上展示最新快照，
    不写缓存、不进引擎、不改变任何回测结果。

设计原则（为什么这样隔离）：
    1. 只读隔离：不写 data_cache/，不修改 loader.py 的历史数据路径，
       因此 run_backtest.py 的产出与报告数字不受任何影响；
    2. 失败降级：实时接口超时、限流或字段变化时，返回空表 + 原因文本，
       页面显示"暂不可用"，绝不阻塞回测与其他标签页；
    3. 口径诚实：实时快照是**未复权价**，与历史缓存的**前复权**价格体系不同，
       所以只做"价格展示"，不拿它重算因子或净值，避免复权口径错配；
    4. 演示声明：调用方需标注快照时间与"不构成投资建议"。

对外接口：
    fetch_spot(codes, timeout=8.0) -> tuple[pd.DataFrame, str]
        返回 (快照表, 状态说明)。快照表列为：代码 / 名称 / 最新价 / 涨跌幅 / 成交额(亿)。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime

import pandas as pd


def _call_with_timeout(fn, timeout: float):
    """给同步网络调用套一个超时外壳。

    为什么需要：akshare 的实时接口没有 timeout 参数，网络卡住时页面会长时间
    白屏；这里用单线程线程池 + future.result(timeout) 强制在指定秒数后放弃。
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(fn)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            raise TimeoutError(f"实时接口超过 {timeout:.0f} 秒未返回") from exc


def fetch_spot(
    codes: list[str] | tuple[str, ...],
    timeout: float = 8.0,
) -> tuple[pd.DataFrame, str]:
    """拉取股票池内个股的最新快照（东方财富实时行情）。

    参数：
        codes   股票代码列表（6 位字符串，与历史缓存列名一致）
        timeout 超时秒数，防止接口卡死拖住页面

    返回：
        (DataFrame, 状态说明)
        - 成功：快照表 + "快照时间：...（未复权价）"
        - 失败：空表 + 失败原因（页面据此显示"暂不可用"）

    实现说明：
        akshare 的 stock_zh_a_spot_em 返回**全市场**快照（5000+ 行），
        这里按股票池过滤后再返回，避免把无关股票带到页面。
        列名是中文，接口改版时可能变化，因此先校验必需列再取数。
    """
    try:
        # 延迟导入：akshare 首次导入较慢，放在函数内避免拖慢应用启动
        import akshare as ak

        raw = _call_with_timeout(ak.stock_zh_a_spot_em, timeout)
    except Exception as exc:  # 网络/限流/接口异常统一降级
        return pd.DataFrame(), f"实时接口不可用：{str(exc)[:80]}"

    # 接口改版保护：必需字段缺失时直接说明，不抛异常
    required = {"代码", "名称", "最新价", "涨跌幅", "成交额"}
    if not required.issubset(set(raw.columns)):
        return pd.DataFrame(), "实时接口字段变化，暂不可用"

    wanted = set(map(str, codes))
    spot = raw[raw["代码"].astype(str).isin(wanted)].copy()

    # 统一成便于阅读的列：成交额换算为亿元，按涨跌幅降序
    spot["成交额(亿)"] = pd.to_numeric(spot["成交额"], errors="coerce") / 1e8
    spot = (
        spot[["代码", "名称", "最新价", "涨跌幅", "成交额(亿)"]]
        .sort_values("涨跌幅", ascending=False)
        .reset_index(drop=True)
    )

    status = f"快照时间：{datetime.now():%Y-%m-%d %H:%M:%S}（未复权价，仅作展示）"
    return spot, status
