"""归因分析脚本：读取回测结果，输出收益分解表与 CAPM/FF3 回归结果。

前置条件：先跑完 run_backtest.py（需要 reports/nav.csv 与 data_cache）。

产出：
    reports/attribution.csv       收益三层分解表
    reports/ff3_regression.csv    CAPM 与 FF3 回归系数、t 值、R²

用法：
    python scripts/analyze_attribution.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import yaml

# 允许从项目根目录直接运行
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.analytics import attribution as attr  # noqa: E402
from src.data.loader import DataLoader  # noqa: E402


def equal_weight_nav(close: pd.DataFrame) -> pd.Series:
    """池内等权买入持有净值（第二基线）。

    口径说明：
        - 每只股票在自身首个有效价格处归一化，再对横截面取均值；
        - 未上市/停牌的股票当日不占权重（NaN 被 skipna 跳过）；
        - 不计交易成本与整手约束，仅用于归因对照。
    """
    norm = close / close.bfill().iloc[0]
    return norm.mean(axis=1, skipna=True)


def main() -> None:
    cfg = yaml.safe_load((ROOT / "configs" / "default.yaml").read_text(encoding="utf-8"))
    loader = DataLoader(cfg)

    # ---------- 读取主回测结果 ----------
    nav = pd.read_csv(ROOT / "reports" / "nav.csv", index_col=0, parse_dates=True).iloc[:, 0]
    start, end = nav.index[0], nav.index[-1]

    # ---------- 基准与池内等权 ----------
    idx = loader.load_index().set_index("date")["close"]
    bench = idx[(idx.index >= start) & (idx.index <= end)]
    bench = bench.reindex(nav.index).ffill()
    bench = bench / bench.iloc[0]

    panel = loader.get_panel(["close"], str(start.date()), str(end.date()))
    close = panel["close"].reindex(nav.index)
    eq = equal_weight_nav(close)

    # ---------- 1) 收益三层分解 ----------
    decomp = attr.return_decomposition(nav, bench, eq)
    decomp.to_csv(ROOT / "reports" / "attribution.csv", encoding="utf-8-sig")
    print("\n===== 超额收益分解（月频算术平均，年化 %） =====")
    print(decomp.to_string())

    # ---------- 2) CAPM 回归 ----------
    capm = attr.capm_regression(nav, bench)
    print("\n===== CAPM 单因子回归 =====")
    for k, v in capm.items():
        print(f"  {k}: {v:.4f}" if isinstance(v, float) else f"  {k}: {v}")

    # ---------- 3) FF3 因子与回归 ----------
    # 估值数据从缓存读取，拼成矩阵后构造 2×3 组合。
    # 用 dict 收集列再一次性 concat，避免逐列 insert 造成 DataFrame 碎片化（很慢）。
    codes = list(close.columns)
    mv_cols, pb_cols = {}, {}
    for code in codes:
        try:
            v = loader.load_valuation(code).set_index("date")
            mv_cols[code] = v["total_mv"].reindex(close.index).ffill()
            pb_cols[code] = v["pb"].reindex(close.index).ffill()
        except Exception:
            continue
    mv = pd.DataFrame(mv_cols, index=close.index)
    pb = pd.DataFrame(pb_cols, index=close.index)

    factors = attr.build_ff3_factors(close, mv, pb)
    ff3 = attr.ff3_regression(nav, factors)
    print("\n===== Fama-French 三因子回归 =====")
    for k, v in ff3.items():
        print(f"  {k}: {v:.4f}" if isinstance(v, float) else f"  {k}: {v}")

    # ---------- 落盘 ----------
    reg = pd.DataFrame({"CAPM": capm, "FF3": ff3})
    reg.to_csv(ROOT / "reports" / "ff3_regression.csv", encoding="utf-8-sig")
    print("\n已输出: reports/attribution.csv, reports/ff3_regression.csv")


if __name__ == "__main__":
    main()
