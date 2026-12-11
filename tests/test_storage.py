"""存储层与原子写回归测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from blogfeeds import storage
from blogfeeds.errors import StorageError
from blogfeeds.models import FeedEntry


def test_atomic_write_creates_file(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "out.txt"
    storage.atomic_write_text(target, "hello\n")
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert not (target.parent / "sub").exists() or target.parent.is_dir()


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    storage.atomic_write_text(target, "a")
    storage.atomic_write_text(target, "b")
    leftovers = [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")]
    assert leftovers == []
    assert target.read_text(encoding="utf-8") == "b"


def test_atomic_write_replaces_atomically(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    target.write_text("old", encoding="utf-8")
    storage.atomic_write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "new"


def test_atomic_write_failure_is_explicit(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(StorageError):
        storage.atomic_write_text(blocker / "nested" / "out.txt", "data")


def test_extract_entries_reads_valid_feed(feed_server: object) -> None:
    url = feed_server.base  # type: ignore[attr-defined]
    body = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
        "<item><title>One</title><link>%s/1</link></item>"
        "<item><title>Two</title><link>%s/2</link></item>"
        "</channel></rss>"
    ) % (url, url)
    entries = storage.extract_entries(body)
    assert [entry.title for entry in entries] == ["One", "Two"]
    assert entries[0].link.endswith("/1")


def test_extract_entries_respects_max_entries() -> None:
    body = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    body += "".join(
        "<item><title>E%d</title><link>https://x/%d</link></item>" % (i, i) for i in range(20)
    )
    body += "</channel></rss>"
    body += "<!-- " + "p" * 300 + " -->"
    assert len(storage.extract_entries(body, max_entries=3)) == 3


def test_extract_entries_returns_empty_for_short_body() -> None:
    assert storage.extract_entries("<rss></rss>") == []


def test_extract_entries_returns_empty_for_html() -> None:
    assert storage.extract_entries("<html><body>" + "x" * 400 + "</body></html>") == []


def test_feed_entry_escapes_brackets() -> None:
    entry = FeedEntry(title="a [b] c", link="https://x/1")
    assert entry.as_markdown() == "- [a \\[b\\] c](https://x/1)"


def test_count_summary_entries(tmp_path: Path) -> None:
    path = tmp_path / "summary.md"
    path.write_text("# t\n\n- [a](https://x/1)\n- [b](https://x/2)\n", encoding="utf-8")
    assert storage.count_summary_entries(path) == 2
    assert storage.count_summary_entries(tmp_path / "missing.md") == 0
