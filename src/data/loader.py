"""akshare 数据接入 + panel 构建。

对外契约（数据层唯一出口）：
    panel = loader.get_panel(fields=["open","close","volume",...], start, end)
    返回 dict[str, DataFrame]，每个字段一张 date × stock 矩阵，索引为交易日。

实现要点：
- 每只股票的原始数据各自缓存为一个 parquet（见 cache.py），全量只拉一次；
- 停牌日：该股票当日无行情 → 在 panel 中记为 NaN，并生成 suspended 掩码；
  引擎看到 suspended 会跳过交易，估值时用前收盘价（见 engine/portfolio.py）。
- min_listed_days 的近似：额外向前多拉 1 年数据锚定上市时间，
  剔除在样本起点前 250 个交易日内才首次出现的次新股（报告中披露的近似处理）。

【自研】借鉴说明见 src/data/__init__.py。
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

from src.data.cache import Cache
from src.data.calendar import build_calendar

log = logging.getLogger(__name__)

# akshare 中文列名 -> 内部统一英文列名
_COLMAP = {
    "日期": "date",
    "开盘": "open",
    "收盘": "close",
    "最高": "high",
    "最低": "low",
    "成交量": "volume",
    "成交额": "amount",
    "涨跌幅": "pct_chg",
}


class DataLoader:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.cache = Cache(Path(cfg["data"]["cache_dir"]))
        self._calendar: pd.DatetimeIndex | None = None

    # ---------------- 基础拉取（全部带缓存） ----------------

    def get_universe(self, limit: int | None = None) -> list[str]:
        """沪深300当前成分股（代码列表，如 ['600519', '000001', ...]）。"""
        df = self.cache.get_or_fetch(
            "meta", "hs300_cons", self._fetch_hs300_cons, sleep=0
        )
        codes = sorted(df["code"].astype(str).str.zfill(6).tolist())
        return codes[:limit] if limit else codes

    @staticmethod
    def _fetch_hs300_cons() -> pd.DataFrame:
        """沪深300成分股列表。

        优先用中证指数官网接口（index_stock_cons_csindex，权威且正好 300 只）；
        东财接口（index_stock_cons）有约 11 个重复代码、去重后只剩 289 只，
        因此只作为备用源。
        """
        import akshare as ak

        try:
            df = ak.index_stock_cons_csindex(symbol="000300")
            out = pd.DataFrame(
                {
                    "code": df["成分券代码"].astype(str).str.zfill(6),
                    "name": df["成分券名称"],
                }
            )
        except Exception:
            df = ak.index_stock_cons(symbol="000300")
            out = pd.DataFrame(
                {
                    "code": df["品种代码"].astype(str).str.zfill(6),
                    "name": df["品种名称"],
                }
            )
        # 去重：同一个成分股在源表里可能出现多行
        return out.drop_duplicates("code").reset_index(drop=True)

    def load_index(self, symbol: str | None = None) -> pd.DataFrame:
        """指数日线（基准 & 择时信号源）。列：date, open, high, low, close, volume"""
        symbol = symbol or self.cfg.get("benchmark", "sh000300")

        def _fetch() -> pd.DataFrame:
            import akshare as ak

            # akshare>=1.20.44 更名为 index_zh_daily_sina
            fn = getattr(ak, "index_zh_daily_sina", None) or ak.stock_zh_index_daily
            df = fn(symbol=symbol)
            df["date"] = pd.to_datetime(df["date"])
            return df[["date", "open", "high", "low", "close", "volume"]].sort_values(
                "date"
            )

        return self.cache.get_or_fetch("meta", f"index_{symbol}", _fetch, sleep=0.5)

    @staticmethod
    def _validate_daily(df: pd.DataFrame, code: str) -> None:
        """行情数据质量校验（不合格直接抛异常，触发重试/换源）。

        为什么必须校验：
            实测腾讯前复权接口会返回负价格与分数级价格（例如 600183 出现 -0.15），
            这类脏数据若进入缓存，会凭空制造几百倍的假收益，且极难察觉。
        检查项与阈值依据：
            1. 关键价格列必须全部为正数（负价格一定是脏数据）；
            2. 正常交易日（与前一行间隔 ≤20 个自然日）的单日涨跌幅不得超过 45%；
               A 股主板±10%、创业/科创±20%，45% 已是极端宽松阈值。
               注意：**停牌复牌首日不设涨跌幅限制**（如盐湖股份 2021-08-10 复牌
               当日 +306%），这类行必须跳过校验，否则会把真实行情误判为脏数据；
            3. 至少 5 行（更少说明代码或数据源错配）；不足 60 行只是次新股，
               记录警告但不拒绝——上市天数过滤由 panel 的 listed_ok 统一处理。
        """
        if len(df) < 5:
            raise ValueError(f"{code}: too few rows ({len(df)})")
        if len(df) < 60:
            log.info("%s: only %d rows (次新股，交由 listed_ok 过滤)", code, len(df))

        price_cols = ["open", "high", "low", "close"]
        if (df[price_cols] <= 0).any().any():
            raise ValueError(f"{code}: non-positive price found")

        # 交易日间隔：>20 天视为停牌，其后首个交易日是复牌日，不参与涨跌幅校验
        gaps = df["date"].diff().dt.days.fillna(0)
        ret = df["close"].pct_change()
        normal_day = (gaps > 0) & (gaps <= 20)

        bad = (ret.abs() > 0.45) & normal_day
        if bad.any():
            idx = ret[bad].abs().idxmax()
            raise ValueError(
                f"{code}: abnormal daily move {ret.loc[idx]:.1%} at {df.loc[idx, 'date']}"
            )

    def load_stock_daily(self, code: str, start: str, end: str) -> pd.DataFrame:
        """个股日频前复权行情。返回列：date, open, high, low, close, volume, amount

        数据源策略（按可靠性排序）：
            1. 新浪 stock_zh_a_hist_sina（前复权）：实测数值正常，且不占用东财配额；
            2. 东财 stock_zh_a_hist_em（前复权）：数据质量好但限流严格，作为备用；
            3. 不再使用腾讯前复权：实测存在负价格/错误复权，已弃用。
        两个源成交量单位不同（新浪=股，东财=手），统一换算为「手」。
        """
        start_ts = pd.to_datetime(start)
        anchor = (start_ts - pd.DateOffset(years=1)).strftime("%Y%m%d")  # 多锚一年，用于识别上市日

        def _fetch() -> pd.DataFrame:
            import akshare as ak

            end_s = pd.to_datetime(end).strftime("%Y%m%d")
            prefix = "sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("4", "8")) else "sz")

            try:
                # 主源：新浪前复权（返回列已是英文，无需改名）
                df = ak.stock_zh_a_hist_sina(
                    symbol=f"{prefix}{code}",
                    period="daily",
                    start_date=anchor,
                    end_date=end_s,
                    adjust="qfq",
                )
                volume_unit = 100        # 新浪成交量单位：股 → 手
            except Exception as e:
                # 备用源：东财前复权
                log.info("sina failed for %s (%s), fallback to em", code, str(e)[:50])
                fn = getattr(ak, "stock_zh_a_hist_em", None) or ak.stock_zh_a_hist
                df = fn(
                    symbol=code,
                    period="daily",
                    start_date=anchor,
                    end_date=end_s,
                    adjust=self.cfg["data"].get("adjust", "qfq"),
                )
                df = df.rename(columns=_COLMAP)
                volume_unit = 1          # 东财成交量单位：手

            df["date"] = pd.to_datetime(df["date"])
            keep = ["date", "open", "high", "low", "close", "volume", "amount"]
            keep = [c for c in keep if c in df.columns]
            df = df[keep].sort_values("date").reset_index(drop=True)

            # 统一成交量单位为「手」，保证不同源口径一致
            if "volume" in df.columns:
                df["volume"] = pd.to_numeric(df["volume"], errors="coerce") / volume_unit
            # 数值列统一为 float，避免 object dtype 影响后续计算
            for col in ["open", "high", "low", "close", "amount"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")

            # 入缓存前做质量校验：脏数据宁可报错重试，也不能污染缓存
            self._validate_daily(df, code)
            return df

        # 两个源都不是高频限流接口，间隔 0.3s 即可
        return self.cache.get_or_fetch("daily", code, _fetch, sleep=0.3)

    def load_valuation(self, code: str) -> pd.DataFrame:
        """个股日频估值（百度股市通）：date, total_mv, pe_ttm, pb。

        stock_a_indicator_lg 在新版 akshare 已移除，改用 stock_zh_valuation_baidu
        （每个指标一次调用，结果合并；已缓存，全量只拉一次）。
        """

        def _fetch() -> pd.DataFrame:
            import akshare as ak

            def one(indicator: str, col: str) -> pd.DataFrame:
                df = ak.stock_zh_valuation_baidu(
                    symbol=code, indicator=indicator, period="全部"
                )
                df = df.rename(columns={"date": "date", "value": col})
                df["date"] = pd.to_datetime(df["date"])
                return df[["date", col]]

            mv = one("总市值", "total_mv")
            pe = one("市盈率(TTM)", "pe_ttm")
            pb = one("市净率", "pb")
            out = mv.merge(pe, on="date", how="outer").merge(pb, on="date", how="outer")
            return out.sort_values("date").reset_index(drop=True)

        return self.cache.get_or_fetch("valuation", code, _fetch)

    def load_roe(self, code: str) -> pd.DataFrame:
        """个股年度 ROE（新浪财务指标）。返回：year, roe

        取数规则：优先取每年「12-31 年报」的 ROE；某年若没有年报记录，
        退化为该年最后一个报告期的累计值。这样保证每年只有一个年度值，
        供 PIT 滞后使用（见 strategy/mf_strategy.py）。
        """

        def _fetch() -> pd.DataFrame:
            import akshare as ak

            start_year = str(pd.to_datetime(self.cfg["data"]["start"]).year - 1)
            df = ak.stock_financial_analysis_indicator(symbol=code, start_year=start_year)
            date_col = "日期"                       # 报告期
            # 优先用加权 ROE（更接近真实股东回报），没有则退回普通 ROE
            roe_cols = [c for c in df.columns if "加权净资产收益率" in c] or [
                c for c in df.columns if "净资产收益率" in c
            ]
            out = pd.DataFrame(
                {
                    "report_date": pd.to_datetime(df[date_col]),
                    "roe": pd.to_numeric(df[roe_cols[0]], errors="coerce"),
                }
            ).dropna()
            out["year"] = out["report_date"].dt.year
            # 每年优先取年报（12-31）
            annual = out[out["report_date"].dt.month == 12]
            picked = pd.concat([annual, out]).drop_duplicates("year", keep="first")
            return picked[["year", "roe"]].sort_values("year").reset_index(drop=True)

        return self.cache.get_or_fetch("roe", code, _fetch)

    def load_industry_map(self, codes: list[str]) -> pd.Series:
        """股票 -> 行业映射。缓存为一张映射表（code, industry）。

        优先使用申万一级行业（index_first_info_sw + index_component_sw）：
        只有 31 个行业、31 次请求，且是学术/业界通用的分类标准，适合做行业中性化；
        东财行业板块作为备用源（约 86 个板块，易被限流）。
        """

        def _fetch_sw() -> pd.DataFrame:
            """申万一级行业成分：遍历 31 个行业指数，收集成分股。"""
            import akshare as ak

            first = ak.index_first_info_sw()          # 行业代码/行业名称
            rows = []
            for _, r in first.iterrows():
                index_code = str(r["行业代码"]).split(".")[0]  # 801010.SI -> 801010
                try:
                    cons = ak.index_component_sw(symbol=index_code)
                    for c in cons["证券代码"].astype(str).str.zfill(6):
                        rows.append({"code": c, "industry": r["行业名称"]})
                except Exception as e:               # 单个行业失败不影响整体
                    log.warning("sw industry %s failed: %s", r["行业名称"], str(e)[:60])
            if not rows:
                raise RuntimeError("sw industry map empty")
            return pd.DataFrame(rows)

        def _fetch_em() -> pd.DataFrame:
            """备用：东财行业板块成分。"""
            import akshare as ak

            boards = ak.stock_board_industry_name_em()
            rows = []
            for name in boards["板块名称"]:
                try:
                    cons = ak.stock_board_industry_cons_em(symbol=name)
                    for c in cons["代码"].astype(str).str.zfill(6):
                        rows.append({"code": c, "industry": name})
                except Exception as e:
                    log.warning("industry board %s failed: %s", name, str(e)[:60])
            return pd.DataFrame(rows)

        try:
            df = self.cache.get_or_fetch("meta", "industry_map", _fetch_sw, sleep=0)
        except Exception as e:
            log.warning("sw industry failed (%s), fallback to em", str(e)[:60])
            df = self.cache.get_or_fetch("meta", "industry_map", _fetch_em, sleep=0)

        s = df.drop_duplicates("code").set_index("code")["industry"]
        return s.reindex(codes)

    # ---------------- panel 构建（对外契约） ----------------

    @property
    def calendar(self) -> pd.DatetimeIndex:
        if self._calendar is None:
            idx = self.load_index()
            self._calendar = build_calendar(idx)
        return self._calendar

    def get_panel(
        self,
        fields: list[str],
        start: str,
        end: str,
        codes: list[str] | None = None,
    ) -> dict[str, pd.DataFrame]:
        """构建 dict[字段] = date × stock 矩阵。

        额外返回两个特殊键：
          suspended: bool 矩阵，True 表示当日停牌/无数据（禁止交易）
          listed_ok: bool 矩阵，True 表示满足 min_listed_days（可入选）
        """
        codes = codes or self.get_universe()
        cal = self.calendar
        start_ts, end_ts = pd.to_datetime(start), pd.to_datetime(end)
        cal_win = cal[(cal >= start_ts - pd.DateOffset(years=1)) & (cal <= end_ts)]

        min_days = int(self.cfg["data"].get("min_listed_days", 0))

        # 先按「字段 → {股票代码: 列}」收集，循环结束后一次性构建矩阵。
        # 为什么不在循环里直接 mats[f][code] = ...：
        #   逐列往同一个 DataFrame 插入 300 次会触发 pandas 的碎片化警告
        #   （PerformanceWarning），完整回测日志被警告刷屏，构建速度也慢。
        col_buf: dict[str, dict[str, pd.Series]] = {f: {} for f in fields}
        susp_buf: dict[str, pd.Series] = {}
        listed_buf: dict[str, pd.Series] = {}

        for i, code in enumerate(codes):
            try:
                df = self.load_stock_daily(code, start, end)
            except Exception as e:
                log.warning("daily %s failed: %s", code, str(e)[:80])
                continue
            df = df.set_index("date").reindex(cal_win)
            has_bar = df["close"].notna()

            # 停牌掩码：当日没有行情即视为停牌（禁止交易）
            susp_buf[code] = ~has_bar

            # 可入选掩码：首个有行情日之后再满 min_days 个交易日
            ok = pd.Series(False, index=cal_win)
            if has_bar.any():
                first_bar = df.index[has_bar][0]
                ok_start = first_bar + pd.offsets.BDay(min_days)
                ok.loc[ok.index >= ok_start] = True
            listed_buf[code] = ok

            for f in fields:
                if f in df.columns:
                    col_buf[f][code] = df[f]

            if (i + 1) % 20 == 0:
                log.info("panel build: %d/%d", i + 1, len(codes))

        # 一次性构建，避免碎片化；reindex(columns=codes) 保证列顺序与股票池一致，
        # 拉取失败的股票会补成全 NaN 列（行情缺失），由掩码标记为不可交易/不可入选。
        mats: dict[str, pd.DataFrame] = {
            f: pd.DataFrame(col_buf[f], index=cal_win).reindex(columns=codes)
            for f in fields
        }
        mats["suspended"] = (
            pd.DataFrame(susp_buf, index=cal_win).reindex(columns=codes).fillna(True)
        )
        mats["listed_ok"] = (
            pd.DataFrame(listed_buf, index=cal_win).reindex(columns=codes).fillna(False)
        )
        return mats
