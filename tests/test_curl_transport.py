"""curl 传输层与 proxy_curl fetcher 回归测试。

覆盖 P0 缺陷 D6：``curl -s`` 对 HTTP 404 的退出码仍是 0，
旧实现因此把错误页当成成功内容。现在必须显式回报 HTTP 状态码。
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from blogfeeds.acquisition import curl_transport
from blogfeeds.acquisition.fetchers.proxy_curl import ProxyCurlFetcher
from blogfeeds.domain.models import FetchStatus
from blogfeeds.domain.url_policy import UrlPolicy
from conftest import FixtureServer, make_settings

pytestmark = pytest.mark.skipif(shutil.which("curl") is None, reason="需要系统 curl")


def test_build_command_has_no_proxy_by_default() -> None:
    cmd = curl_transport.build_command("https://example.invalid/feed", None, 5)
    assert "-x" not in cmd
    assert "-o" in cmd and "--write-out" in cmd
    assert cmd[-1] == "https://example.invalid/feed"


def test_build_command_includes_proxy_when_configured() -> None:
    cmd = curl_transport.build_command("https://example.invalid/feed", "http://127.0.0.1:7890", 5)
    assert cmd[cmd.index("-x") + 1] == "http://127.0.0.1:7890"


def test_parse_output_splits_body_and_status() -> None:
    stdout = "BODY-CONTENT" + curl_transport.STATUS_MARKER + "404"
    body, status = curl_transport.parse_output(stdout)
    assert body == "BODY-CONTENT"
    assert status == 404


def test_parse_output_without_marker_returns_none_status() -> None:
    body, status = curl_transport.parse_output("just a body")
    assert body == "just a body"
    assert status is None


def test_proxy_curl_reports_http_error_for_404(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    """D6 核心断言：404 必须是 http_error，绝不能是成功。"""
    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_PROXY="")
    fetcher = ProxyCurlFetcher(settings=settings)
    fetcher.attach_target_security(url_policy=local_url_policy)
    result = asyncio.run(fetcher.fetch(feed_server.url("missing-feed.xml")))
    assert result.status is FetchStatus.HTTP_ERROR
    assert result.is_success is False
    assert result.http_status == 404


def test_proxy_curl_succeeds_for_valid_feed(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_PROXY="")
    fetcher = ProxyCurlFetcher(settings=settings)
    fetcher.attach_target_security(url_policy=local_url_policy)
    result = asyncio.run(fetcher.fetch(feed_server.url("valid.xml")))
    assert result.status is FetchStatus.OK
    assert [entry.title for entry in result.entries] == ["Entry One", "Entry Two"]


def test_proxy_curl_reports_not_a_feed_for_html(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_PROXY="")
    fetcher = ProxyCurlFetcher(settings=settings)
    fetcher.attach_target_security(url_policy=local_url_policy)
    result = asyncio.run(fetcher.fetch(feed_server.url("notafeed.html")))
    assert result.status is FetchStatus.NOT_A_FEED
    assert result.http_status == 200


def test_proxy_curl_reports_empty_feed_as_success(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    """D7 在 fetcher 层的对应断言。"""
    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_PROXY="")
    fetcher = ProxyCurlFetcher(settings=settings)
    fetcher.attach_target_security(url_policy=local_url_policy)
    result = asyncio.run(fetcher.fetch(feed_server.url("empty.xml")))
    assert result.status is FetchStatus.EMPTY
    assert result.is_success is True


def test_direct_and_curl_agree_on_status(
    tmp_path: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    """两种传输层对同一内容必须给出一致的状态（防止判定逻辑分叉）。"""
    import aiohttp

    from blogfeeds.acquisition.fetchers.direct import DirectFetcher

    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_PROXY="")

    async def _direct(url: str) -> object:
        async with aiohttp.ClientSession() as session:
            fetcher = DirectFetcher(settings=settings, session=session)
            fetcher.attach_target_security(url_policy=local_url_policy)
            return await fetcher.fetch(url)

    curl_fetcher = ProxyCurlFetcher(settings=settings)
    curl_fetcher.attach_target_security(url_policy=local_url_policy)
    for name in ("valid.xml", "empty.xml", "truncated.xml", "notafeed.html", "missing-feed.xml"):
        url = feed_server.url(name)
        direct_result = asyncio.run(_direct(url))
        curl_result = asyncio.run(curl_fetcher.fetch(url))
        assert direct_result.status is curl_result.status, "%s: %s vs %s" % (
            name,
            direct_result.status,
            curl_result.status,
        )
