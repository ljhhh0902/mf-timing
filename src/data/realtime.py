"""实时行情接口（演示用途，与历史回测数据完全隔离）。

定位：
    这是「附加查询」而不是「数据源替换」——回测、因子、报告数字全部基于
    已缓存的日频历史数据（data_cache/），本模块只在页面上展示最新快照，
    不写缓存、不进引擎、不改变任何回测结果。

设计原则（为什么这样隔离）：
    1. 只读隔离：不写 data_cache/，不修改 loader.py 的历史数据路径，
       因此 run_backtest.py 的产出与报告数字不受任何影响；
    2. 多源降级：首选东方财富（约 3-5 秒），其 push2 接口常因请求过多被
       IP 临时限流；失败后自动切换新浪（约 30 秒，代码带 sh/sz/bj 前缀）；
       两个源都失败时返回空表 + 原因，页面显示"暂不可用"；
    3. 口径诚实：两个源的快照都是**未复权价**，与历史缓存的**前复权**价格
       体系不同，所以只做"价格展示"，不拿它重算因子或净值；
    4. 演示声明：调用方需标注数据源、快照时间与"不构成投资建议"。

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

    为什么需要：akshare 的实时接口没有 timeout 参数，网络卡住或限流重试时
    页面会长时间白屏；这里用单线程线程池 + future.result(timeout) 强制在
    指定秒数后放弃，保证页面始终能给出反馈。
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(fn)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            raise TimeoutError(f"接口超过 {timeout:.0f} 秒未返回") from exc


def _normalize_spot(raw: pd.DataFrame, codes: set[str]) -> pd.DataFrame:
    """把不同数据源的快照统一成 代码/名称/最新价/涨跌幅/成交额(亿) 五列。

    两个源的差异（也有接口改版风险，因此先校验必需列）：
        - 东财：代码为 6 位（如 600519）；
        - 新浪：代码带交易所前缀（如 sh600519、sz000001、bj920000）。
    统一处理：代码统一取后 6 位；成交额换算为亿元；按涨跌幅降序。
    """
    required = {"代码", "名称", "最新价", "涨跌幅", "成交额"}
    if not required.issubset(set(raw.columns)):
        return pd.DataFrame()          # 字段变化：交由调用方降级

    df = raw.copy()
    df["代码"] = df["代码"].astype(str).str[-6:]
    df = df[df["代码"].isin(codes)].copy()
    if df.empty:
        return df

    df["成交额(亿)"] = pd.to_numeric(df["成交额"], errors="coerce") / 1e8
    return (
        df[["代码", "名称", "最新价", "涨跌幅", "成交额(亿)"]]
        .sort_values("涨跌幅", ascending=False)
        .reset_index(drop=True)
    )


def fetch_spot(
    codes: list[str] | tuple[str, ...],
    timeout: float = 8.0,
) -> tuple[pd.DataFrame, str]:
    """拉取股票池内个股的最新快照（东财优先，失败自动切新浪）。

    参数：
        codes   股票代码列表（6 位字符串，与历史缓存列名一致）
        timeout 东财的超时秒数；新浪分页较多，内部自动放宽到 90 秒

    返回：
        (DataFrame, 状态说明)
        - 成功：快照表 + "数据源：… · 快照时间 …（未复权价）"
        - 失败：空表 + 两个源的失败原因（页面据此显示"暂不可用"）
    """
    codes_set = set(map(str, codes))
    errors: list[str] = []

    try:
        # 延迟导入：akshare 首次导入较慢，放在函数内避免拖慢应用启动
        import akshare as ak
    except Exception as exc:
        return pd.DataFrame(), f"实时接口不可用：akshare 导入失败 {str(exc)[:60]}"

    # ---- 源 1：东方财富（快，但 push2 接口常被 IP 临时限流）----
    try:
        raw = _call_with_timeout(ak.stock_zh_a_spot_em, timeout)
        spot = _normalize_spot(raw, codes_set)
        if not spot.empty:
            stamp = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
            return spot, f"数据源：东方财富 · 快照时间 {stamp}（未复权价）"
    except Exception as exc:
        errors.append(f"东财 {str(exc)[:60]}")

    # ---- 源 2：新浪（分页约 30 秒，作为兜底保证演示可用）----
    try:
        raw = _call_with_timeout(ak.stock_zh_a_spot_sina, max(timeout, 90.0))
        spot = _normalize_spot(raw, codes_set)
        if not spot.empty:
            stamp = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
            return spot, f"数据源：新浪（东财限流时自动切换）· 快照时间 {stamp}（未复权价）"
    except Exception as exc:
        errors.append(f"新浪 {str(exc)[:60]}")

    return pd.DataFrame(), "实时接口暂不可用：" + "；".join(errors)
