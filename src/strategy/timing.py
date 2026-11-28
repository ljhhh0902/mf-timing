"""择时仓位调节器（课程 ch3 + ch4 方法）。

双信号相乘，输出每日仓位系数 s ∈ [pos_low, 1.0]：
1. 趋势过滤（ch3A 均线系统）：指数收盘价 vs MA20 / MA60 三档仓位；
2. 波动率目标（ch4 风险度量）：s_vol = min(1, σ_target / σ_realized)。

只用 t 日及以前的指数数据，t 日收盘生效 —— 无未来函数。
【自研】
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def timing_scalar(index_close: pd.Series, cfg: dict) -> pd.Series:
    t = cfg["timing"]
    if not t.get("enabled", True):
        return pd.Series(1.0, index=index_close.index)

    ma_s = index_close.rolling(int(t["ma_short"])).mean()
    ma_l = index_close.rolling(int(t["ma_long"])).mean()

    s_trend = pd.Series(np.nan, index=index_close.index)
    s_trend[index_close > ma_l] = float(t["pos_high"])
    s_trend[(index_close > ma_s) & (index_close <= ma_l)] = float(t["pos_mid"])
    s_trend[index_close <= ma_s] = float(t["pos_low"])
    s_trend = s_trend.ffill().fillna(float(t["pos_low"]))

    ret = index_close.pct_change()
    vol = ret.rolling(int(t["vol_window"])).std() * np.sqrt(252)
    s_vol = (float(t["vol_target"]) / vol).clip(upper=1.0).fillna(1.0)

    return (s_trend * s_vol).clip(0.0, 1.0)
