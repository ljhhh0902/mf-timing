"""全量数据预拉取脚本（一次性把回测所需数据落进 data_cache/）。

为什么需要单独一个脚本：
    回测时如果边跑边联网，一旦某个数据源限流，整轮回测就中断了。先集中把数据
    拉完并缓存，之后回测/调参/展示完全离线，速度稳定且可复现。

五个阶段（可单独执行，已缓存的股票自动跳过）：
    meta      股票池（沪深300成分）+ 指数日线（基准/择时信号源）
    industry  股票 -> 行业映射（东财行业板块）
    daily     个股日频前复权行情（开高低收/量/额）
    valuation 个股估值序列（总市值 / PE-TTM / PB，百度股市通，约 15 天一个点）
    roe       个股年度 ROE（新浪财务指标，用于质量因子，按披露滞后使用）

用法示例：
    python scripts/download_data.py                     # 全部阶段
    python scripts/download_data.py --phase daily       # 只拉行情
    python scripts/download_data.py --limit 20          # 前 20 只试跑
    python scripts/download_data.py --retries 5         # 失败重试次数

设计要点：
    1. 断点续传：每只股票拉完立刻落盘，中断后重跑只补缺失的部分；
    2. 失败重试：指数退避（2s/4s/8s），仍失败则记录到 summary 不阻塞其它股票；
    3. 进度可观测：每只股票打印耗时/剩余时间估算，最终输出成功/失败清单。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

# 允许从项目根目录直接运行：把根目录加入 import 路径
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data.loader import DataLoader  # noqa: E402


def _fmt(seconds: float) -> str:
    """把秒数格式化成 时:分:秒。"""
    seconds = int(max(seconds, 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def with_retry(fn, retries: int, tag: str, failures: list):
    """带指数退避的重试包装：失败 3 次以内继续，超过则记录后跳过。"""
    delay = 2.0
    for attempt in range(1, retries + 1):
        try:
            return fn()
        except Exception as e:  # 数据源异常类型很杂，统一捕获
            if attempt == retries:
                failures.append({"item": tag, "error": str(e)[:200]})
                print(f"    [FAIL] {tag}: {str(e)[:100]}", flush=True)
                return None
            print(f"    [retry {attempt}/{retries}] {tag}: {str(e)[:80]}", flush=True)
            time.sleep(delay)
            delay *= 2
    return None


def run_phase(
    name: str,
    items: list,
    fetch_one,
    exists,
    retries: int,
    sleep_between: float,
):
    """通用的分阶段下载循环。

    参数：
        name         阶段名（仅用于打印）
        items        待处理列表（股票代码等）
        fetch_one    单个条目的拉取函数
        exists       判断该条目是否已缓存
        retries      单条失败重试次数
        sleep_between 每条之间的间隔（礼貌限速）

    返回：(failures, skipped, done)
    """
    total = len(items)
    skipped = done = 0
    failures: list[dict] = []
    t_start = time.time()

    print(f"\n===== [{name}] 共 {total} 项 =====", flush=True)
    for i, item in enumerate(items, 1):
        if exists(item):
            skipped += 1
            continue

        t0 = time.time()
        result = with_retry(lambda: fetch_one(item), retries, f"{name}/{item}", failures)
        if result is not None:
            done += 1

        # 进度行：已完成数 / 总数 / 本项耗时 / 已用时 / 预计剩余
        elapsed = time.time() - t_start
        processed = done + len(failures)
        eta = elapsed / processed * (total - i) if processed else 0
        print(
            f"  [{name}] {i}/{total} {item} "
            f"{'ok' if result is not None else 'fail'} "
            f"{time.time() - t0:.1f}s | elapsed {_fmt(elapsed)} | eta {_fmt(eta)}",
            flush=True,
        )

        if sleep_between > 0:
            time.sleep(sleep_between)

    print(
        f"===== [{name}] 完成：新增 {done}，跳过(已缓存) {skipped}，失败 {len(failures)} "
        f"，耗时 {_fmt(time.time() - t_start)} =====\n",
        flush=True,
    )
    return failures, skipped, done


def main() -> None:
    ap = argparse.ArgumentParser(description="全量数据预拉取")
    ap.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    ap.add_argument(
        "--phase",
        default="all",
        choices=["all", "meta", "industry", "daily", "valuation", "roe"],
    )
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 只（0 表示全部）")
    ap.add_argument("--retries", type=int, default=3)
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    start, end = cfg["data"]["start"], cfg["data"]["end"]
    loader = DataLoader(cfg)

    summary: dict = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "config": {"start": start, "end": end, "phase": args.phase},
        "phases": {},
    }
    all_failures: list[dict] = []
    t_all = time.time()

    # ---------- 阶段 0：股票池与指数 ----------
    if args.phase in ("all", "meta"):
        codes = loader.get_universe()
        print(f"股票池：沪深300 共 {len(codes)} 只", flush=True)
        loader.load_index()
        print(f"指数已就绪：{cfg.get('benchmark', 'sh000300')}", flush=True)
        summary["phases"]["meta"] = {"universe": len(codes), "status": "ok"}
    else:
        codes = loader.get_universe()

    if args.limit > 0:
        codes = codes[: args.limit]
        print(f"（--limit 生效，本次只处理前 {len(codes)} 只）", flush=True)

    # ---------- 阶段 1：行业映射 ----------
    # 行业表是"一张表覆盖全部股票"，只需要拉一次，所以单独判断文件是否存在
    if args.phase in ("all", "industry"):
        t0 = time.time()
        try:
            ind = loader.load_industry_map(codes)
            n_ok = int(ind.notna().sum())
            print(f"行业映射：{n_ok}/{len(codes)} 只有行业，耗时 {_fmt(time.time() - t0)}", flush=True)
            summary["phases"]["industry"] = {"covered": n_ok, "total": len(codes)}
        except Exception as e:
            print(f"行业映射失败（不影响主流程）：{str(e)[:120]}", flush=True)
            summary["phases"]["industry"] = {"status": "failed", "error": str(e)[:200]}

    # ---------- 阶段 2：个股日频行情 ----------
    if args.phase in ("all", "daily"):
        fails, skipped, done = run_phase(
            "daily",
            codes,
            lambda c: loader.load_stock_daily(c, start, end),
            lambda c: loader.cache.has("daily", c),
            retries=args.retries,
            sleep_between=0.3,   # 行情源已内置 1.2s 间隔，这里再加一点保险
        )
        summary["phases"]["daily"] = {"done": done, "skipped": skipped, "failed": len(fails)}
        all_failures += fails

    # ---------- 阶段 3：估值（总市值/PE-TTM/PB） ----------
    # 百度股市通每只股票要 3 次调用（三个指标），单只约 2-4 秒
    if args.phase in ("all", "valuation"):
        fails, skipped, done = run_phase(
            "valuation",
            codes,
            lambda c: loader.load_valuation(c),
            lambda c: loader.cache.has("valuation", c),
            retries=args.retries,
            sleep_between=0.2,
        )
        summary["phases"]["valuation"] = {"done": done, "skipped": skipped, "failed": len(fails)}
        all_failures += fails

    # ---------- 阶段 4：年度 ROE ----------
    if args.phase in ("all", "roe"):
        fails, skipped, done = run_phase(
            "roe",
            codes,
            lambda c: loader.load_roe(c),
            lambda c: loader.cache.has("roe", c),
            retries=args.retries,
            sleep_between=0.2,
        )
        summary["phases"]["roe"] = {"done": done, "skipped": skipped, "failed": len(fails)}
        all_failures += fails

    # ---------- 汇总 ----------
    summary["failures"] = all_failures
    summary["elapsed"] = _fmt(time.time() - t_all)
    summary["finished_at"] = datetime.now().isoformat(timespec="seconds")

    out = ROOT / "reports" / "download_summary.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n全部结束，总耗时 {summary['elapsed']}")
    print(f"汇总已写入：{out}")
    if all_failures:
        print(f"失败 {len(all_failures)} 项，可重跑本脚本自动补齐（已缓存部分会跳过）")
        # 失败清单单独存一份，方便查看是哪几只
        pd.DataFrame(all_failures).to_csv(ROOT / "reports" / "download_failures.csv", index=False)


if __name__ == "__main__":
    main()
