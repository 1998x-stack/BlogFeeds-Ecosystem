"""``legacy/`` 历史资产的完整性守卫（P2-A Task 2：零丢失迁移）。

本文件锁定**真实仓库**的迁移结果，而不是临时 fixture：

* ``legacy/MANIFEST.json`` 是迁移后重算的 sha256 清单，92 份 ``index.md`` 与
  全部 ``Daily/summary_*.md`` 必须一个不少；
* 清单里的每个文件都必须仍在工作树里、内容未被改动、且仍受 git 跟踪；
* 迁移脚本本身必须可重入（``--dry-run`` 不动文件，第二次 ``--write`` 是 no-op）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``scripts/`` 不是包，按文件名直接导入迁移脚本（与 tests/test_audit_repository.py 同法）
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from migrate_legacy_assets import LEGACY_ROOT, legacy_manifest, main  # noqa: E402

#: 归档目录的绝对路径（``LEGACY_ROOT`` 是相对仓库根目录的常量）
LEGACY_DIR = REPO_ROOT / LEGACY_ROOT


def test_all_legacy_summaries_preserved() -> None:
    """92 份 index.md 与全部 summary 必须仍在版本控制下。"""
    manifest = json.loads((LEGACY_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    index_md = [p for p in manifest if p.endswith("/index.md")]
    summaries = [p for p in manifest if "/Daily/" in p]
    assert len(index_md) == 92
    assert len(summaries) == 21  # 迁移前实测值；若数据增加需显式更新


def test_legacy_files_are_tracked_and_unmodified() -> None:
    manifest = json.loads((LEGACY_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    for rel, digest in manifest.items():
        assert hashlib.sha256((LEGACY_DIR / rel).read_bytes()).hexdigest() == digest, rel
    tracked = subprocess.run(
        ["git", "ls-files", "legacy"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert len(tracked.splitlines()) >= len(manifest)


def _git(root: Path, *args: str) -> None:
    """在 ``root`` 里执行一条 git 命令（提交身份显式给定，避免依赖全局配置）。"""
    subprocess.run(
        ["git", "-c", "user.name=tests", "-c", "user.email=tests@example.invalid", *args],
        cwd=str(root),
        check=True,
        capture_output=True,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _build_fixture_repo(root: Path) -> Dict[str, Any]:
    """造一个最小可迁移仓库（1 个信源目录 + 1 个根目录历史产物 + 迁移前基线）。"""
    (root / "blog.com" / "Daily").mkdir(parents=True)
    (root / "blog.com" / "index.md").write_text(
        "# blog.com\n\n- **RSS URL**: https://blog.com/feed\n", encoding="utf-8"
    )
    (root / "blog.com" / "crawler.py").write_text("print(1)\n", encoding="utf-8")
    (root / "blog.com" / "Daily" / "summary_2026-06-19.md").write_text("- a\n", encoding="utf-8")
    (root / "feeds.opml").write_text('<opml version="2.0" />\n', encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "sources.yaml").write_text(
        "version: 1\nsources:\n- id: blog.com\n  name: blog.com\n  feed_url: https://blog.com/feed\n"
        "  folder: blog.com\n",
        encoding="utf-8",
    )
    paths = (
        "blog.com/index.md",
        "blog.com/crawler.py",
        "blog.com/Daily/summary_2026-06-19.md",
        "feeds.opml",
    )
    baseline = {
        "records": [
            {"path": rel, "sha256": hashlib.sha256((root / rel).read_bytes()).hexdigest()}
            for rel in paths
        ]
    }
    (root / "docs" / "evidence" / "P2").mkdir(parents=True)
    (root / "docs" / "evidence" / "P2" / "inventory-before.json").write_text(
        json.dumps(baseline), encoding="utf-8"
    )
    _git(root, "init")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "fixture")
    return baseline


def test_dry_run_touches_nothing_and_second_write_is_noop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--dry-run`` 只输出计划；第二次 ``--write`` 必须报 no-op 且不改任何文件。"""
    if shutil.which("git") is None:  # pragma: no cover - CI 与本地都有 git
        pytest.skip("需要 git 才能验证 git mv 行为")
    _build_fixture_repo(tmp_path)

    assert main(["--dry-run"], root=tmp_path) == 0
    assert (tmp_path / "blog.com" / "index.md").is_file()
    assert not (tmp_path / "legacy").exists(), "--dry-run 不得写入任何文件"

    assert main(["--write"], root=tmp_path) == 0
    manifest_path = tmp_path / "legacy" / "MANIFEST.json"
    assert (tmp_path / "legacy" / "sources" / "blog.com" / "index.md").is_file()
    assert (tmp_path / "legacy" / "feeds.opml").is_file()
    assert not (tmp_path / "blog.com").exists(), "信源目录必须整目录移动"
    assert not (tmp_path / "feeds.opml").exists()
    assert manifest_path.is_file()
    capsys.readouterr()

    written = manifest_path.read_bytes()
    assert main(["--write"], root=tmp_path) == 0
    assert "no-op" in capsys.readouterr().out
    assert manifest_path.read_bytes() == written
    assert legacy_manifest(tmp_path / LEGACY_ROOT) == json.loads(written)


def test_write_fails_and_skips_manifest_when_baseline_differs(tmp_path: Path) -> None:
    """迁移后 sha256 与 inventory-before 不一致时必须失败，且不留下“假清单”。"""
    if shutil.which("git") is None:  # pragma: no cover
        pytest.skip("需要 git 才能验证 git mv 行为")
    baseline = _build_fixture_repo(tmp_path)
    baseline["records"][0]["sha256"] = _sha256("被篡改过的内容")
    (tmp_path / "docs" / "evidence" / "P2" / "inventory-before.json").write_text(
        json.dumps(baseline), encoding="utf-8"
    )

    assert main(["--write"], root=tmp_path) == 1
    assert not (tmp_path / "legacy" / "MANIFEST.json").exists()
