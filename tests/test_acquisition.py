"""异步采集引擎集成测试（P1-B）。

全部使用**真实 HTTP**（本地 fixture server），不 mock aiohttp。
覆盖需求 12.2 列出的全部场景。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import List

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.service import (
    AcquisitionPolicy,
    AcquisitionService,
)
from blogfeeds.acquisition.state import InMemoryStateStore
from blogfeeds.domain.config import Settings
from blogfeeds.domain.models import FetchStatus
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy


def make_settings(tmp_path: Path) -> Settings:
    return Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_HTTP_TIMEOUT": "5",
            "BLOG_FEEDS_LOG_LEVEL": "WARNING",
        }
    )


def registry_of(server: AcqServer, paths: List[str]) -> SourceRegistry:
    sources = [
        FeedSource(
            source_id="src-%d" % i,
            name="src-%d" % i,
            feed_url=server.url(path),
        )
        for i, path in enumerate(paths)
    ]
    return SourceRegistry(sources)


def service(
    tmp_path: Path,
    server: AcqServer,
    paths: List[str],
    **policy_kwargs: object,
) -> AcquisitionService:
    defaults = {
        "max_concurrency": 4,
        "per_host_concurrency": 2,
        "request_timeout_seconds": 2,
        "run_timeout_seconds": 30,
        "max_feed_bytes": 1024 * 1024,
        "backoff_base_seconds": 0.01,
        "backoff_max_seconds": 0.05,
        "retry_seed": 0,
    }
    defaults.update(policy_kwargs)
    policy = AcquisitionPolicy(**defaults)  # type: ignore[arg-type]
    return AcquisitionService(
        settings=make_settings(tmp_path),
        registry=registry_of(server, paths),
        policy=policy,
        url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        state_store=InMemoryStateStore(),
    )


def run(coro):
    return asyncio.run(coro)


# ───────────────────────── 状态分类 ─────────────────────────


def test_success_rss(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/ok.xml"]).run())
    assert report.successful_sources == 1
    result = report.source_results[0]
    assert result.status is FetchStatus.OK
    assert result.source_id == "src-0"
    assert result.http_status == 200
    assert result.attempt_count == 1
    assert len(result.entries) == 2
    assert result.content_hash and len(result.content_hash) == 64
    assert result.elapsed_ms >= 0


def test_success_atom(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/atom.xml"]).run())
    assert report.successful_sources == 1
    assert report.source_results[0].status is FetchStatus.OK


def test_empty_feed_is_success(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/empty.xml"]).run())
    assert report.empty_sources == 1
    assert report.failed_sources == 0
    assert report.source_results[0].status is FetchStatus.EMPTY


def test_invalid_xml_is_malformed(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/invalid.xml"]).run())
    assert report.failed_sources == 1
    assert report.source_results[0].status is FetchStatus.MALFORMED


def test_html_masquerade_is_not_a_feed(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/html.html"]).run())
    assert report.source_results[0].status is FetchStatus.NOT_A_FEED


def test_http_404(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/404"]).run())
    result = report.source_results[0]
    assert result.status is FetchStatus.HTTP_ERROR
    assert result.http_status == 404
    assert result.attempt_count == 1  # 4xx 不重试


@pytest.mark.parametrize("path", ["/500", "/429"])
def test_transient_errors_are_retried(tmp_path: Path, path: str) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, [path], max_attempts=3).run())
    result = report.source_results[0]
    assert result.attempt_count == 3
    assert result.status in (FetchStatus.HTTP_ERROR, FetchStatus.RATE_LIMITED)


def test_flaky_server_recovers_within_retries(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/flaky?fails=2"], max_attempts=3).run())
    result = report.source_results[0]
    assert result.status is FetchStatus.OK
    assert result.attempt_count == 3


def test_timeout_is_classified(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/slow?ms=3000"], max_attempts=1)
        report = run(svc.run())
    assert report.source_results[0].status is FetchStatus.TIMEOUT


def test_redirect_is_followed(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/redirect"]).run())
    result = report.source_results[0]
    assert result.status is FetchStatus.OK
    assert result.final_url is not None and result.final_url.endswith("/ok.xml")
    assert result.requested_url.endswith("/redirect")


def test_redirect_loop_is_bounded(tmp_path: Path) -> None:
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/redirect-loop"]).run())
    result = report.source_results[0]
    assert result.status is FetchStatus.HTTP_ERROR
    assert result.error_code == "too_many_redirects"


def test_redirect_to_private_address_is_blocked(tmp_path: Path) -> None:
    """SSRF：重定向到内网必须在**第二跳**被策略拦截。"""
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/redirect-private"]).run())
    result = report.source_results[0]
    assert result.status is FetchStatus.POLICY_BLOCKED
    assert result.error_code == "private_address"


def test_oversized_response_is_blocked(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/big"], max_attempts=1)
        report = run(svc.run())
    result = report.source_results[0]
    assert result.status is FetchStatus.POLICY_BLOCKED
    assert result.error_code == "response_too_large"


def test_compressed_oversized_response_is_blocked(tmp_path: Path) -> None:
    """压缩后很小但解压后超限，也必须被拦截（限制的是解压后大小）。"""
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/big-gzip"], max_attempts=1)
        report = run(svc.run())
    assert report.source_results[0].status is FetchStatus.POLICY_BLOCKED


def test_connection_interruption_is_network_error(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/interrupt"], max_attempts=1)
        report = run(svc.run())
    assert report.source_results[0].status is FetchStatus.NETWORK_ERROR


def test_policy_blocks_non_http_scheme(tmp_path: Path) -> None:
    source = FeedSource(source_id="bad", name="bad", feed_url="file:///etc/passwd")
    svc = AcquisitionService(
        settings=make_settings(tmp_path),
        registry=SourceRegistry([source]),
        policy=AcquisitionPolicy(max_attempts=1),
        url_policy=UrlPolicy(),
    )
    report = run(svc.run())
    assert report.source_results[0].status is FetchStatus.POLICY_BLOCKED


# ───────────────────────── 条件请求 ─────────────────────────


def test_conditional_request_uses_etag_and_returns_304(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/conditional.xml"])
        first = run(svc.run())
        second = run(svc.run())
    assert first.source_results[0].status is FetchStatus.OK
    assert second.source_results[0].status is FetchStatus.NOT_MODIFIED
    assert second.not_modified_sources == 1
    assert second.failed_sources == 0


def test_conditional_request_uses_last_modified(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/lastmod.xml"])
        run(svc.run())
        second = run(svc.run())
    assert second.source_results[0].status is FetchStatus.NOT_MODIFIED


def test_invalid_feed_does_not_poison_etag_state(tmp_path: Path) -> None:
    """收到非法 Feed 时不得写入新的 ETag（否则会永久 304 卡死）。"""
    with AcqServer() as server:
        store = InMemoryStateStore()
        svc = service(tmp_path, server, ["/conditional.xml"])
        svc.state_store = store
        run(svc.run())
        before = store.get("src-0")
        assert before.etag is not None

        # 直接把状态清掉再塞一个"非法"响应的场景：用 /invalid.xml 验证不推进
        bad = service(tmp_path, server, ["/invalid.xml"])
        bad.state_store = store
        bad.registry = SourceRegistry(
            [FeedSource(source_id="src-0", name="src-0", feed_url=server.url("/invalid.xml"))]
        )
        run(bad.run())
    after = store.get("src-0")
    assert after.etag == before.etag, "非法 Feed 不得覆盖已有 ETag"


def test_304_does_not_clear_etag(tmp_path: Path) -> None:
    with AcqServer() as server:
        store = InMemoryStateStore()
        svc = service(tmp_path, server, ["/conditional.xml"])
        svc.state_store = store
        run(svc.run())
        etag = store.get("src-0").etag
        run(svc.run())
    state = store.get("src-0")
    assert state.etag == etag
    assert state.last_status == "not_modified"
    assert state.consecutive_failures == 0


def test_failure_increments_consecutive_failures(tmp_path: Path) -> None:
    with AcqServer() as server:
        store = InMemoryStateStore()
        svc = service(tmp_path, server, ["/500"], max_attempts=1)
        svc.state_store = store
        run(svc.run())
        run(svc.run())
    state = store.get("src-0")
    assert state.consecutive_failures == 2
    assert state.etag is None


# ───────────────────────── 并发 & 预算 ─────────────────────────


def test_peak_concurrency_is_bounded(tmp_path: Path) -> None:
    paths = ["/slow?ms=150"] * 8
    with AcqServer() as server:
        svc = service(tmp_path, server, paths, max_concurrency=3, per_host_concurrency=3)
        report = run(svc.run())
    assert report.attempted_sources == 8
    assert report.peak_concurrency <= 3, report.peak_concurrency


def test_per_host_concurrency_limits_single_host(tmp_path: Path) -> None:
    paths = ["/slow?ms=120"] * 6
    with AcqServer() as server:
        svc = service(tmp_path, server, paths, max_concurrency=8, per_host_concurrency=2)
        report = run(svc.run())
    assert report.peak_concurrency <= 2, report.peak_concurrency


def test_results_order_is_deterministic(tmp_path: Path) -> None:
    """并发完成顺序不同，但结果顺序必须等于输入顺序。"""
    paths = ["/slow?ms=%d" % (60 + 10 * i) for i in range(6)]
    with AcqServer() as server:
        report = run(service(tmp_path, server, paths).run())
    assert [r.source_id for r in report.source_results] == ["src-%d" % i for i in range(6)]


def test_run_budget_cancels_pending(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(
            tmp_path,
            server,
            ["/slow?ms=3000", "/ok.xml"],
            run_timeout_seconds=0.4,
            max_attempts=1,
        )
        started = time.monotonic()
        report = run(svc.run())
        elapsed = time.monotonic() - started
    assert elapsed < 2.5, elapsed
    assert report.cancelled_sources >= 1
    assert any(r.status is FetchStatus.CANCELLED for r in report.source_results)


def test_disabled_sources_are_not_fetched(tmp_path: Path) -> None:
    with AcqServer() as server:
        sources = [
            FeedSource(source_id="on", name="on", feed_url=server.url("/ok.xml")),
            FeedSource(source_id="off", name="off", feed_url=server.url("/404"), enabled=False),
        ]
        svc = AcquisitionService(
            settings=make_settings(tmp_path),
            registry=SourceRegistry(sources),
            policy=AcquisitionPolicy(max_attempts=1),
            url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        )
        report = run(svc.run())
    assert report.configured_sources == 2
    assert report.enabled_sources == 1
    assert report.attempted_sources == 1


def test_single_session_per_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一次运行只允许创建一个 aiohttp session，并且必须关闭。"""
    import aiohttp

    created = []
    real = aiohttp.ClientSession

    def factory(*args, **kwargs):
        session = real(*args, **kwargs)
        created.append(session)
        return session

    monkeypatch.setattr(aiohttp, "ClientSession", factory)
    with AcqServer() as server:
        run(service(tmp_path, server, ["/ok.xml", "/atom.xml"]).run())
    assert len(created) == 1
    assert created[0].closed is True


def test_report_dict_is_json_serializable(tmp_path: Path) -> None:
    import json

    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/ok.xml", "/404"]).run())
    payload = json.loads(json.dumps(report.as_dict(), ensure_ascii=False))
    assert payload["successful_sources"] == 1
    assert payload["failed_sources"] == 1
    assert payload["failure_categories"]["http_404"] == 1
    assert len(payload["source_results"]) == 2


def test_elapsed_and_attempts_are_recorded(tmp_path: Path) -> None:
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/flaky?fails=1"], max_attempts=3)
        report = run(svc.run())
    result = report.source_results[0]
    assert result.attempt_count == 2
    assert result.elapsed_ms >= 0
    assert result.status is FetchStatus.OK


# ───────────────────────── 策略配置 ─────────────────────────


def test_policy_rejects_unknown_fields() -> None:
    from blogfeeds.domain.errors import ConfigError

    with pytest.raises(ConfigError) as exc:
        AcquisitionPolicy.from_mapping({"acquisition": {"max_concurreny": 4}})
    assert "未知字段" in str(exc.value)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_concurrency": 0},
        {"per_host_concurrency": 0},
        {"max_attempts": 0},
        {"request_timeout_seconds": 0},
        {"max_feed_bytes": 10},
    ],
)
def test_policy_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        AcquisitionPolicy(**kwargs)


def test_policy_defaults_match_config_file() -> None:
    from blogfeeds.acquisition.service import DEFAULT_POLICY_PATH

    repo = Path(__file__).resolve().parents[1]
    from_file = AcquisitionPolicy.load(repo / DEFAULT_POLICY_PATH)
    assert from_file == AcquisitionPolicy()


# ───────────────────────── 单源故障不得拖垮整轮（C2）─────────────────────────


def test_out_of_range_port_is_policy_blocked_and_run_completes(tmp_path: Path) -> None:
    """C2：越界端口必须归类为 POLICY_BLOCKED，且不影响同轮其它信源。"""
    with AcqServer() as server:
        sources = [
            FeedSource(
                source_id="bad-port", name="bad-port", feed_url="http://127.0.0.1:99999/feed.xml"
            ),
            FeedSource(source_id="good", name="good", feed_url=server.url("/ok.xml")),
        ]
        svc = AcquisitionService(
            settings=make_settings(tmp_path),
            registry=SourceRegistry(sources),
            policy=AcquisitionPolicy(max_attempts=1, request_timeout_seconds=2),
            url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        )
        report = run(svc.run())
    assert [r.source_id for r in report.source_results] == ["bad-port", "good"]
    assert report.source_results[0].status is FetchStatus.POLICY_BLOCKED
    assert report.source_results[0].error_code == "invalid_port"
    assert report.source_results[1].status is FetchStatus.OK
    assert report.failed_sources == 1
    assert report.successful_sources == 1


def test_redirect_to_out_of_range_port_does_not_kill_run(tmp_path: Path) -> None:
    """C2：远端 302 到 `http://host:99999/` 只让该源被拦截，整轮照常完成。"""
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/redirect-bad-port", "/ok.xml"]).run())
    blocked, ok = report.source_results
    assert blocked.status is FetchStatus.POLICY_BLOCKED
    assert blocked.error_code == "invalid_port"
    assert ok.status is FetchStatus.OK
    assert report.attempted_sources == 2


def test_unexpected_exception_in_one_source_does_not_kill_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2：单个信源的意外异常只把该源标记失败，不能让整轮采集抛出。"""
    from blogfeeds.acquisition import async_http

    real_get = async_http.AsyncHttpClient.get

    async def boom_for_ok(self, url, **kwargs):
        if url.endswith("/ok.xml"):
            raise RuntimeError("transport exploded")
        return await real_get(self, url, **kwargs)

    monkeypatch.setattr(async_http.AsyncHttpClient, "get", boom_for_ok)
    with AcqServer() as server:
        report = run(service(tmp_path, server, ["/ok.xml", "/atom.xml"]).run())
    assert report.attempted_sources == 2
    assert report.failed_sources == 1
    assert report.successful_sources == 1
    failed = report.source_results[0]
    assert failed.source_id == "src-0"
    assert failed.status is FetchStatus.NETWORK_ERROR
    assert failed.error_code == "internal_error"
    assert "RuntimeError" in (failed.error_message or "")
    assert report.source_results[1].status is FetchStatus.OK


# ───────────────────────── 空选集（I3）─────────────────────────


def test_empty_selection_returns_empty_report(tmp_path: Path) -> None:
    """I3：没有选到任何信源时不得崩（`asyncio.wait(())` 会抛 ValueError）。"""
    with AcqServer() as server:
        svc = service(tmp_path, server, ["/ok.xml"])
        report = run(svc.run(sources=[]))
    assert report.attempted_sources == 0
    assert report.source_results == []
    assert report.finished_at is not None
    assert report.duration_seconds >= 0


# ───────────────────────── 阻塞型 DNS（I5）─────────────────────────


def test_slow_dns_does_not_stall_other_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I5：DNS 解析必须离开事件循环——慢解析器不能卡住其它信源与整体预算。

    注意测量方式：``asyncio.run`` 退出时会等默认执行器里的线程结束（那是**已放弃**的
    解析线程，不属于本轮运行），所以这里在事件循环**内部**计时，而不是计墙钟。
    """
    import threading

    slow_host = "slow-resolver.invalid"

    def slow_resolver(host: str):
        if host == slow_host:
            threading.Event().wait(1.5)  # 远超声明的整轮预算 0.5s
        return ("127.0.0.1",)

    with AcqServer() as server:
        sources = [
            FeedSource(source_id="slow", name="slow", feed_url="http://%s/ok.xml" % slow_host),
            FeedSource(source_id="fast", name="fast", feed_url=server.url("/ok.xml")),
        ]
        svc = AcquisitionService(
            settings=make_settings(tmp_path),
            registry=SourceRegistry(sources),
            policy=AcquisitionPolicy(
                max_attempts=1, request_timeout_seconds=2, run_timeout_seconds=0.5
            ),
            url_policy=UrlPolicy(resolver=slow_resolver, allowed_hosts=["127.0.0.1"]),
        )

        async def measure():
            started = time.monotonic()
            report = await svc.run()
            return report, time.monotonic() - started

        report, elapsed = run(measure())
    assert elapsed < 1.0, "DNS 阻塞了事件循环：整轮跑了 %.2fs" % elapsed
    statuses = {r.source_id: r.status for r in report.source_results}
    assert statuses["fast"] is FetchStatus.OK
    assert statuses["slow"] is FetchStatus.CANCELLED
