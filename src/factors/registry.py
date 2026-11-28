"""因子注册表。

每个因子 = 元数据(FactorMeta) + compute(ctx) -> date×stock 矩阵。
ctx 提供：open/high/low/close/volume/amount（行情）+ total_mv/pe_ttm/pb（估值）
        + roe_pit（按披露滞后的年度 ROE 日频矩阵）+ industry（行业映射）。
【借鉴】元数据字段设计参考 Vibe-Trading factors/registry.py 的 __alpha_meta__；
【自研】注册、校验与计算实现。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass(frozen=True)
class FactorMeta:
    id: str
    theme: str                      # value/quality/momentum/reversal/lowvol/size
    direction: int                  # 预期方向 +1/-1（最终以样本内 IC 检验为准）
    columns_required: tuple[str, ...]
    min_warmup_bars: int            # 预热期：前 N 个交易日的因子值不可用
    formula: str = ""               # 展示用公式
    desc: str = ""


_REGISTRY: dict[str, tuple[FactorMeta, callable]] = {}


def register(meta: FactorMeta):
    def deco(fn):
        _REGISTRY[meta.id] = (meta, fn)
        return fn

    return deco


def get_meta(fid: str) -> FactorMeta:
    return _REGISTRY[fid][0]


def list_factors() -> pd.DataFrame:
    rows = []
    for fid, (meta, _) in _REGISTRY.items():
        rows.append(
            {
                "id": fid,
                "theme": meta.theme,
                "direction": meta.direction,
                "warmup": meta.min_warmup_bars,
                "formula": meta.formula,
                "desc": meta.desc,
            }
        )
    return pd.DataFrame(rows).set_index("id")


def compute_factor(fid: str, ctx: dict) -> pd.DataFrame:
    meta, fn = _REGISTRY[fid]
    missing = [c for c in meta.columns_required if c not in ctx]
    if missing:
        raise KeyError(f"factor {fid} missing ctx columns: {missing}")
    out = fn(ctx)
    if meta.min_warmup_bars > 0:
        out.iloc[: meta.min_warmup_bars] = float("nan")
    return out


def compute_all(ctx: dict, fids: list[str] | None = None) -> dict[str, pd.DataFrame]:
    fids = fids or list(_REGISTRY)
    return {fid: compute_factor(fid, ctx) for fid in fids}


# 导入即注册全部因子
from src.factors import zoo  # noqa: E402,F401
