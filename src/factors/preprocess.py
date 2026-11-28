"""因子预处理管线（严格按课程 ch5B 顺序）：

    原始因子 → MAD 去极值 → 市值/行业中性化（截面回归取残差）→ 截面 zscore

【借鉴】MAD 去极值（median ± n×1.4826×MAD）与按日截面分组标准化的实现思路
来自 qlib processor.py（RobustZScoreNorm / CSZScoreNorm）；
【自研】中性化回归（ch5B 课件公式 F_neutral = F_raw − β·lnMV − α）与全部代码。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

MAD_K = 1.4826  # 正态分布下 MAD 与标准差的一致换算系数


def winsorize_mad(df: pd.DataFrame, n: float = 5.0) -> pd.DataFrame:
    """逐日截面 MAD 截断去极值。"""
    med = df.median(axis=1)
    mad = (df.sub(med, axis=0)).abs().median(axis=1) * MAD_K
    upper = med + n * mad
    lower = med - n * mad
    return df.clip(lower, upper, axis=0)


def zscore_cs(df: pd.DataFrame) -> pd.DataFrame:
    """逐日截面 zscore（跨股票标准化）。"""
    mu = df.mean(axis=1)
    sd = df.std(axis=1, ddof=1).replace(0, np.nan)
    return df.sub(mu, axis=0).div(sd, axis=0)


def neutralize(
    df: pd.DataFrame,
    ln_mv: pd.DataFrame | None = None,
    industry: pd.Series | None = None,
) -> pd.DataFrame:
    """逐日截面回归取残差，剔除市值与行业的线性影响（ch5B）。

    df: 因子矩阵 date×stock；ln_mv: 对数市值矩阵；industry: stock→行业 映射。
    回归自变量 = [常数, lnMV, 行业哑变量]，残差即中性化因子。
    """
    out = df.copy()
    codes = df.columns
    ind_dummies = None
    if industry is not None:
        ind = industry.reindex(codes).fillna("未知")
        ind_dummies = pd.get_dummies(ind, drop_first=True).astype(float)
        ind_dummies.index = codes

    for dt in df.index:
        y = df.loc[dt].values.astype(float)
        valid = ~np.isnan(y)
        if valid.sum() < 30:  # 截面样本太少不回归
            continue
        xs = [np.ones(valid.sum())]
        if ln_mv is not None:
            x_mv = ln_mv.loc[dt].values.astype(float)
            valid &= ~np.isnan(x_mv)
            if valid.sum() < 30:
                continue
            xs = [np.ones(valid.sum())]
            xs.append(x_mv[valid])
        if ind_dummies is not None:
            xs.append(ind_dummies.values[valid])
        X = np.column_stack(xs)
        beta, *_ = np.linalg.lstsq(X, y[valid], rcond=None)
        resid = y[valid] - X @ beta
        row = np.full(len(codes), np.nan)
        row[valid] = resid
        out.loc[dt] = row
    return out


def preprocess_pipeline(
    factor: pd.DataFrame,
    cfg: dict,
    ln_mv: pd.DataFrame | None = None,
    industry: pd.Series | None = None,
) -> pd.DataFrame:
    """去极值 → 中性化 → zscore。"""
    n = float(cfg["factors"].get("winsorize_mad", 5.0))
    out = winsorize_mad(factor, n)
    neutral_targets = set(cfg["factors"].get("neutralize", []))
    use_mv = ln_mv if "size" in neutral_targets else None
    use_ind = industry if "industry" in neutral_targets else None
    if use_mv is not None or use_ind is not None:
        out = neutralize(out, use_mv, use_ind)
        out = winsorize_mad(out, n)  # 中性化后再截断一次
    return zscore_cs(out)
