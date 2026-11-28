"""超额收益归因（对应课程 ch4 资产定价 + 作业要求"说明超额收益来源"）。

本模块回答两个问题：
    1. 策略相对基准的超额收益，来自"股票池本身"还是"因子选股"？
       → return_decomposition：把超额按 基准 → 池内等权 → 策略 逐层拆开。
    2. 策略收益能被哪些风险因子解释？剩下多少真正的 alpha？
       → capm_regression（单因子）与 ff3_regression（Fama-French 三因子）。

实现约定：
    - 全部使用**月频**收益（与月频调仓一致），月末最后交易日为观测点；
    - 无风险利率取 0（课程项目常用简化，报告中需注明）；
    - 回归用普通最小二乘，t 统计量按经典 OLS 标准误计算；
      样本量约 120 个月，不做 Newey-West 修正，报告中说明该局限。
【自研】FF3 因子构造与回归代码均为本组实现，未调用第三方因子库。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ---------------------------------------------------------------- 工具函数


def to_monthly(nav: pd.Series) -> pd.Series:
    """日频净值 → 月频收益（月末最后一个交易日的净值算环比）。"""
    nav = nav.dropna().sort_index()
    m = nav.resample("ME").last()
    return m.pct_change().dropna()


def ols(y: np.ndarray, X: np.ndarray) -> dict:
    """带截距的 OLS 回归，返回系数、t 统计量与 R²。

    参数:
        y: 因变量（T,）
        X: 自变量（T, k），函数内部自动加一列常数项
    返回:
        coef     系数（第 0 个是截距 alpha）
        tstat    t 统计量
        r2       拟合优度
        n        样本数
    """
    y = np.asarray(y, dtype=float)
    X = np.asarray(X, dtype=float)
    if X.ndim == 1:
        X = X.reshape(-1, 1)

    T, k = X.shape
    Xc = np.column_stack([np.ones(T), X])          # 加截距列
    beta, *_ = np.linalg.lstsq(Xc, y, rcond=None)

    resid = y - Xc @ beta
    dof = max(T - (k + 1), 1)
    sigma2 = float(resid @ resid) / dof
    # 协方差矩阵 = sigma^2 * (X'X)^-1；用 pinv 防止共线性导致奇异
    cov = sigma2 * np.linalg.pinv(Xc.T @ Xc)
    se = np.sqrt(np.diag(cov))

    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float(resid @ resid) / ss_tot if ss_tot > 0 else np.nan

    return {
        "coef": beta,
        "tstat": beta / se,
        "r2": r2,
        "n": T,
    }


# ---------------------------------------------------------------- FF3 因子构造


def build_ff3_factors(
    close: pd.DataFrame,
    total_mv: pd.DataFrame,
    pb: pd.DataFrame,
    min_stocks: int = 30,
) -> pd.DataFrame:
    """用本地数据构造 Fama-French 三因子（月度）。

    构造流程（每月末 t）：
        1. 取当月最后一个交易日仍可交易（有收盘价、市值>0、PB>0）的股票；
        2. 按总市值中位数分成 小(S)/大(B) 两组；
        3. 每组内再按 BP=1/PB 的 30%/70% 分位分成 低(L)/中(N)/高(H)，得到 6 组；
        4. 组内等权持有下个月，得到 6 个组合收益；
        5. SMB = 小市值三组均值 − 大市值三组均值；HML = 高BP两组均值 − 低BP两组均值。

    实现说明：
        用"分组标签 + groupby 求均值"而不是多个布尔掩码相与。
        原因：不同掩码的索引长度不一致时，pandas 对齐会产生 NaN，
        再用作布尔索引会报 "Unalignable boolean Series"；分组标签法没有这个问题，
        代码也更好读。

    参数:
        close:     date×stock 收盘价（前复权）
        total_mv:  date×stock 总市值
        pb:        date×stock 市净率
        min_stocks: 单月有效股票数下限，低于该值跳过该月
    返回:
        DataFrame(index=月末日期, columns=[MKT, SMB, HML])
        MKT 为该月股票池等权收益（作为市场组合代理，报告中说明）
    """
    # 月末快照
    close_m = close.resample("ME").last()
    mv_m = total_mv.reindex(close_m.index).ffill()
    pb_m = pb.reindex(close_m.index).ffill()

    # 下月收益：t 月末 → t+1 月末
    ret_next = close_m.pct_change().shift(-1)

    rows = []
    idx_all = close_m.index
    for i, dt in enumerate(idx_all[:-1]):        # 最后一个月没有"下月收益"
        px = close_m.loc[dt]
        valid = px.notna() & (mv_m.loc[dt] > 0) & (pb_m.loc[dt] > 0)
        codes = valid[valid].index
        if len(codes) < min_stocks:
            continue

        # 只保留"下月有收益"的股票，避免用缺失收益参与分组
        r_next = ret_next.loc[dt, codes].dropna()
        codes = r_next.index
        if len(codes) < min_stocks:
            continue

        size = np.log(mv_m.loc[dt, codes])
        bp = 1.0 / pb_m.loc[dt, codes]

        # 1) 规模二分：S / B
        group = pd.Series("B", index=codes)
        group[size <= size.median()] = "S"

        # 2) 组内 BP 三分：L / N / H（用 30% / 70% 分位）
        for s in ("S", "B"):
            members = group[group == s].index
            b = bp.reindex(members)
            lo, hi = b.quantile(0.3), b.quantile(0.7)
            label = pd.Series(s + "N", index=members)      # 默认中组
            label[b <= lo] = s + "L"
            label[b >= hi] = s + "H"
            group.loc[members] = label

        # 3) 六组等权收益
        rets = r_next.groupby(group).mean()

        def _avg(keys: list[str]) -> float:
            """取若干组收益的均值；缺失组自动忽略。"""
            vals = [rets[k] for k in keys if k in rets.index]
            return float(np.mean(vals)) if vals else np.nan

        r_small = _avg(["SL", "SN", "SH"])
        r_big = _avg(["BL", "BN", "BH"])
        r_high = _avg(["SH", "BH"])
        r_low = _avg(["SL", "BL"])

        # 关键：收益区间是 (dt, dt+1]，标签必须记在**区间结束日**（下一个月末）。
        # 否则与策略的"当月收益"错位一个月，回归会出现 beta≈0、R²≈0 的假象。
        realize_date = idx_all[i + 1]

        rows.append(
            {
                "date": realize_date,
                "MKT": float(r_next.mean()),     # 池内等权收益，作为市场代理
                "SMB": r_small - r_big,
                "HML": r_high - r_low,
            }
        )

    return pd.DataFrame(rows).set_index("date").dropna()


# ---------------------------------------------------------------- 归因分析


def return_decomposition(
    strategy_nav: pd.Series,
    bench_nav: pd.Series,
    equal_weight_nav: pd.Series,
) -> pd.DataFrame:
    """超额收益三层分解（月频算术平均，单位：年化 %）。

        策略 − 基准 = (池内等权 − 基准) + (策略 − 池内等权)
                        └ 池子效应 ┘      └ 选股效应 ┘

    为什么用算术平均而不是几何年化：
        分解要求"各项相加等于总超额"，算术平均满足可加性；
        几何年化不可加，只适合单独报告。报告中会同时给出几何年化。
    """
    rs = to_monthly(strategy_nav)
    rb = to_monthly(bench_nav)
    re = to_monthly(equal_weight_nav)

    df = pd.concat([rs, rb, re], axis=1, join="inner").dropna()
    df.columns = ["策略", "基准", "池内等权"]

    ann = df.mean() * 12 * 100                    # 年化算术平均收益（%）
    excess_total = ann["策略"] - ann["基准"]
    pool_effect = ann["池内等权"] - ann["基准"]
    stock_effect = ann["策略"] - ann["池内等权"]

    out = pd.DataFrame(
        {
            "年化收益(%)": ann.round(2),
        }
    )
    out.loc["超额合计"] = excess_total
    out.loc["  其中：池子效应"] = pool_effect
    out.loc["  其中：选股效应"] = stock_effect

    # 校验：两项之和应等于总超额（浮点误差内）
    residual = excess_total - (pool_effect + stock_effect)
    assert abs(residual) < 1e-6, f"分解不闭合，残差 {residual}"
    return out


def capm_regression(strategy_nav: pd.Series, bench_nav: pd.Series) -> dict:
    """CAPM 单因子回归：r_strategy = α + β·r_benchmark + ε。

    返回年化 alpha、beta、t 值、R²。
    """
    rs = to_monthly(strategy_nav)
    rb = to_monthly(bench_nav)
    df = pd.concat([rs, rb], axis=1, join="inner").dropna()
    res = ols(df.iloc[:, 0].values, df.iloc[:, 1].values)

    return {
        "年化alpha(%)": float(res["coef"][0] * 12 * 100),
        "alpha_t值": float(res["tstat"][0]),
        "beta": float(res["coef"][1]),
        "beta_t值": float(res["tstat"][1]),
        "R2": float(res["r2"]),
        "样本月数": int(res["n"]),
    }


def ff3_regression(strategy_nav: pd.Series, factors: pd.DataFrame) -> dict:
    """Fama-French 三因子回归：r = α + β1·MKT + β2·SMB + β3·HML + ε。

    参数:
        strategy_nav: 策略日频净值
        factors:      build_ff3_factors 的输出（月度 MKT/SMB/HML）
    返回:
        年化 alpha、三个因子暴露及 t 值、R²
    """
    rs = to_monthly(strategy_nav)
    df = pd.concat([rs.rename("ret"), factors], axis=1, join="inner").dropna()
    if len(df) < 24:
        return {"error": f"样本不足（{len(df)} 个月）"}

    res = ols(df["ret"].values, df[["MKT", "SMB", "HML"]].values)
    return {
        "年化alpha(%)": float(res["coef"][0] * 12 * 100),
        "alpha_t值": float(res["tstat"][0]),
        "MKT_beta": float(res["coef"][1]),
        "MKT_t值": float(res["tstat"][1]),
        "SMB_beta": float(res["coef"][2]),
        "SMB_t值": float(res["tstat"][2]),
        "HML_beta": float(res["coef"][3]),
        "HML_t值": float(res["tstat"][3]),
        "R2": float(res["r2"]),
        "样本月数": int(res["n"]),
    }
