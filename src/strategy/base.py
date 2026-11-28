"""策略基类与冒烟测试用的买入持有策略。

本模块只放两样东西：
    1. Strategy —— 所有策略的统一接口（只输出目标权重，不关心订单如何执行）；
    2. BuyHoldStrategy —— 专门给引擎冒烟测试用的最小策略。

关于 BuyHoldStrategy 的定位（重要）：
    它不是正式策略，不参与课程成果的策略业绩统计。它存在的唯一目的，是给
    回测引擎提供一个「行为完全可预期」的输入，用来验证引擎本身是否正确。
【自研】
"""

from __future__ import annotations

import pandas as pd


class Strategy:
    """策略接口：给定信号日，返回目标权重（权重和 ≤ 1）。

    约定：
        - 返回值是 code → 权重 的 Series，表示"我希望在下一个交易日开盘后
          持有的仓位比例"，而不是买卖指令；
        - 返回空 Series 表示不调仓（引擎不会产生任何订单）；
        - 权重之和不要求恰好等于 1：小于 1 表示留现金，大于 1 会被引擎按
          可用现金等比例缩水（见 engine/broker.py 的 target_to_orders）。
    """

    def target_weights(self, date) -> pd.Series:
        raise NotImplementedError


class BuyHoldStrategy(Strategy):
    """等权买入持有策略 —— 仅用于回测引擎的冒烟测试。

    行为逻辑：
        引擎第一次询问目标权重时，把资金等权分配到前 n 只股票；
        之后每次询问都返回空 Series（表示不调仓），于是持仓一直保留到回测结束。

    为什么用它做冒烟测试：
        它是"最小可验证策略"——没有因子、没有择时、没有参数，输入输出完全可预期。
        如果引擎实现正确，回测结果必须同时满足下面四条：
            ① 第一个调仓日的次日出现约 n 笔买入成交，此后没有卖出成交；
            ② 建仓后现金接近 0，残差 = 100 股整手取整的零头 + 佣金/过户费；
            ③ 期末净值 ≈ 这 n 只股票等权买入持有的理论净值（仅相差交易费用）；
            ④ 全程不存在"当日买入当日卖出"的成交（说明 T+1 生效）。
        任意一条明显不符，就说明撮合、记账、费用或停牌处理存在 bug。

    使用上的注意事项：
        - 本策略不调仓，因此不会触发"卖出"和"T+1 可卖数量"这两条路径；
          这两条需要靠 tests/ 里的构造用例单独验证（本仓库目前未保留测试文件）；
        - 传入的 codes 必须是已经按调仓日可交易性过滤过的池内代码，
          否则可能因停牌/一字涨停被拒单，导致"少于 n 笔"而误判。

    参数：
        codes:  候选股票代码列表（取前 n 只）
        n:      持仓只数，默认 5（冒烟够用，数据量最小）
        weight: 总仓位比例，默认 1.0（满仓，留 0 现金以便观察费用残差）
    """

    def __init__(self, codes: list[str], n: int = 5, weight: float = 1.0):
        # 只保留前 n 只，避免冒烟时拉取过多数据
        self.codes = codes[:n]
        # 总仓位：1.0 表示满仓买入，方便用"剩余现金 ≈ 费用"来校验记账
        self.weight = weight
        # 状态位：确保只在第一个调仓日建仓一次，之后不再产生订单
        self._done = False

    def target_weights(self, date) -> pd.Series:
        """返回目标权重。

        第一次调用（_done=False）：
            标记已建仓，并返回每只股票 weight/n 的等权权重；
        之后每次调用（_done=True）：
            返回空 Series，引擎据此不生成任何订单，等价于"持有不动"。

        参数：
            date: 信号日（本策略不使用日期，仅满足接口约定）
        """
        if self._done:
            # 已建仓：不调仓，返回空权重
            return pd.Series(dtype=float)

        # 首次调用：切换状态，避免后续重复建仓
        self._done = True
        # 等权分配；weight=1.0 时每只 1/n
        w = self.weight / len(self.codes)
        return pd.Series({c: w for c in self.codes})
