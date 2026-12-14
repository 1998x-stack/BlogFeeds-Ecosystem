"""安全回归测试：仓库内不得出现硬编码凭据。

与 CI 的 ``gitleaks`` 互补：这里用纯 Python 断言"工作树是干净的"，
不依赖外部二进制，任何 ``pytest`` 运行都会执行。

注意：**测试输出永远不打印凭据原文**，只打印文件与行号。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Iterator, List, Set, Tuple

from blogfeeds.config import legacy_sources_dir

REPO_ROOT = Path(__file__).resolve().parents[1]

#: P2-A 之后 92 个历史 crawler.py 在 ``legacy/sources/`` 下
LEGACY_CRAWLERS = legacy_sources_dir(REPO_ROOT)

#: 需要扫描的文本类型
SCAN_SUFFIXES = (".py", ".md", ".sh", ".yml", ".yaml", ".toml", ".json", ".cfg", ".txt")

#: 扫描时跳过的目录
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "docs",
}

#: 允许出现"规则定义/占位符"的文件
SKIP_FILES = {".gitleaks.toml", ".env.example", "reproduce_p0.py", "test_secrets.py"}

_PATTERNS = (
    # api_secret = "<字面量>" / api-secret: <字面量>
    re.compile(r"""(?i)api[_-]?secret\s*[:=]\s*["']([^"']{8,})["']"""),
    # Authorization: Bearer <字面量>
    re.compile(r"(?i)authorization\s*:\s*bearer\s+([A-Za-z0-9_\-]{8,})"),
    # http://user:pass@host
    re.compile(r"(?i)https?://[^\s/:@]+:([^\s/@]{6,})@"),
)


def _is_placeholder(value: str) -> bool:
    """环境变量名 / 显式占位符不算凭据。"""
    if not value:
        return True
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", value):
        return True
    if value.startswith(("${", "<", "%")):
        return True
    if value.upper() in {"REDACTED", "SECRET", "CHANGEME", "PLACEHOLDER", "TODO", "BEARER"}:
        return True
    return "example.invalid" in value


def _iter_files() -> Iterator[Path]:
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.name in SKIP_FILES:
            continue
        if path.name == "crawler.py":  # 92 个历史脚本单独在下面校验
            continue
        yield path


def _scan() -> List[Tuple[str, int, str]]:
    hits: List[Tuple[str, int, str]] = []
    for path in _iter_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern in _PATTERNS:
                match = pattern.search(line)
                if match and not _is_placeholder(match.group(1)):
                    hits.append((str(path.relative_to(REPO_ROOT)), lineno, pattern.pattern))
                    break
    return hits


def test_no_hardcoded_credentials_in_working_tree() -> None:
    hits = _scan()
    assert hits == [], "发现疑似硬编码凭据（只列位置，不打印原文）: %s" % [
        "%s:%d" % (name, line) for name, line, _ in hits
    ]


def test_legacy_crawlers_have_no_credentials() -> None:
    offenders = []
    for path in sorted(LEGACY_CRAWLERS.glob("*/crawler.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in _PATTERNS:
            if pattern.search(text):
                offenders.append(str(path.relative_to(REPO_ROOT)))
                break
    assert offenders == []


def test_env_file_is_not_tracked() -> None:
    """``.env`` 绝不能进版本库。"""
    result = subprocess.run(
        ["git", "ls-files"], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False
    )
    if result.returncode != 0:  # pragma: no cover - 非 git 环境
        return
    tracked: Set[str] = set(result.stdout.splitlines())
    assert ".env" not in tracked
    assert not [name for name in tracked if name.startswith(".env.") and name != ".env.example"]


def test_gitignore_protects_env_files() -> None:
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore
    assert "!.env.example" in gitignore


def test_security_model_documents_rotation() -> None:
    """已泄露凭据的处置状态必须被文档化（否则等于没处理）。"""
    doc = (REPO_ROOT / "docs" / "SECURITY_MODEL.md").read_text(encoding="utf-8")
    assert "轮换" in doc
    assert "filter-repo" in doc
    assert "git log -S" in doc


def test_prompt_input_files_are_never_tracked() -> None:
    """豁免扫描的需求输入文档必须保持未跟踪。

    ``.gitleaks.toml`` 为 ``docs/rasks-p2-p3.prompt`` 添加了路径豁免（该文件中的
    ``LLM_API_KEY=`` 是空占位符，已人工核对无真实凭据）。一旦该文件被 git 跟踪，
    豁免就会变成"提交进仓库的未扫描文件"，因此这里强制它保持未跟踪状态。
    """
    repo_root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(
        ["git", "ls-files", "docs/*.prompt"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    assert tracked == "", f"需求输入文档不得提交：{tracked}"
