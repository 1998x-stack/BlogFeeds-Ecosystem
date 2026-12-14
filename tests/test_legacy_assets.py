"""``legacy/`` 历史资产的完整性守卫（P2-A Task 2 零丢失迁移 + Task 3 crawler 删除）。

本文件锁定**真实仓库**的迁移结果，而不是临时 fixture：

* ``legacy/MANIFEST.json`` 是迁移当时重算的 sha256 快照（209 条），92 份 ``index.md`` 与
  全部 ``Daily/summary_*.md`` 必须一个不少；
* 清单里的每个文件：仍在工作树里则内容必须未被改动且仍受 git 跟踪；已不在工作树里的
  **只允许**是 Task 3 有意删除的 92 个 ``crawler.py``，且摘要必须与
  ``docs/evidence/P2/crawler-removal.json`` 逐条一致（清单本身不改写，删除另立证据）；
* 迁移脚本本身必须可重入（``--dry-run`` 不动文件，第二次 ``--write`` 是 no-op）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Set

import pytest

from blogfeeds.domain.sources import DEFAULT_CONFIG_RELPATH, SourceRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``scripts/`` 不是包，按文件名直接导入迁移脚本（与 tests/test_audit_repository.py 同法）
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from migrate_legacy_assets import LEGACY_ROOT, legacy_manifest, main  # noqa: E402

#: 归档目录的绝对路径（``LEGACY_ROOT`` 是相对仓库根目录的常量）
LEGACY_DIR = REPO_ROOT / LEGACY_ROOT

#: Task 3 删除 92 个 crawler 时留下的证据（与清单里的 crawler 条目逐条对应）
CRAWLER_REMOVAL_REPORT = REPO_ROOT / "docs" / "evidence" / "P2" / "crawler-removal.json"

#: 迁移当时的信源数（仓库所有者确认的资产规模）
EXPECTED_SOURCE_COUNT = 92

#: ``legacy/sources/*/Daily/summary_*.md`` 的实测数量（若数据增加需显式更新）
EXPECTED_SUMMARY_COUNT = 21

#: ``legacy/MANIFEST.json`` 的条目数 = 现存 117 + Task 3 删除的 92 个 crawler
EXPECTED_MANIFEST_ENTRIES = 209

#: ``legacy/`` 下现存且受 git 跟踪的文件数（= 209 - 92）
EXPECTED_PRESENT_FILES = 117


def _manifest() -> Dict[str, str]:
    """读取 ``legacy/MANIFEST.json``（迁移当时的 sha256 快照）。"""
    payload: Dict[str, str] = json.loads((LEGACY_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    return payload


def _removed_crawlers() -> Dict[str, str]:
    """读取 crawler 删除证据，返回仓库相对路径 → sha256。"""
    payload = json.loads(CRAWLER_REMOVAL_REPORT.read_text(encoding="utf-8"))
    return {entry["path"]: entry["sha256"] for entry in payload["sha256"]}


def test_all_legacy_summaries_preserved() -> None:
    """92 份 index.md 与全部 summary 必须真的在 ``legacy/`` 里——数文件系统，不数清单。"""
    index_md = sorted(LEGACY_DIR.glob("sources/*/index.md"))
    summaries = sorted(LEGACY_DIR.glob("sources/*/Daily/summary_*.md"))
    assert len(index_md) == EXPECTED_SOURCE_COUNT
    assert len(summaries) == EXPECTED_SUMMARY_COUNT
    # 归档目录名必须与注册表的 folder 集合逐一对应（迁移只换父目录，不改名字）
    registry = SourceRegistry.load(REPO_ROOT / DEFAULT_CONFIG_RELPATH)
    assert {path.parent.name for path in index_md} == {source.folder for source in registry.all()}


def test_legacy_files_are_tracked_and_unmodified() -> None:
    """清单里的文件：在则内容未变且受 git 跟踪；不在则必须是有证据的 crawler 删除。"""
    removed = _removed_crawlers()
    tracked: Set[str] = set(
        subprocess.run(
            ["git", "ls-files", "legacy"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
    )
    present: Set[str] = set()
    for rel, digest in _manifest().items():
        repo_relative = (LEGACY_ROOT / rel).as_posix()
        path = LEGACY_DIR / rel
        if path.is_file():
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, rel
            present.add(repo_relative)
            continue
        # 清单是迁移当时的快照，不随 Task 3 改写：唯一允许消失的文件是有证据的 crawler.py
        assert rel.endswith("/crawler.py"), "清单文件缺失且不是 crawler.py: %s" % rel
        assert removed.get(repo_relative) == digest, rel
    assert present <= tracked, "清单里的现存文件必须全部受 git 跟踪: %s" % sorted(present - tracked)


def test_no_legacy_crawler_remains_and_all_sources_covered() -> None:
    """Task 3：重复的 crawler.py 全部删除，但注册表里的 92 个信源一个不少。"""
    crawlers = sorted(LEGACY_DIR.glob("sources/*/crawler.py"))
    assert crawlers == [], f"仍有 {len(crawlers)} 个重复 crawler.py"
    registry = SourceRegistry.load(REPO_ROOT / DEFAULT_CONFIG_RELPATH)
    assert len(registry.all()) == EXPECTED_SOURCE_COUNT  # 删除前后信源数不变


def test_manifest_gap_is_exactly_the_deleted_crawlers() -> None:
    """``MANIFEST.json``（209）减现存受跟踪文件（117）必须正好是删除的 92 个 crawler。

    不把这条差异固定下来，读者跑 ``sha256sum -c`` 会看到 92 条"幻影缺失"，
    无法区分"有意删除"与"真的丢了文件"。
    """
    manifest = set(_manifest())
    current = set(legacy_manifest(LEGACY_DIR))
    assert len(manifest) == EXPECTED_MANIFEST_ENTRIES
    assert len(current) == EXPECTED_PRESENT_FILES
    assert current <= manifest, "现存文件不在清单里: %s" % sorted(current - manifest)

    removed = manifest - current
    assert removed == {rel for rel in removed if rel.endswith("/crawler.py")}, (
        "清单与现存的差异里混进了非 crawler 文件: %s" % sorted(removed)
    )
    assert len(removed) == EXPECTED_SOURCE_COUNT
    assert {LEGACY_ROOT.as_posix() + "/" + rel for rel in removed} == set(_removed_crawlers())


def test_deleted_crawlers_match_removal_report() -> None:
    """清单里的 92 条 crawler 记录必须与删除证据逐条一致（摘要不得被改写）。"""
    recorded = _removed_crawlers()
    crawler_entries = {
        (LEGACY_ROOT / rel).as_posix(): digest
        for rel, digest in _manifest().items()
        if rel.endswith("/crawler.py")
    }
    report = json.loads(CRAWLER_REMOVAL_REPORT.read_text(encoding="utf-8"))
    assert report["total"] == len(crawler_entries) == EXPECTED_SOURCE_COUNT
    assert report["sources_covered_in_registry"] == EXPECTED_SOURCE_COUNT
    assert report["referenced_by"] == []
    assert recorded == crawler_entries


def test_legacy_crawler_code_is_not_referenced() -> None:
    """生产代码不得引用 legacy crawler。

    只扫 ``src/`` 与 ``feed.py``：``tests/`` 里出现的 "crawler" 正是守卫本项删除的断言，
    把它们算作违规会让测试自相矛盾。
    """
    proc = subprocess.run(
        ["grep", "-rn", "-i", "--include=*.py", "-e", "crawler", "src/", "feed.py"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,  # exit 1 = 无命中，不得当失败；exit 2 才是 grep 没跑起来
    )
    assert proc.returncode in (0, 1), f"grep 未能执行（rc={proc.returncode}）: {proc.stderr}"
    assert "crawler" not in proc.stdout.lower()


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
