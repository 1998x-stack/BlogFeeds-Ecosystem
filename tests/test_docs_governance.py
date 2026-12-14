"""文档治理守卫：根目录整洁、归档文档带"已取代"banner、当前文档无死链。

链接检查的范围刻意只覆盖**当前有效**文档（见 ``FROZEN_DOC_DIRS``）：历史记录与计划快照
描述的是当时的目录状态，改名后追改会伪造历史。

路径一律以仓库根目录为锚（``REPO_ROOT``），不依赖 pytest 的调用 cwd：
从 ``tests/`` 里跑也应该给出同样明确的结果，而不是把 ``tests/docs`` 当成 ``docs``。
"""

from __future__ import annotations

import re
from pathlib import Path

#: 仓库根目录：本文件在 ``tests/`` 下。
REPO_ROOT = Path(__file__).resolve().parents[1]

#: ``docs/archive/`` 里应有的归档文档数（Task 5 从根目录迁入 6 份）。
EXPECTED_ARCHIVED_DOCS = 6

#: 历史记录与计划快照：链接不追改（追改会伪造历史）。
FROZEN_DOC_DIRS = ("docs/archive", "docs/evidence", "docs/pr", "docs/phases", "docs/superpowers")


def _markdown_link_targets(text: str) -> list[str]:
    """取出 Markdown 内链目标（跳过外链与纯锚点）。"""
    return re.findall(r"\]\((?!https?://|#)([^)#\s]+)", text)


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
    entries = {p.name for p in REPO_ROOT.iterdir()}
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
            # 已被 .gitignore 排除的覆盖率与测试报告产物，不是仓库内容
            ".coverage",
            "htmlcov",
            "coverage.xml",
            "junit.xml",
        }
    )
    assert unexpected == set(), f"根目录存在未归类条目: {sorted(unexpected)}"


def test_archived_docs_have_supersede_banner() -> None:
    archived = sorted((REPO_ROOT / "docs/archive").glob("*.md"))
    # 目录被清空时上面的循环会空跑，这里锁住归档规模
    assert len(archived) == EXPECTED_ARCHIVED_DOCS, [md.name for md in archived]
    for md in archived:
        head = md.read_text(encoding="utf-8")[:600]
        assert "Historical only" in head, md
        assert "Superseded by" in head, md
        # banner 是冻结文件里唯一新增的内容：它指向的当前文档必须真实存在
        banner = head.split("Superseded by:", 1)[1].splitlines()[0]
        targets = _markdown_link_targets(banner)
        assert targets, f"{md} 的 Superseded by 没有指向任何文档"
        for target in targets:
            assert (md.parent / target).exists(), f"{md} -> {target}"


def test_no_broken_internal_markdown_links() -> None:
    """只检查**当前有效**文档的链接（含根目录 ``README.md``）。"""
    documents = [REPO_ROOT / "README.md", *(REPO_ROOT / "docs").rglob("*.md")]
    broken = []
    for md in documents:
        if any(md.relative_to(REPO_ROOT).as_posix().startswith(d) for d in FROZEN_DOC_DIRS):
            continue
        for target in _markdown_link_targets(md.read_text(encoding="utf-8")):
            if not (md.parent / target).exists():
                broken.append(f"{md.relative_to(REPO_ROOT)} -> {target}")
    assert broken == [], broken
