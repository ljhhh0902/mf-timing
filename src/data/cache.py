"""本地 parquet 缓存。

设计：每只股票每种数据一个 parquet 文件，已存在的直接读取，不存在的才联网拉取。
这样全量数据只拉一次，后续回测/调参完全离线运行（断点续传）。
【自研】
"""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd


class Cache:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, category: str, key: str) -> Path:
        d = self.root / category
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{key}.parquet"

    def has(self, category: str, key: str) -> bool:
        return self.path(category, key).exists()

    def read(self, category: str, key: str) -> pd.DataFrame | None:
        p = self.path(category, key)
        if not p.exists():
            return None
        return pd.read_parquet(p)

    def write(self, category: str, key: str, df: pd.DataFrame) -> None:
        """原子写入：先写临时文件再改名。

        原因：全量拉取可能要跑一小时，若中途断电/Ctrl+C，直接覆盖目标文件会留下
        半个 parquet（下次读取直接报错，且无法判断该重拉）。原子写保证磁盘上
        要么是完整的旧文件，要么是完整的新文件。
        """
        target = self.path(category, key)
        tmp = target.with_suffix(".parquet.tmp")
        df.to_parquet(tmp)
        tmp.replace(target)  # 同目录 rename，操作系统层面是原子操作

    def get_or_fetch(
        self,
        category: str,
        key: str,
        fetch_fn,
        sleep: float = 0.3,
    ) -> pd.DataFrame:
        """有缓存读缓存，没有则调用 fetch_fn() 拉取并落盘。

        sleep: 每次联网后的礼貌间隔，避免触发数据源限频。
        """
        df = self.read(category, key)
        if df is not None and len(df) > 0:
            return df
        df = fetch_fn()
        if df is None or len(df) == 0:
            raise RuntimeError(f"fetch empty: {category}/{key}")
        self.write(category, key, df)
        time.sleep(sleep)
        return df
