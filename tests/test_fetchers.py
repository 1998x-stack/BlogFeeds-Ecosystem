"""Fetcher 装配与 Session 生命周期回归测试。

覆盖 P0 缺陷：
  * D1 DirectFetcher 初始化参数不匹配（链路装配直接崩）
  * D2 HTTP Session 生命周期错误（无 session 创建/关闭）
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, List

import aiohttp
import pytest

from blogfeeds.acquisition.fetcher import BaseFetcher, build_chain, list_fetchers
from blogfeeds.acquisition.fetchers.direct import DirectFetcher
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.legacy_pipeline import core
from conftest import FixtureServer, make_settings


def test_every_registered_fetcher_shares_one_constructor_signature(mini_repo: Path) -> None:
    """D1：所有 fetcher 都必须能用统一的 (settings, session) 签名构造。"""

    class _DummySession:
        pass

    settings = make_settings(mini_repo)
    session: Any = _DummySession()
    for name, cls in list_fetchers().items():
        instance = cls(settings=settings, session=session)
        assert instance.settings is settings, name
        assert instance.session is session, name


def test_direct_fetcher_requires_a_session(mini_repo: Path) -> None:
    """D1 的另一半：缺少 session 时必须立刻给出明确错误，而不是运行期才炸。"""
    settings = make_settings(mini_repo)
    with pytest.raises(ValueError):
        DirectFetcher(settings=settings, session=None)


def test_build_chain_instantiates_without_extra_args(mini_repo: Path) -> None:
    """D1：链路装配不能因为构造参数不匹配而失败。"""
    settings = make_settings(mini_repo)

    async def _build() -> List[BaseFetcher]:
        async with aiohttp.ClientSession() as session:
            return build_chain(settings, session=session, names=["direct", "proxy_curl"])

    chain = asyncio.run(_build())
    assert [fetcher.fetcher_name for fetcher in chain] == ["direct", "proxy_curl"]


def test_unavailable_fetchers_are_skipped_not_failing(mini_repo: Path) -> None:
    """未实现的 fetcher（rsshub/html_parse）应被跳过而非计入失败。"""
    settings = make_settings(mini_repo)

    async def _build() -> List[str]:
        async with aiohttp.ClientSession() as session:
            return [f.fetcher_name for f in build_chain(settings, session=session)]

    assert asyncio.run(_build()) == ["direct", "proxy_curl"]


def test_exactly_one_session_per_run_and_it_is_closed(
    mini_repo: Path, monkeypatch: pytest.MonkeyPatch, local_url_policy: UrlPolicy
) -> None:
    """D2：一次运行只允许创建一个 ClientSession，且必须被关闭。"""
    created: List[aiohttp.ClientSession] = []
    real_session = aiohttp.ClientSession

    def _tracking_factory(*args: Any, **kwargs: Any) -> aiohttp.ClientSession:
        session = real_session(*args, **kwargs)
        created.append(session)
        return session

    monkeypatch.setattr(aiohttp, "ClientSession", _tracking_factory)
    settings = make_settings(mini_repo)
    # 放行 fixture 主机：否则所有源在策略阶段就被拒，session 计数变成空转的 1
    report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )

    assert len(report.succeeded) == 2
    assert report.total == 2
    assert len(created) == 1, "一次运行创建了 %d 个 session" % len(created)
    assert created[0].closed is True, "session 未被关闭（资源泄漏）"


def test_direct_fetch_succeeds_against_local_server(
    mini_repo: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    """D1+D2 组合：direct 抓取必须真的能跑通（历史实现根本不可达）。"""
    settings = make_settings(mini_repo)

    async def _fetch() -> Any:
        async with aiohttp.ClientSession() as session:
            fetcher = DirectFetcher(settings=settings, session=session)
            fetcher.attach_target_security(url_policy=local_url_policy)
            return await fetcher.fetch(feed_server.url("valid.xml"))

    result = asyncio.run(_fetch())
    assert result.is_success is True
    assert result.status.value == "ok"
    assert "Entry One" in (result.content or "")


def test_direct_fetch_reports_http_error(
    mini_repo: Path, feed_server: FixtureServer, local_url_policy: UrlPolicy
) -> None:
    settings = make_settings(mini_repo)

    async def _fetch() -> Any:
        async with aiohttp.ClientSession() as session:
            fetcher = DirectFetcher(settings=settings, session=session)
            fetcher.attach_target_security(url_policy=local_url_policy)
            return await fetcher.fetch(feed_server.url("missing.xml"))

    result = asyncio.run(_fetch())
    assert result.is_success is False
    assert result.status.value == "http_error"
    assert result.http_status == 404
    assert "http_status=404" in result.detail


def test_all_sources_are_attempted_in_stable_order(
    mini_repo: Path, local_url_policy: UrlPolicy
) -> None:
    settings = make_settings(mini_repo)
    report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )
    folders = [outcome.folder for outcome in report.outcomes]
    assert folders == sorted(folders)


def test_fetcher_exposes_settings_for_testability(mini_repo: Path) -> None:
    """fetcher 必须把注入的 settings/session 保存在可访问属性上（便于替换与断言）。"""
    settings = make_settings(mini_repo)
    session: Any = object()
    fetcher = DirectFetcher(settings=settings, session=session)
    assert fetcher.settings is settings
    assert fetcher.session is session
