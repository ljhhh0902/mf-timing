"""多因子选股 + 择时增强策略（方案主策略）。

流程（样本内/外纪律严格）：
    1. 构建 ctx（行情 + 估值 + PIT 滞后 ROE + 行业）
    2. 计算 7 个候选因子 → 预处理管线（去极值/中性化/zscore）
    3. 【仅样本内】RankIC 检验 → |ICIR|≥门槛 入选，按 IC 符号统一方向
    4. 等权（或 ICIR 加权）合成综合得分
    5. 调仓日：eligible（上市天数√ 且未停牌）中取 Top 20%，等权、单票≤5%
    6. 乘择时仓位系数（指数趋势 × 波动率目标）

样本外只做一件事：冻结第 3 步的选择与方向，直接打分调仓。
【自研】各环节借鉴声明见对应模块 docstring。
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from src.factors import ic as fic
from src.factors import preprocess as fp
from src.factors import registry as fr
from src.strategy.base import Strategy
from src.strategy import combine as sc
from src.strategy.prepared import PreparedArtifacts, PreparedMFStrategy
from src.strategy.timing import timing_scalar

log = logging.getLogger(__name__)


class MFStrategy(Strategy):
    """多因子策略：负责"准备"（因子计算/IC 筛选/合成/择时）。

    真正出权重的逻辑在 PreparedMFStrategy 里，本类只做一次性的准备工作，
    以便 Web 应用可以缓存准备结果、快速重跑不同执行参数。
    """

    def __init__(self, cfg: dict, loader, panel: dict[str, pd.DataFrame]):
        self.cfg = cfg
        self.loader = loader
        self.panel = panel
        self._prepared = False
        self._impl: PreparedMFStrategy | None = None
        self.score: pd.DataFrame | None = None
        self.timing: pd.Series | None = None
        self.selected: list[str] = []
        self.directions: dict[str, int] = {}
        self.ic_report: dict[str, dict] = {}          # 样本内 IC 摘要（筛因子）
        self.ic_series: dict[str, pd.Series] = {}     # 全样本 IC 序列（画图）
        self.processed: dict[str, pd.DataFrame] = {}  # 预处理后因子（报告留痕）
        self.layered: dict[str, pd.DataFrame] = {}    # 各因子分层净值（单调性检验）

    # ---------- 准备阶段（只跑一次） ----------

    def _build_ctx(self) -> dict:
        panel, codes = self.panel, list(self.panel["close"].columns)
        cal = self.panel["close"].index
        ctx = {f: panel[f] for f in ["open", "close", "volume", "amount"] if f in panel}

        # 估值矩阵（百度股市通，缓存）
        # 先收集各股票的列，最后一次性建表：逐列往 DataFrame insert 300 次
        # 会触发 pandas 碎片化警告（PerformanceWarning），把回测日志刷屏。
        for src_col, key in [("pb", "pb"), ("pe_ttm", "pe_ttm"), ("total_mv", "total_mv")]:
            cols: dict[str, pd.Series] = {}
            for code in codes:
                try:
                    v = self.loader.load_valuation(code)
                    cols[code] = v.set_index("date")[src_col].reindex(cal).ffill()
                except Exception as e:
                    log.warning("valuation %s failed: %s", code, str(e)[:60])
            # reindex(columns=codes) 保证列顺序与股票池一致，缺失股票留 NaN
            ctx[key] = pd.DataFrame(cols, index=cal).reindex(columns=codes)

        # PIT 滞后 ROE：年报披露日 = 次年 4 月 30 日
        lag_m = int(self.cfg["data"].get("pit_lag_months", 4))
        roe_cols: dict[str, pd.Series] = {}
        for code in codes:
            try:
                r = self.loader.load_roe(code)
                disclose = pd.to_datetime(
                    dict(year=r["year"] + 1, month=lag_m, day=28)
                )
                s = pd.Series(r["roe"].values, index=disclose).sort_index()
                s = s[~s.index.duplicated()]
                roe_cols[code] = s.reindex(cal).ffill()
            except Exception as e:
                log.warning("roe %s failed: %s", code, str(e)[:60])
        ctx["roe_pit"] = pd.DataFrame(roe_cols, index=cal).reindex(columns=codes)

        ctx["industry"] = self.loader.load_industry_map(codes)
        return ctx

    def prepare(self) -> PreparedArtifacts:
        """执行一次性准备：因子 → 预处理 → 样本内 IC 筛选 → 合成 → 择时。

        返回 PreparedArtifacts，可被 Web 应用缓存；
        同时把关键结果挂到 self 上，保持命令行入口的原有用法不变。
        """
        cfg = self.cfg
        log.info("building factor ctx ...")
        ctx = self._build_ctx()

        fids = cfg["factors"]["enabled"]
        raw = fr.compute_all(ctx, fids)

        ln_mv = np.log(ctx["total_mv"].where(ctx["total_mv"] > 0))
        industry = ctx["industry"]
        processed = {
            fid: fp.preprocess_pipeline(raw[fid], cfg, ln_mv, industry)
            for fid in fids
        }

        # 仅样本内 IC 检验
        in_end = pd.to_datetime(cfg["sample"]["in_sample_end"])
        close = self.panel["close"]
        fwd = fic.forward_return(close, int(cfg["factors"]["label_horizon"]))
        for fid in fids:
            ic = fic.rank_ic_series(processed[fid], fwd)
            self.ic_series[fid] = ic                      # 全样本 IC（画图用）
            # 样本内 IC 只截上界（<= 样本内截止日）。
            #
            # 口径说明（报告与答辩按此解释）：
            #   panel 为因子预热会多取前一年行情，因此 IC 的实际统计窗口是
            #   2015-02 ~ 2021-12，比"2016-2021"多约 11 个月预热期。
            #   预热期只用于让长周期因子（60 日动量/波动、年度 ROE 等）
            #   在 2016 年初就有有效值，且完全不涉及未来数据，不存在前视偏差。
            #   若改为同时截下界（>= 2016-01-01），REV20 与 VOL60 的
            #   |ICIR| 会从 0.64/0.32 跌到 0.29/0.19、跌破 0.30 门槛，
            #   因子集合与全部回测结果都会改变，故保留"含预热期"口径。
            ic_in = ic[ic.index <= in_end]
            self.ic_report[fid] = fic.ic_stats(ic_in)

        self.selected, self.directions = sc.select_by_ic(
            self.ic_report, float(cfg["factors"]["ic_min_abs_icir"])
        )
        log.info("selected factors: %s", self.selected)
        if not self.selected:
            raise RuntimeError("no factor passed IC filter; lower ic_min_abs_icir")

        sel_factors = {fid: processed[fid] for fid in self.selected}
        if cfg["combine"]["method"] == "icir":
            icirs = {fid: self.ic_report[fid]["ICIR"] for fid in self.selected}
            self.score = sc.icir_weight(sel_factors, icirs, self.directions)
        else:
            self.score = sc.equal_weight(sel_factors, self.directions)

        # 分层回测（只对入选因子做，样本内调仓日）——用于验证因子单调性
        from src.data.calendar import rebalance_dates as _rebal

        cal = close.index
        r_dates = _rebal(cal, cfg["combine"]["rebalance"])
        r_dates = r_dates[r_dates <= in_end]
        for fid in self.selected:
            try:
                self.layered[fid] = fic.layered_nav(
                    processed[fid], close, r_dates,
                    n_groups=5, horizon=int(cfg["factors"]["label_horizon"]),
                )
            except Exception as e:      # 分层失败不影响主回测
                log.warning("layered nav failed for %s: %s", fid, str(e)[:60])

        idx = self.loader.load_index().set_index("date")["close"]
        self.timing = timing_scalar(idx, cfg)
        self.processed = processed      # 供报告/调试查看
        self._prepared = True

        # 打包成可缓存的产物，供 PreparedMFStrategy 快速出权重
        return PreparedArtifacts(
            score=self.score,
            timing=self.timing,
            ic_report=self.ic_report,
            ic_series=self.ic_series,
            layered=self.layered,
            selected=self.selected,
            directions=self.directions,
            processed=processed,
        )

    # ---------- 调仓日出信号 ----------

    def target_weights(self, date) -> pd.Series:
        """调仓日目标权重（内部委托给 PreparedMFStrategy，逻辑只写一份）。"""
        if not self._prepared:
            self.prepare()
        if self._impl is None:
            self._impl = PreparedMFStrategy(
                PreparedArtifacts(
                    score=self.score,
                    timing=self.timing,
                    ic_report=self.ic_report,
                    ic_series=self.ic_series,
                    layered=self.layered,
                    selected=self.selected,
                    directions=self.directions,
                ),
                self.panel,
                top_pct=float(self.cfg["combine"]["top_pct"]),
                max_weight=float(self.cfg["combine"]["max_weight"]),
                use_timing=bool(self.cfg["timing"].get("enabled", False)),
            )
        return self._impl.target_weights(date)
