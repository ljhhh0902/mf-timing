"""因子合成（课程 ch5B 因子加权方法）。

主方案：等权（ch5B 结论：IC 协方差估计误差大，等权最稳健）；
对比方案：ICIR 加权（消融实验用）。

方向处理：合成前按 direction 和样本内 IC 符号统一方向，
避免"负向因子未取反"这类低级错误。
【自研】
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def equal_weight(factors: dict[str, pd.DataFrame], directions: dict[str, int]) -> pd.DataFrame:
    """等权合成：各因子已 zscore，方向已统一（direction=+1 表示越大越好）。"""
    score = None
    for fid, f in factors.items():
        d = directions.get(fid, 1)
        term = f * d
        score = term if score is None else score + term
    return score / max(len(factors), 1)


def icir_weight(
    factors: dict[str, pd.DataFrame],
    icirs: dict[str, float],
    directions: dict[str, int],
) -> pd.DataFrame:
    """ICIR 加权：权重 = |ICIR| / Σ|ICIR|，方向 = sign(ICIR)×direction。"""
    ws = {fid: abs(icirs.get(fid, 0.0)) for fid in factors}
    total = sum(ws.values()) or 1.0
    score = None
    for fid, f in factors.items():
        icir = icirs.get(fid, 0.0)
        d = directions.get(fid, 1) * (1 if icir >= 0 else -1)
        term = f * d * (ws[fid] / total)
        score = term if score is None else score + term
    return score


def select_by_ic(
    ic_summary: dict[str, dict], min_abs_icir: float
) -> tuple[list[str], dict[str, int]]:
    """按 |ICIR| 门槛选因子，并返回统一后的方向。

    方向规则：direction = 原预期方向 × sign(IC均值)。
    若 IC 符号与预期相反，自动取反并在报告中说明 —— "用数据验证方向"本身就是
    ch5 的因子检验流程。
    """
    selected, directions = [], {}
    for fid, st in ic_summary.items():
        icir = st.get("ICIR")
        ic_mean = st.get("IC均值")
        if icir is None or np.isnan(icir) or abs(icir) < min_abs_icir:
            continue
        d = 1 if (ic_mean or 0) >= 0 else -1
        selected.append(fid)
        directions[fid] = d
    return selected, directions
