"""文档治理守卫：根目录整洁、归档文档带"已取代"banner、当前文档无死链。

链接检查的范围刻意只覆盖**当前有效**文档（见 ``FROZEN_DOC_DIRS``）：历史记录与计划快照
描述的是当时的目录状态，改名后追改会伪造历史。
"""

from __future__ import annotations

import re
from pathlib import Path


def test_root_directory_is_clean() -> None:
    # 现行项目结构：入口、打包、文档、源码、数据、测试、脚本、CI、历史资产
    allowed = {
        "README.md",
        "pyproject.toml",
        "uv.lock",
        ".env.example",
        ".gitignore",
        "feed.py",
        "docs",
        "src",
        "data",
        "tests",
        "scripts",
        ".github",
        "legacy",
        # 现行配置：config/ 是唯一权威信源与采集配置的位置，.gitleaks.toml 是 CI 密钥扫描配置
        "config",
        ".gitleaks.toml",
        # 已规划阶段将新增：P2-C evaluation/、P3-D web/、deploy/、交接与变更记录
        "AGENTS.md",
        "CHANGELOG.md",
        "LICENSE",
        "web",
        "evaluation",
        "deploy",
    }
    entries = {p.name for p in Path().iterdir()}
    # 白名单只允许"项目结构"，不允许任何遗留数据文件或运行期产物
    unexpected = (
        entries
        - allowed
        - {
            ".git",
            ".venv",
            ".pytest_cache",
            ".ruff_cache",
            ".mypy_cache",
            "__pycache__",
            ".DS_Store",
            ".superpowers",
            # 已被 .gitignore 排除的运行期产物（覆盖率与构建输出），不是仓库内容
            ".coverage",
            "htmlcov",
            "coverage.xml",
            "junit.xml",
            "build",
            "dist",
        }
    )
    assert unexpected == set(), f"根目录存在未归类条目: {sorted(unexpected)}"


def test_archived_docs_have_supersede_banner() -> None:
    for md in Path("docs/archive").glob("*.md"):
        head = md.read_text(encoding="utf-8")[:600]
        assert "Historical only" in head, md
        assert "Superseded by" in head, md


FROZEN_DOC_DIRS = ("docs/archive", "docs/evidence", "docs/pr", "docs/phases", "docs/superpowers")


def test_no_broken_internal_markdown_links() -> None:
    """只检查**当前有效**文档的链接。

    `docs/archive|evidence|pr|phases|superpowers` 是历史记录与计划快照，
    描述的是当时的目录状态，改名后不追改（追改会伪造历史）。
    """
    broken = []
    for md in Path("docs").rglob("*.md"):
        if any(str(md).startswith(d) for d in FROZEN_DOC_DIRS):
            continue
        for target in re.findall(r"\]\((?!https?://|#)([^)#]+)", md.read_text(encoding="utf-8")):
            if not (md.parent / target).exists():
                broken.append(f"{md} -> {target}")
    assert broken == [], broken
