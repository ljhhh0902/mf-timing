"""已准备好的多因子策略：把"因子计算 + IC 筛选"与"调仓日生成权重"拆开。

为什么拆：
    Web 应用里用户可能反复调整"选股比例、费用、初始资金"这类参数。
    如果每次都重算因子（约 1 分钟），交互会很卡。拆开后：
        - PreparedArtifacts（因子得分、IC 结果、择时序列）按"因子相关参数"缓存；
        - PreparedMFStrategy 只是用现成的得分矩阵出权重，毫秒级。
    同时这也是四层架构中"计算层"与"回测层"解耦的体现。
【自研】
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from src.strategy.base import Strategy


@dataclass
class PreparedArtifacts:
    """策略预处理产物（可缓存、可序列化，不含引擎对象）。

    字段说明：
        score       综合因子得分矩阵（date × stock），已按方向统一
        timing      每日仓位系数序列（择时关闭时恒为 1.0）
        ic_report   样本内 IC 摘要（每个因子一个 dict）
        ic_series   全样本 RankIC 序列（画图用）
        layered     各入选因子的分层净值（单调性检验）
        selected    通过 IC 门槛的因子 id 列表
        directions  因子方向（+1 越大越好 / -1 越小越好）
        processed   预处理后的因子矩阵（报告留痕，可选）
    """

    score: pd.DataFrame
    timing: pd.Series
    ic_report: dict[str, dict]
    ic_series: dict[str, pd.Series]
    layered: dict[str, pd.DataFrame]
    selected: list[str]
    directions: dict[str, int]
    processed: dict[str, pd.DataFrame] = field(default_factory=dict)


class PreparedMFStrategy(Strategy):
    """用预处理产物直接出目标权重的最简策略（不含任何计算开销）。

    参数:
        artifacts:  PreparedArtifacts
        panel:      行情 panel（需要 listed_ok / suspended 两个可用性矩阵）
        top_pct:    选股比例（如 0.2 表示取得分最高的 20%）
        max_weight: 单票权重上限
    """

    def __init__(
        self,
        artifacts: PreparedArtifacts,
        panel: dict[str, pd.DataFrame],
        top_pct: float = 0.2,
        max_weight: float = 0.05,
        use_timing: bool = False,
    ):
        self.art = artifacts
        self.panel = panel
        self.top_pct = float(top_pct)
        self.max_weight = float(max_weight)
        # 择时开关：关闭时不使用 timing 序列（等价于每日满仓系数 1.0）。
        # 放在这里而不是 prepare 阶段，是为了让"改开关"不必重算因子。
        self.use_timing = bool(use_timing)

    def target_weights(self, date) -> pd.Series:
        """调仓日目标权重。

        步骤：
            1. 取当日综合得分；
            2. 过滤不可交易（未满上市天数 / 停牌）的股票；
            3. 取得分最高的 top_pct 等权，单票不超过 max_weight；
            4. 乘以择时仓位系数（关闭择时时为 1.0）。
        """
        score = self.art.score.loc[date]
        ok = self.panel["listed_ok"].loc[date] & ~self.panel["suspended"].loc[date]
        cand = score[ok.reindex(score.index).fillna(False)].dropna()
        if len(cand) < 5:
            return pd.Series(dtype=float)

        n = max(int(len(cand) * self.top_pct), 5)
        picks = cand.nlargest(n)

        w = min(1.0 / n, self.max_weight)
        weights = pd.Series(w, index=picks.index)

        # 择时关闭：仓位系数恒为 1.0；开启：取当日系数（0~1）
        scalar = float(self.art.timing.get(date, 1.0)) if self.use_timing else 1.0
        return weights * scalar
