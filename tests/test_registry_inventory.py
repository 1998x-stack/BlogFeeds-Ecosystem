"""信源清单完整性回归测试（DoD：92 个信源元数据完整保留）。

这里锁定的是**真实仓库**的资产，而不是临时 fixture：
任何"顺手删掉/改错一个信源"的改动都必须让本文件失败。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from blogfeeds.acquisition import registry
from blogfeeds.acquisition.registry import SKIP_DIRS, all_sources, load_from_opml, url_drift
from blogfeeds.domain.config import legacy_asset_path, legacy_sources_dir

REPO_ROOT = Path(__file__).resolve().parents[1]

#: P2-A 之后信源 Markdown 数据在 ``legacy/sources/``（迁移前在仓库根目录）
LEGACY_SOURCES = legacy_sources_dir(REPO_ROOT)

#: Phase 0 基线信源数（仓库所有者确认的资产规模）
EXPECTED_SOURCE_COUNT = 92

#: 基线指纹：``"{folder}\t{rss_url}"`` 排序拼接后的 sha256。
#: 用于在"数量没变但内容被改"的情况下也能报警。
EXPECTED_SOURCES_DIGEST = "c88f7e18ae6570858c709290f1d25ad4b34d64e62c612e1f426b630f60d89e9d"

#: 已知（并且接受）的 index.md 与 OPML 漂移；新增漂移必须让本测试失败。
KNOWN_URL_DRIFT = {
    "antirez.com": ("https://antirez.com/rss", "http://antirez.com/rss"),
}


def test_source_count_is_preserved() -> None:
    sources = all_sources(REPO_ROOT)
    assert len(sources) == EXPECTED_SOURCE_COUNT


def test_source_digest_is_unchanged() -> None:
    sources = all_sources(REPO_ROOT)
    payload = "".join("%s\t%s\n" % (s.folder, s.rss_url) for s in sources)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    assert digest == EXPECTED_SOURCES_DIGEST, (
        "信源清单发生变化：若为有意变更，请同步更新 docs/DATA_MODEL.md 与本处指纹"
    )


def test_every_source_has_folder_and_url() -> None:
    for source in all_sources(REPO_ROOT):
        assert source.folder == source.folder.strip()
        assert source.rss_url.startswith(("http://", "https://")), source
        assert (LEGACY_SOURCES / source.folder / "index.md").is_file()


def test_sources_are_sorted_and_unique() -> None:
    folders = [s.folder for s in all_sources(REPO_ROOT)]
    assert folders == sorted(folders)
    assert len(set(folders)) == len(folders)


def test_opml_matches_index_md_except_known_drift() -> None:
    opml_path = legacy_asset_path(REPO_ROOT, "feeds.opml")
    assert opml_path.is_file()
    opml = load_from_opml(opml_path)
    assert len(opml) == EXPECTED_SOURCE_COUNT
    assert url_drift(REPO_ROOT) == KNOWN_URL_DRIFT


def test_legacy_crawler_scripts_are_gone_and_sources_still_covered() -> None:
    """重复的 crawler.py 已删除，但 92 个信源仍被注册表完整覆盖。

    P0 阶段"保护 92 个 crawler"的契约已被 P2 需求 §8 明确取代：删除的只是重复的抓取
    脚本（运行期已由 ``src/blogfeeds`` 提供）。真正需要守住的安全属性是"历史数据与
    信源覆盖不能跟着少"：92 个信源目录仍各自带有入口 ``index.md``，且与
    :func:`all_sources` 的信源集合完全一致。
    """
    assert sorted(LEGACY_SOURCES.glob("*/crawler.py")) == [], "重复的 crawler.py 应已删除"
    covered = sorted(path.parent.name for path in LEGACY_SOURCES.glob("*/index.md"))
    assert covered == sorted(source.folder for source in all_sources(REPO_ROOT))
    assert len(covered) == EXPECTED_SOURCE_COUNT


def test_skip_dirs_do_not_hide_real_sources() -> None:
    sources = {s.folder for s in all_sources(REPO_ROOT)}
    for reserved in ("src", "tests", "docs", "scripts"):
        assert reserved in SKIP_DIRS
        assert reserved not in sources


def test_registry_ignores_directories_without_index_md(tmp_path: Path) -> None:
    (tmp_path / "no-index").mkdir()
    (tmp_path / "not-a-source").mkdir()
    (tmp_path / "not-a-source" / "index.md").write_text("# x\n", encoding="utf-8")
    assert registry.load_from_index_md(tmp_path) == []


def test_registry_parses_metadata_fields(tmp_path: Path) -> None:
    folder = tmp_path / "example.com"
    folder.mkdir()
    (folder / "index.md").write_text(
        "# Example Blog\n\n- **RSS URL**: https://example.invalid/feed.xml\n"
        "- **Website**: https://example.invalid\n",
        encoding="utf-8",
    )
    sources = registry.load_from_index_md(tmp_path)
    assert len(sources) == 1
    assert sources[0].title == "Example Blog"
    assert sources[0].rss_url == "https://example.invalid/feed.xml"
    assert sources[0].website == "https://example.invalid"


def test_missing_opml_is_explicit_error(tmp_path: Path) -> None:
    from blogfeeds.domain.errors import SourceRegistryError

    with pytest.raises(SourceRegistryError):
        load_from_opml(tmp_path / "nope.opml")
