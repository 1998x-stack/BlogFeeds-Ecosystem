#!/usr/bin/env python3
"""BlogFeeds-Ecosystem —— 每日 RSS 聚合 CLI（兼容入口）。

本文件保持与历史用法完全兼容：:

    python3 feed.py                     # 默认链路全量抓取
    python3 feed.py --chain direct      # 只用直连
    python3 feed.py --date 2026-06-13   # 回填指定日期
    python3 feed.py --build-raw         # 只重建 combined_raw + index.json
    python3 feed.py --list-fetchers     # 列出 fetcher
    python3 feed.py --list-sources      # 列出信源

实现已迁移到 ``src/blogfeeds/``；本文件只做 sys.path 兼容与转调，
保证"未安装依赖包时也能直接 ``python3 feed.py``"。
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent / "src")
if _SRC not in sys.path:
    # 兼容旧版 `import src.*` 的调用方式，同时让未安装的包可直接运行
    sys.path.insert(0, _SRC)

from blogfeeds.cli import main  # noqa: E402  (路径注入后再导入)

if __name__ == "__main__":
    sys.exit(main())
