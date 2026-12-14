"""重试策略、Article 规范化、HTTP 客户端的单元测试（P1-B）。"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from pathlib import Path

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.async_http import AsyncHttpClient, HttpResponse, _parse_retry_after
from blogfeeds.acquisition.normalize import (
    ArticleCandidate,
    canonicalize_url,
    parse_datetime,
    to_candidate,
    to_candidates,
)
from blogfeeds.acquisition.retry import RetryPolicy
from blogfeeds.domain.models import FeedEntry, FeedInspection, FetchStatus
from blogfeeds.domain.url_policy import UrlPolicy

REPO_ROOT = Path(__file__).resolve().parents[1]


# ─────────────────────────── RetryPolicy ───────────────────────────


@pytest.mark.parametrize(
    ("status", "http_status", "expected"),
    [
        (FetchStatus.TIMEOUT, None, True),
        (FetchStatus.NETWORK_ERROR, None, True),
        (FetchStatus.RATE_LIMITED, 429, True),
        (FetchStatus.HTTP_ERROR, 500, True),
        (FetchStatus.HTTP_ERROR, 503, True),
        (FetchStatus.HTTP_ERROR, 429, True),
        (FetchStatus.HTTP_ERROR, 404, False),
        (FetchStatus.HTTP_ERROR, 403, False),
        (FetchStatus.POLICY_BLOCKED, None, False),
        (FetchStatus.PARSE_ERROR, None, False),
        (FetchStatus.NOT_A_FEED, None, False),
        (FetchStatus.MALFORMED, None, False),
        (FetchStatus.TLS_ERROR, None, False),
        (FetchStatus.CANCELLED, None, False),
        (FetchStatus.OK, 200, False),
    ],
)
def test_should_retry_matrix(status: FetchStatus, http_status, expected: bool) -> None:
    assert RetryPolicy().should_retry(status, http_status) is expected


def test_backoff_is_exponential_and_capped() -> None:
    policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=8.0, jitter_ratio=0.0)
    assert policy.delay_for(1) == 1.0
    assert policy.delay_for(2) == 2.0
    assert policy.delay_for(3) == 4.0
    assert policy.delay_for(4) == 8.0
    assert policy.delay_for(10) == 8.0


def test_backoff_jitter_is_deterministic_with_seed() -> None:
    policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=10.0, jitter_ratio=0.3)
    first = [policy.delay_for(2, rng=random.Random(42)) for _ in range(3)]
    second = [policy.delay_for(2, rng=random.Random(42)) for _ in range(3)]
    assert first == second
    for value in first:
        assert 1.4 <= value <= 2.6  # 2.0 ± 30%


def test_retry_after_is_respected_and_capped() -> None:
    policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=5.0)
    assert policy.delay_for(1, retry_after_seconds=3) == 3.0
    assert policy.delay_for(1, retry_after_seconds=0) == 0.0
    assert policy.delay_for(1, retry_after_seconds=999) == 5.0


@pytest.mark.parametrize(
    "kwargs", [{"max_attempts": 0}, {"jitter_ratio": 1.5}, {"base_delay_seconds": -1}]
)
def test_policy_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


def test_parse_retry_after_variants() -> None:
    assert _parse_retry_after("5") == 5.0
    assert _parse_retry_after("0") == 0.0
    assert _parse_retry_after("-3") is None
    assert _parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert _parse_retry_after(None) is None


# ─────────────────────────── URL 规范化 ───────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://Example.COM:443/post?b=2#frag", "https://example.com/post?b=2"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        # 查询参数必须保留（往往承载文章身份）
        ("https://example.com/?p=123", "https://example.com/?p=123"),
        ("mailto:a@b.c", None),
        ("javascript:alert(1)", None),
        ("", None),
        (None, None),
        ("not a url", None),
    ],
)
def test_canonicalize_url(raw, expected) -> None:
    assert canonicalize_url(raw) == expected


# ─────────────────────────── 时间规范化 ───────────────────────────


def test_parse_datetime_iso8601_variants() -> None:
    expected = datetime(2026, 6, 19, 10, 0, tzinfo=timezone.utc)
    assert parse_datetime("2026-06-19T10:00:00Z") == expected
    assert parse_datetime("2026-06-19T18:00:00+08:00") == expected
    assert parse_datetime("2026-06-19 10:00:00+00:00") == expected


def test_parse_datetime_rfc822() -> None:
    assert parse_datetime("Thu, 19 Jun 2026 10:00:00 GMT") == datetime(
        2026, 6, 19, 10, 0, tzinfo=timezone.utc
    )


def test_parse_datetime_from_struct_time() -> None:
    import time

    struct = time.gmtime(1781000000)
    value = parse_datetime(None, struct)
    assert value is not None and value.tzinfo is not None
    assert value.year >= 2026


@pytest.mark.parametrize("raw", [None, "", "   ", "not a date", "2026-13-45"])
def test_parse_datetime_returns_none_when_unknown(raw) -> None:
    assert parse_datetime(raw) is None


def test_unknown_publish_time_stays_none() -> None:
    """禁止把抓取时间伪装成发布时间。"""
    entry = FeedEntry(title="t", link="https://x/1")
    candidate = to_candidate("s", entry, datetime.now(timezone.utc))
    assert candidate.published_at is None
    assert candidate.updated_at is None


# ─────────────────────────── ArticleCandidate ───────────────────────────


def test_candidate_prefers_guid_for_identity() -> None:
    entry = FeedEntry(title="t", link="https://x/a?utm=1", external_id="guid-9")
    candidate = to_candidate("s", entry, datetime.now(timezone.utc))
    assert candidate.identity_key == "external:guid-9"
    assert candidate.url == "https://x/a?utm=1"  # 查询参数保留


def test_candidate_falls_back_to_url_when_no_guid() -> None:
    entry = FeedEntry(title="t", link="https://x/a")
    candidate = to_candidate("s", entry, datetime.now(timezone.utc))
    assert candidate.identity_key == "url:https://x/a"


def test_candidate_does_not_use_guid_as_url_when_not_url_like() -> None:
    entry = FeedEntry(title="t", link="#", external_id="tag:fixture,2026:1")
    candidate = to_candidate("s", entry, datetime.now(timezone.utc))
    assert candidate.external_id == "tag:fixture,2026:1"
    assert candidate.url is None


def test_to_candidates_requires_aware_datetime() -> None:
    inspection = FeedInspection(is_feed=True, malformed=False)
    with pytest.raises(ValueError):
        to_candidates("s", inspection, datetime(2026, 1, 1))


def test_to_candidates_preserves_feed_order() -> None:
    entries = tuple(FeedEntry(title="e%d" % i, link="https://x/%d" % i) for i in range(5))
    inspection = FeedInspection(is_feed=True, malformed=False, entries=entries)
    candidates = to_candidates("s", inspection, datetime.now(timezone.utc))
    assert [c.title for c in candidates] == ["e0", "e1", "e2", "e3", "e4"]


def test_candidate_is_frozen() -> None:
    import dataclasses

    candidate = ArticleCandidate(source_id="s", title="t", discovered_at=datetime.now(timezone.utc))
    with pytest.raises(dataclasses.FrozenInstanceError):
        candidate.title = "x"  # type: ignore[misc]


# ─────────────────────────── HTTP 客户端细节 ───────────────────────────


def test_headers_are_case_insensitive_lowercase(tmp_path: Path) -> None:
    from blogfeeds.domain.config import Settings

    settings = Settings.from_env(
        environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path), "BLOG_FEEDS_HTTP_TIMEOUT": "5"}
    )

    async def run() -> HttpResponse:
        with AcqServer() as server:
            async with AsyncHttpClient(
                settings, UrlPolicy(allowed_hosts=["127.0.0.1"]), timeout_seconds=3
            ) as client:
                return await client.get(server.url("/conditional.xml"))

    response = asyncio.run(run())
    assert response.etag == '"fixture-etag-v1"'


def test_client_requires_context_manager(tmp_path: Path) -> None:
    from blogfeeds.domain.config import Settings

    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})
    client = AsyncHttpClient(settings, UrlPolicy())
    with pytest.raises(RuntimeError):
        _ = client.session


def test_external_session_is_not_closed_owned(tmp_path: Path) -> None:
    """传入外部 session 时，客户端不应替调用方关闭它。"""
    import aiohttp

    from blogfeeds.domain.config import Settings

    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})

    async def run() -> bool:
        async with aiohttp.ClientSession() as session:
            async with AsyncHttpClient(settings, UrlPolicy(), session=session) as client:
                await client.get(
                    "http://127.0.0.1:1/nothing",
                )
            return session.closed

    assert asyncio.run(run()) is False
