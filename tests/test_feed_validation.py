"""Feed 合法性判定回归测试（状态模型契约）。

覆盖 P0 缺陷：
  * D5 非法 Feed（截断 XML）被误判为成功
  * D7 合法空 Feed 被误判为失败
  * D5 变体：HTML 错误页 / JSON / 空响应都不算 Feed
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from blogfeeds.acquisition import feedparse
from blogfeeds.domain.models import SUCCESS_STATUSES, FetchStatus
from blogfeeds.domain.url_policy import UrlPolicy
from conftest import FixtureServer, exports_dir, make_settings, run_cli

VALID = (
    '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    "<item><title>One</title><link>https://x/1</link></item>"
    "</channel></rss>"
)
EMPTY = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>'
TRUNCATED = (
    '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    "<item><title>One</title><link>https://x/1</link></item>"
    "<item><title>Two</title><link>https://x/2</link></item>"
    "<item><title>Thr"
) + "p" * 400
HTML_PAGE = "<!DOCTYPE html><html><body>" + "not a feed " * 60 + "</body></html>"
ATOM = (
    '<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
    "<title>t</title><id>https://x/</id>"
    '<entry><title>A</title><id>https://x/a</id><link href="https://x/a"/></entry></feed>'
)


def test_valid_rss_is_ok() -> None:
    status, inspection = feedparse.classify(VALID)
    assert status is FetchStatus.OK
    assert inspection.is_feed is True
    assert inspection.malformed is False
    assert [entry.title for entry in inspection.entries] == ["One"]


def test_valid_atom_is_ok() -> None:
    status, inspection = feedparse.classify(ATOM)
    assert status is FetchStatus.OK
    assert inspection.version.startswith("atom")


def test_valid_empty_feed_is_success_not_failure() -> None:
    """D7：语法合法、零条目 -> EMPTY，且 EMPTY 必须属于成功集合。"""
    status, inspection = feedparse.classify(EMPTY)
    assert status is FetchStatus.EMPTY
    assert status.is_success is True
    assert status in SUCCESS_STATUSES
    assert inspection.is_feed is True
    assert inspection.entry_count == 0


def test_truncated_feed_is_malformed_and_fails() -> None:
    """D5：解析器报 bozo 的文档不得算成功，即使它能解出条目。"""
    status, inspection = feedparse.classify(TRUNCATED)
    assert inspection.malformed is True
    assert inspection.entry_count >= 1  # 确实能解出条目
    assert status is FetchStatus.MALFORMED
    assert status.is_success is False


def test_truncated_feed_can_be_tolerated_explicitly() -> None:
    """严格模式关闭时降级为 OK，但 malformed 痕迹保留（可供审计）。"""
    status, inspection = feedparse.classify(TRUNCATED, strict=False)
    assert status is FetchStatus.OK
    assert inspection.malformed is True


@pytest.mark.parametrize(
    "body",
    [
        "",
        "   \n\t ",
        HTML_PAGE,
        '{"error": "not found"}',
        "plain text, definitely not a feed" * 20,
    ],
)
def test_non_feed_content_is_not_a_feed(body: str) -> None:
    status, inspection = feedparse.classify(body)
    assert status is FetchStatus.NOT_A_FEED
    assert inspection.is_feed is False
    assert status.is_success is False


def test_max_entries_is_respected() -> None:
    items = "".join(
        "<item><title>E%d</title><link>https://x/%d</link></item>" % (i, i) for i in range(20)
    )
    body = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
        + items
        + "</channel></rss>"
    )
    _, inspection = feedparse.classify(body, max_entries=3)
    assert inspection.entry_count == 3


def test_http_status_mapping() -> None:
    assert feedparse.status_for_http(200) is None
    assert feedparse.status_for_http(204) is None
    assert feedparse.status_for_http(301) is FetchStatus.HTTP_ERROR
    assert feedparse.status_for_http(404) is FetchStatus.HTTP_ERROR
    assert feedparse.status_for_http(500) is FetchStatus.HTTP_ERROR


def test_success_status_set_is_closed_under_review() -> None:
    """契约锁定：成功集合**只能**由下列状态组成。

    任何新增（例如有人想把 MALFORMED 也算成功）都必须先改这个断言，
    并在 PR 中说明理由——这是刻意的摩擦。
    """
    assert (
        frozenset({FetchStatus.OK, FetchStatus.EMPTY, FetchStatus.NOT_MODIFIED}) == SUCCESS_STATUSES
    )


def test_empty_feed_does_not_fail_the_run(mixed_repo: Path) -> None:
    """D7 端到端：混合仓库（1 有效 + 1 空）的退出码必须是 0。"""
    result = run_cli(
        ["--date", "2026-06-19", "--chain", "direct", "--allow-private-networks"], mixed_repo
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EMPTY" in result.stdout
    # 空 Feed 也应留下"当天检查过"的痕迹
    summary = exports_dir(mixed_repo) / "fixture-empty.com" / "Daily" / "summary_2026-06-19.md"
    assert summary.is_file()
    assert "*No new entries found.*" in summary.read_text(encoding="utf-8")


def test_empty_feed_is_counted_separately_in_index(mixed_repo: Path) -> None:
    import json

    result = run_cli(
        ["--date", "2026-06-19", "--chain", "direct", "--allow-private-networks"], mixed_repo
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads((exports_dir(mixed_repo) / "index.json").read_text(encoding="utf-8"))
    blog = document["blogs"]["fixture-empty.com"]
    assert blog["has_data_on_date"] is True
    assert blog["entries_on_date"] == 0
    assert document["metadata"]["total_entries_on_date"] == 2  # 只有 fixture-a 的 2 条


def test_malformed_feed_does_not_write_summary(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    """D5 端到端：截断 Feed 不得产出 summary，且要计入失败。"""
    from conftest import write_source

    base = tmp_path / "repo-truncated"
    base.mkdir()
    write_source(base, "fixture-bad.com", feed_server.url("truncated.xml"))
    settings = make_settings(base)
    from blogfeeds.legacy_pipeline import core

    report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )
    assert report.total == 1
    assert report.failed and not report.succeeded
    assert report.failed[0].detail.startswith("malformed")
    # 不依赖布局：整棵树里都不允许存在当天 summary
    written = sorted(path.name for path in base.rglob("summary_2026-06-19.md"))
    assert written == [], "非法 Feed 仍写出了 summary: %s" % written
