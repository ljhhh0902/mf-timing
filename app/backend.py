"""Web 应用后端：把"数据 → 因子 → 回测 → 指标"封装成可缓存的函数。

分层说明（答辩要点）：
    本文件属于"服务层"，不含任何 UI 代码，也不含策略细节——
    策略逻辑在 src/strategy/，回测逻辑在 src/engine/，此处只做编排与缓存。
    好处：命令行入口 run_backtest.py 与 Web 应用共用同一套内核，
    不会出现"网页一套、脚本另一套"的两份实现。

缓存策略（Streamlit cache）：
    1. get_panel     按区间缓存行情面板（读 300 个 parquet，约数秒）；
    2. get_artifacts 按"因子相关参数"缓存预处理结果（因子计算+IC 检验，约 1 分钟）；
    3. 回测本身很快（秒级），不缓存，保证改执行环境（资金/费率/滑点）后立即出结果；
    4. 择时开关不进入 artifacts 的缓存键——择时序列总是预先算好，
       开关只影响策略是否乘这个系数。页面已冻结该开关，但在命令行/配置层
       切换时无需重算因子，做到"切换开关零等待"。
"""

from __future__ import annotations

import hashlib
import json
import logging
import pickle
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
import yaml

from src.analytics import attribution as attr
from src.analytics.metrics import perf_stats_table
from src.data.calendar import rebalance_dates
from src.data.loader import DataLoader
from src.engine.engine import Engine
from src.strategy.mf_strategy import MFStrategy
from src.strategy.prepared import PreparedArtifacts, PreparedMFStrategy

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "configs" / "default.yaml"


# ---------------------------------------------------------------- 请求参数


@dataclass
class BacktestRequest:
    """一次回测请求的全部参数（页面侧边栏仅开放执行类，策略类取默认值）。

    分成三组：
        区间类  start / end / in_sample_end
        策略类  factor_ids / combine_method / top_pct / timing_enabled ...
        执行类  init_cash / 费率 / 整数手 / T+1 ...
    """

    # --- 区间 ---
    start: str = "2016-01-01"
    end: str = "2025-12-31"
    in_sample_end: str = "2021-12-31"

    # --- 策略 ---
    factor_ids: tuple[str, ...] = ("BP", "EP_TTM", "ROE", "REV20", "MOM60", "VOL60", "SIZE")
    combine_method: str = "equal"          # equal | icir
    top_pct: float = 0.20                  # 选股比例
    max_weight: float = 0.05               # 单票上限
    rebalance: str = "monthly"             # weekly | monthly | quarterly
    timing_enabled: bool = False           # 择时开关（默认关闭，见 config 注释）
    ic_min_abs_icir: float = 0.30          # 因子入选门槛
    label_horizon: int = 21                # IC 标签周期（交易日）

    # --- 执行 ---
    init_cash: float = 1_000_000.0
    commission: float = 0.00025
    commission_min: float = 5.0
    stamp_tax: float = 0.0005
    transfer_fee: float = 0.00001
    slippage: float = 0.001
    lot_size: int = 100
    t_plus_1: bool = True
    limit_locked: bool = True

    def cache_key(self) -> str:
        """把"影响因子计算"的参数序列化成缓存键。

        注意：top_pct / 费率 / 初始资金等**执行参数**故意不进入缓存键，
        因为它们只影响回测撮合，不影响因子值，没必要重算因子。
        """
        return json.dumps(
            {
                "start": self.start,
                "end": self.end,
                "in_sample_end": self.in_sample_end,
                "factor_ids": list(self.factor_ids),
                "combine_method": self.combine_method,
                "rebalance": self.rebalance,
                "ic_min_abs_icir": self.ic_min_abs_icir,
                "label_horizon": self.label_horizon,
            },
            sort_keys=True,
        )


# ---------------------------------------------------------------- 配置与数据


def load_base_config() -> dict:
    """读取磁盘上的默认配置（作为所有覆盖的基线）。"""
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def build_config(req: BacktestRequest) -> dict:
    """把请求参数覆盖到基础配置上，生成引擎需要的 cfg。"""
    cfg = load_base_config()
    cfg["data"]["start"] = req.start
    cfg["data"]["end"] = req.end
    cfg["sample"]["in_sample_end"] = req.in_sample_end
    cfg["factors"]["enabled"] = list(req.factor_ids)
    cfg["factors"]["ic_min_abs_icir"] = req.ic_min_abs_icir
    cfg["factors"]["label_horizon"] = req.label_horizon
    cfg["combine"]["method"] = req.combine_method
    cfg["combine"]["top_pct"] = req.top_pct
    cfg["combine"]["max_weight"] = req.max_weight
    cfg["combine"]["rebalance"] = req.rebalance
    cfg["timing"]["enabled"] = req.timing_enabled
    cfg["backtest"]["init_cash"] = req.init_cash
    cfg["backtest"]["lot_size"] = req.lot_size
    cfg["backtest"]["t_plus_1"] = req.t_plus_1
    cfg["backtest"]["limit_locked"] = req.limit_locked
    cfg["backtest"]["fee"] = {
        "commission": req.commission,
        "commission_min": req.commission_min,
        "stamp_tax": req.stamp_tax,
        "transfer_fee": req.transfer_fee,
        "slippage": req.slippage,
    }
    return cfg


@st.cache_resource(show_spinner=False)
def get_loader() -> DataLoader:
    """全局唯一的 DataLoader（内部有 parquet 缓存目录句柄）。"""
    return DataLoader(load_base_config())


@st.cache_data(show_spinner=False)
def get_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """行情面板（按区间缓存）。字段含 open/close/volume/amount + 可用性矩阵。"""
    return get_loader().get_panel(
        ["open", "close", "volume", "amount"], start, end
    )


@st.cache_data(show_spinner=False)
def get_benchmark(start: str, end: str) -> pd.Series:
    """沪深300 基准净值（起点归一化为 1.0）。"""
    idx = get_loader().load_index().set_index("date")["close"]
    win = idx[(idx.index >= pd.to_datetime(start)) & (idx.index <= pd.to_datetime(end))]
    return win / win.iloc[0]


@st.cache_data(show_spinner=False)
def get_equal_weight(start: str, end: str) -> pd.Series:
    """池内等权买入持有净值（第二基线，用于归因对照）。"""
    close = get_panel(start, end)["close"]
    norm = close / close.bfill().iloc[0]
    return norm.mean(axis=1, skipna=True)


@st.cache_data(show_spinner="正在计算因子并做 IC 检验（首次约 1 分钟）…")
def get_artifacts(req_key: str) -> PreparedArtifacts:
    """因子预处理 + 样本内 IC 筛选 + 合成 + 择时（按因子相关参数缓存）。

    两级缓存：
        1. 磁盘缓存（data_cache/prepared/*.pkl）：跨进程复用，重启应用或
           换一个命令窗口启动都无需重算，适合答辩前预热；
        2. Streamlit 内存缓存：同一会话内多次切换参数时免重复读盘。

    参数 req_key 是 BacktestRequest.cache_key() 的字符串；
    函数内部用"默认值 + 覆盖字段"还原请求，避免 Streamlit 对 dataclass 的哈希问题。
    """
    art_dir = ROOT / "data_cache" / "prepared"
    art_dir.mkdir(parents=True, exist_ok=True)
    # 用缓存键的哈希做文件名，避免参数里的特殊字符影响路径
    digest = hashlib.md5(req_key.encode("utf-8")).hexdigest()[:16]
    pkl = art_dir / f"artifacts_{digest}.pkl"

    if pkl.exists():
        try:
            with pkl.open("rb") as f:
                return pickle.load(f)
        except Exception:
            # 缓存损坏（例如上次写入中断）：删掉重算，不影响主流程
            pkl.unlink(missing_ok=True)

    k = json.loads(req_key)
    req = BacktestRequest(**{**asdict(BacktestRequest()), **k})
    cfg = build_config(req)
    panel = get_panel(req.start, req.end)
    strategy = MFStrategy(cfg, get_loader(), panel)
    art = strategy.prepare()

    with pkl.open("wb") as f:
        pickle.dump(art, f)
    return art


# ---------------------------------------------------------------- 运行回测


def run_backtest(req: BacktestRequest) -> dict:
    """执行一次完整回测，返回供页面渲染的全部数据。

    返回 dict：
        nav        策略净值（日频）
        daily      每日账户（现金/市值/总资产/持仓数）
        fills      成交明细
        stats      指标表（DataFrame，策略 vs 基准）
        benchmarks 基准净值 / 池内等权净值
        artifacts  因子检验产物（IC、分层、入选名单）
    """
    panel = get_panel(req.start, req.end)
    art = get_artifacts(req.cache_key())
    cfg = build_config(req)

    # 用预处理产物构造"零计算"策略：只做打分排序，毫秒级
    strategy = PreparedMFStrategy(
        art,
        panel,
        top_pct=req.top_pct,
        max_weight=req.max_weight,
        use_timing=req.timing_enabled,
    )

    rebal = rebalance_dates(panel["close"].index, req.rebalance)
    engine = Engine(cfg, panel)
    result = engine.run(strategy, req.start, req.end, rebal)

    bench = get_benchmark(req.start, req.end)
    eq = get_equal_weight(req.start, req.end)

    stats = perf_stats_table(result["nav"], bench)
    return {
        "nav": result["nav"],
        "daily": result["daily"],
        "fills": result["fills"],
        "stats": stats,
        "bench": bench,
        "equal_weight": eq,
        "artifacts": art,
        "final_value": result["final_value"],
    }


# ---------------------------------------------------------------- 衍生数据


def holdings_from_fills(fills: pd.DataFrame, close: pd.Series) -> pd.DataFrame:
    """由成交明细还原"期末持仓"。

    说明：
        引擎只输出成交流水，这里按 (买入 +、卖出 −) 累加股数，
        再乘以期末收盘价得到市值与权重。零股/已清仓的股票会被过滤。
    """
    if fills is None or len(fills) == 0:
        return pd.DataFrame()

    signed = np.where(fills["side"] == "buy", fills["qty"], -fills["qty"])
    qty = pd.Series(signed, index=fills["code"]).groupby(level=0).sum()
    qty = qty[qty > 0]

    px = close.reindex(qty.index)
    mv = qty * px
    total = float(mv.sum()) if len(mv) else 0.0

    out = pd.DataFrame(
        {
            "代码": qty.index,
            "持股数": qty.values,
            "期末价": px.values,
            "市值": mv.values,
        }
    )
    out["权重"] = out["市值"] / total if total > 0 else 0.0
    return out.sort_values("市值", ascending=False).reset_index(drop=True)


@st.cache_data(show_spinner="正在构造 FF3 因子并回归…")
def get_attribution(start: str, end: str, nav_json: str) -> dict:
    """超额收益分解 + FF3 回归（按区间与净值缓存，避免每次切页重算）。

    参数 nav_json 是 nav.to_json() 的结果，形如 {"1704067200000": 1.0, ...}
    （键是毫秒时间戳）。这里用 json.loads 显式还原，而不是 pd.read_json：
    pandas 3.x 的 read_json 会把普通字符串当作**文件路径**，直接传字符串会报
    FileNotFoundError（这是我们实际踩过的坑）。
    """
    obj = json.loads(nav_json)
    if not obj:
        raise ValueError("净值序列为空，无法做归因")
    idx = pd.to_datetime([int(k) for k in obj.keys()], unit="ms")
    nav = pd.Series(list(obj.values()), index=idx, dtype=float).sort_index()

    bench = get_benchmark(start, end)
    eq = get_equal_weight(start, end)

    decomp = attr.return_decomposition(nav, bench, eq)
    capm = attr.capm_regression(nav, bench)

    # 构造 FF3 需要市值与 PB 矩阵：从缓存逐只读取估值
    panel = get_panel(start, end)
    close = panel["close"].reindex(nav.index)
    loader = get_loader()
    mv_cols, pb_cols = {}, {}
    for code in close.columns:
        try:
            v = loader.load_valuation(code).set_index("date")
            mv_cols[code] = v["total_mv"].reindex(close.index).ffill()
            pb_cols[code] = v["pb"].reindex(close.index).ffill()
        except Exception:
            continue
    factors = attr.build_ff3_factors(
        close, pd.DataFrame(mv_cols, index=close.index), pd.DataFrame(pb_cols, index=close.index)
    )
    ff3 = attr.ff3_regression(nav, factors)

    return {"decomp": decomp, "capm": capm, "ff3": ff3, "factors": factors}


@st.cache_data(show_spinner=False)
def get_data_coverage() -> pd.DataFrame:
    """统计本地缓存的数据覆盖情况（页面"数据"页展示）。"""
    root = ROOT / "data_cache"
    rows = []
    for name, label in [
        ("daily", "个股行情"),
        ("valuation", "估值（市值/PE/PB）"),
        ("roe", "年度 ROE"),
        ("meta", "元数据（成分股/指数/行业）"),
    ]:
        d = root / name
        n = len(list(d.glob("*.parquet"))) if d.exists() else 0
        rows.append({"类别": label, "文件数": n})
    return pd.DataFrame(rows)
