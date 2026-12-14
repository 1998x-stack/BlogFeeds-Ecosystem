"""子包布局守卫：新路径可导入、旧路径彻底消失、两个入口点都可运行。

为什么用正则而不是字符串包含
----------------------------
``blogfeeds.acquisition`` 是**新**包名，而 ``blogfeeds/acquisition.py`` 曾是**旧**模块名；
同理 ``blogfeeds.storage.database`` 以旧模块 ``blogfeeds/storage.py`` 为前缀。
``(?![.\\w])`` 收尾让匹配只命中"完整模块名"，否则新路径会被旧路径规则误伤。
本文件自身也在扫描范围内，故注释里提到旧路径时必须写成文件路径形式
（需要展示旧 import 写法时，把模块名拆成两段拼接，别让守卫命中自己）。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import List

#: 扫描根锚定到仓库根，而不是依赖 cwd——否则从别的目录运行会扫不到文件而"真空通过"。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: 迁移后**不再存在**的旧模块路径。注意必须用 `(?![.\w])` 收尾：
#: 新路径 `blogfeeds.storage.database` 以旧模块 `blogfeeds/storage.py` 为前缀，裸子串匹配会误报。
#: 两处刻意不再列入：
#:   * ``storage`` —— 该名字现在属于新的 SQLite 包，其 ``__init__`` 特意重导出
#:     ``Database``/``Repository``；把包自己的公开 API 列为禁词会把后续代码逼向长 import。
#:     旧平铺 ``storage.py`` 的残留另有两道兜底：导入即报 ModuleNotFoundError + 全套测试。
#:   * 旧 ``db`` 包名 —— 与 ``DEFAULT_DB_RELPATH`` 的 SQLite 文件名同形，见 ``DATA_FILE_NAMES``。
#: ``config`` / ``errors`` 比照 ``db`` 允许带成员后缀：它们已不存在，会被写成"旧模块名 + 属性"
#: （如 ``.Secret``）的形式，整条带属性的路径同样算违规。
OLD_MODULE_PATTERN = re.compile(
    r"blogfeeds\.(?:models|feedparse|async_http|url_policy|retry|ingest|state|"
    r"combined|index|log|core|registry|fetcher|sources|db(?:\.[a-z_]+)?|"
    r"fetchers\.[a-z_]+|(?:config|errors)(?:\.[A-Za-z_]\w*)*)(?![.\w])"
)

#: ``DEFAULT_DB_RELPATH`` 的取值（``data/`` 下的 SQLite 文件名）与旧 ``db`` 包名同形。
#: 只有**字符串字面量**形式放行：token 后面紧跟引号才算数据文件名，
#: import 形式（见 ``_STALE_DB_IMPORT_FORMS``）仍然判违规——那正是本守卫要防的旧包复活。
DATA_FILE_NAMES = frozenset({"blogfeeds.db"})

#: 旧 ``db`` 包的 import 写法。模块名拆成两段拼接，避免本文件被自己的守卫命中。
_STALE_DB_IMPORT_FORMS = (
    "import blogfeeds." + "db\n",
    "from blogfeeds." + "db import Database\n",
)


def test_new_package_layout_importable() -> None:
    import blogfeeds.acquisition.service
    import blogfeeds.application.fetch_service
    import blogfeeds.domain.models
    import blogfeeds.domain.sources
    import blogfeeds.storage.repository  # noqa: F401


#: 扫描范围（相对仓库根）。
#: ``scripts`` 必须在内：gate 脚本里的 shell heredoc 会内嵌 ``python -c`` 片段，旧路径写在那里
#: 同样会 ImportError，但 pytest 从不执行那些行，所以只有静态扫描能发现
#: （``verify_p1.sh`` 的三处旧 import 就是这样漏掉的）。
#: ``.github/workflows`` 同理且更危险：workflow 的 ``run:`` 里内嵌 ``python - <<'PY'`` 片段只在
#: CI 的 ubuntu-latest 上执行，本地全绿也挡不住
#: （``ci.yml`` 的「SQLite 完整性与外键」步骤就是这样漏掉的）。
#:
#: 刻意**不**扫 ``docs/`` 与 ``legacy/``：历史文档与归档数据描述的是当时的树，Task 5 明确冻结它们，
#: 把它们改成新路径等于伪造历史。这条不是遗漏，是裁定——别来"顺手修"。
SCAN_ROOTS = ("src", "tests", "scripts", ".github/workflows")

#: 各扫描根下参与扫描的文件类型。统一列出（而不是按根分支）是因为缺一类才是 bug：
#: ``.github/workflows`` 里只有 ``*.yml``，其余根里只有 ``*.py`` / ``*.sh``，彼此命中不到无妨。
SCAN_SUFFIXES = ("*.py", "*.sh", "*.yml")


def _violations_in(path: Path) -> List[str]:
    """返回该文件中命中的旧模块名（``DATA_FILE_NAMES`` 只在作为字面量时放行）。"""
    text = path.read_text(encoding="utf-8")
    found = []
    for m in OLD_MODULE_PATTERN.finditer(text):
        if m.group(0) in DATA_FILE_NAMES and text[m.end() : m.end() + 1] in ('"', "'"):
            continue  # SQLite 文件名字面量，不是模块引用
        found.append(m.group(0))
    return found


def test_no_legacy_import_paths_remain() -> None:
    """迁移后不得再出现旧模块路径（用正则收尾，避免误伤以旧名为前缀的新路径）。"""
    paths = [REPO_ROOT / "feed.py"]
    for root in SCAN_ROOTS:
        base = REPO_ROOT / root
        assert base.is_dir(), f"锚定的扫描根不存在: {base}"
        paths.extend(f for suffix in SCAN_SUFFIXES for f in base.rglob(suffix))
    violations = []
    for path in paths:
        violations.extend(f"{path.relative_to(REPO_ROOT)}: {name}" for name in _violations_in(path))
    assert violations == [], violations


def test_data_file_name_allowlist_does_not_whitelist_imports(tmp_path: Path) -> None:
    """``DATA_FILE_NAMES`` 只放行字面量形式的数据库文件名，不得放行旧 ``db`` 包的 import。

    守卫要防的正是"旧平铺 ``db`` 包被悄悄加回来"（其历史位置是 ``src/blogfeeds/db/``）。
    真实用例里的 token 紧跟引号，属 SQLite 文件名；import 形式后面是换行/行尾，必须判违规。
    """
    for form in _STALE_DB_IMPORT_FORMS:
        scratch = tmp_path / "scratch_stale_db_import.py"
        scratch.write_text(form, encoding="utf-8")
        assert _violations_in(scratch) == ["blogfeeds.db"], form

    real = REPO_ROOT / "src" / "blogfeeds" / "storage" / "database.py"
    assert "blogfeeds.db" in real.read_text(encoding="utf-8")  # 守卫前提：该文件确有同名 token
    assert _violations_in(real) == []


def test_cli_entry_points_work() -> None:
    for cmd in (
        [sys.executable, str(REPO_ROOT / "feed.py"), "--version"],
        [sys.executable, "-m", "blogfeeds", "--version"],
    ):
        assert subprocess.run(cmd, capture_output=True, check=False).returncode == 0
