"""子包布局守卫：新路径可导入、旧路径彻底消失、两个入口点都可运行。

为什么用正则而不是字符串包含
----------------------------
``blogfeeds.acquisition`` 是**新**包名，而 ``blogfeeds/acquisition.py`` 曾是**旧**模块名；
同理 ``blogfeeds.storage.database`` 以旧模块 ``blogfeeds/storage.py`` 为前缀。
``(?![.\\w])`` 收尾让匹配只命中"完整模块名"，否则新路径会被旧路径规则误伤。
本文件自身也在扫描范围内，故注释里提到旧路径时必须写成文件路径形式。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

#: 迁移后**不再存在**的旧模块路径。注意必须用 `(?![.\w])` 收尾：
#: 新路径 `blogfeeds.storage.database` 以旧模块 `blogfeeds/storage.py` 为前缀，裸子串匹配会误报。
#: 两处刻意不再列入：
#:   * ``storage`` —— 该名字现在属于新的 SQLite 包，其 ``__init__`` 特意重导出
#:     ``Database``/``Repository``；把包自己的公开 API 列为禁词会把后续代码逼向长 import。
#:     旧平铺 ``storage.py`` 的残留另有两道兜底：导入即报 ModuleNotFoundError + 全套测试。
#:   * ``blogfeeds.db``（数据库文件名）—— 同形但不是模块，见 ``DATA_FILE_NAMES``。
OLD_MODULE_PATTERN = re.compile(
    r"blogfeeds\.(?:models|feedparse|async_http|url_policy|retry|ingest|state|"
    r"combined|index|log|core|registry|fetcher|sources|db(?:\.[a-z_]+)?|fetchers\.[a-z_]+)(?![.\w])"
)

#: ``data/blogfeeds.db`` 是 SQLite 数据库文件名，与旧模块名 ``blogfeeds.db`` 同形，不是模块引用。
DATA_FILE_NAMES = frozenset({"blogfeeds.db"})


def test_new_package_layout_importable() -> None:
    import blogfeeds.acquisition.service
    import blogfeeds.application.fetch_service
    import blogfeeds.domain.models
    import blogfeeds.domain.sources
    import blogfeeds.storage.repository  # noqa: F401


def test_no_legacy_import_paths_remain() -> None:
    """迁移后不得再出现旧模块路径（用正则收尾，避免误伤以旧名为前缀的新路径）。"""
    violations = []
    for py in (
        list(Path("src").rglob("*.py")) + list(Path("tests").rglob("*.py")) + [Path("feed.py")]
    ):
        for m in OLD_MODULE_PATTERN.finditer(py.read_text(encoding="utf-8")):
            if m.group(0) in DATA_FILE_NAMES:
                continue
            violations.append(f"{py}: {m.group(0)}")
    assert violations == [], violations


def test_cli_entry_points_work() -> None:
    for cmd in (
        [sys.executable, "feed.py", "--version"],
        [sys.executable, "-m", "blogfeeds", "--version"],
    ):
        assert subprocess.run(cmd, capture_output=True, check=False).returncode == 0
