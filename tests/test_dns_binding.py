"""G36 + G38：DNS 校验与实际连接绑定（DNS rebinding）。

断言口径
--------
**证据是"连接实际落在了哪个地址"**：fixture server 的 :meth:`AcqServer.hits` /
:meth:`AcqServer.last_host_header`（同一个端口在两个回环地址上各起一个实例），
以及"策略被要求解析了哪些主机"。**"策略函数被调用过"不算证据**——校验过却不使用
解析结果，正是本缺陷。

全部使用本机 fixture server（``127.0.0.1`` / ``::1`` 与本地自签 HTTPS），不触网。
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import shutil
import socket
import ssl
import subprocess
import threading
from pathlib import Path
from typing import Any, Iterator, List, Sequence, Tuple

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition import async_http, curl_transport
from blogfeeds.acquisition.async_http import (
    AsyncHttpClient,
    HttpResponse,
    build_pinned_connector,
    default_ssl_context,
)
from blogfeeds.acquisition.fetchers.direct import DirectFetcher
from blogfeeds.acquisition.fetchers.proxy_curl import ProxyCurlFetcher
from blogfeeds.acquisition.pinned_resolver import PinnedResolver
from blogfeeds.domain.config import Settings
from blogfeeds.domain.errors import EXIT_CONFIG, ProxyNotSupportedError
from blogfeeds.domain.models import FetchStatus
from blogfeeds.domain.url_policy import UrlPolicy
from conftest import REPO_ROOT, make_settings


@pytest.fixture()
def acq_server() -> Iterator[AcqServer]:
    with AcqServer() as server:
        yield server


def settings_for(tmp_path: Path, **env: str) -> Settings:
    """测试配置：默认清空宿主环境，并把超时压短（失败要快速返回）。"""
    environ = {"BLOG_FEEDS_BASE_DIR": str(tmp_path), "BLOG_FEEDS_HTTP_TIMEOUT": "0.5"}
    environ.update(env)
    return Settings.from_env(environ=environ)


def client_for(tmp_path: Path, policy: UrlPolicy) -> AsyncHttpClient:
    return AsyncHttpClient(settings_for(tmp_path), policy)


async def _get(client: AsyncHttpClient, url: str) -> HttpResponse:
    async with client:
        return await client.get(url)


def _get_sync(client: AsyncHttpClient, url: str) -> HttpResponse:
    return asyncio.run(_get(client, url))


# ─────────────────── 一、已校验的地址就是实际连接的地址 ───────────────────


def test_connection_uses_the_validated_address(tmp_path: Path, acq_server: AcqServer) -> None:
    """校验拿到的 ``127.0.0.1`` 就是连接实际落到的地址，且 ``Host`` 仍是主机名。"""
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return ("127.0.0.1",)

    policy = UrlPolicy(resolver=_resolver, allow_private_networks=True)

    response = _get_sync(
        client_for(tmp_path, policy), "http://pinned.test:%d/echo-host" % acq_server.port
    )

    assert response.status == 200
    assert acq_server.hits() == 1
    # Host 头保持主机名（不是 IP）：TLS 的 SNI/证书校验走的就是这个值
    assert acq_server.last_host_header() == "pinned.test:%d" % acq_server.port
    # 策略只被要求解析一次：连接器没有第二次解析
    assert lookups == ["pinned.test"]


def test_rebinding_answer_is_never_dialled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """rebinding 复现：校验时是 ``::1``，第二次解析改答 ``127.0.0.1``。

    两个 fixture server 监听**同一端口**的两个回环地址，"连接落在哪个地址"由"哪个
    实例收到了请求"直接回答。修复前实测 ``(validated, rebound) == (0, 1)``——请求被
    送到第二次解析的答案上；修复后必须是 ``(1, 0)``。
    """
    validated = AcqServer(host="::1")
    rebound = AcqServer(host="127.0.0.1", port=validated.port)
    lookups: List[str] = []

    def _policy_resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return ("::1",)

    real_getaddrinfo = socket.getaddrinfo

    def _rebinding_getaddrinfo(host: str, *args: Any, **kwargs: Any) -> Any:
        if host == "rebind.test":
            return real_getaddrinfo("127.0.0.1", *args, **kwargs)
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _rebinding_getaddrinfo)
    policy = UrlPolicy(resolver=_policy_resolver, allow_private_networks=True)

    with validated, rebound:
        response = _get_sync(
            client_for(tmp_path, policy), "http://rebind.test:%d/echo-host" % validated.port
        )
        validated_hits, rebound_hits = validated.hits(), rebound.hits()

    assert (validated_hits, rebound_hits) == (1, 0), "连接落到了第二次解析的答案"
    assert response.status == 200
    assert lookups == ["rebind.test"]


def test_second_request_uses_the_newly_validated_address(tmp_path: Path) -> None:
    """同一客户端连续两次请求：第二次必须按**新校验**的地址连接，不得复用上一跳的钉住结果。"""
    first = AcqServer(host="::1")
    second = AcqServer(host="127.0.0.1", port=first.port)
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return ("::1",) if len(lookups) == 1 else ("127.0.0.1",)

    policy = UrlPolicy(resolver=_resolver, allow_private_networks=True)
    url = "http://cache.test:%d/echo-host" % first.port

    async def _two_requests() -> Tuple[HttpResponse, HttpResponse]:
        client = client_for(tmp_path, policy)
        async with client:
            return await client.get(url), await client.get(url)

    with first, second:
        first_response, second_response = asyncio.run(_two_requests())
        hits = (first.hits(), second.hits())

    assert first_response.status == 200 and second_response.status == 200
    assert hits == (1, 1)
    assert lookups == ["cache.test", "cache.test"]


# ─────────────────── 二、不可访问网段一律拒绝 ───────────────────


@pytest.mark.parametrize(
    "answer",
    [
        ("127.0.0.1",),  # 回环
        ("10.1.2.3",),  # 私有
        ("192.168.1.1",),  # 私有
        ("169.254.169.254",),  # 链路本地 / 云元数据
        ("::1",),  # IPv6 回环
        ("fe80::1",),  # IPv6 链路本地
        ("::ffff:127.0.0.1",),  # IPv4-mapped 回环
        ("::ffff:10.0.0.1",),  # IPv4-mapped 私有
        ("2606:4700:4700::1111", "10.0.0.1"),  # 多条 A/AAAA 中混入一条私有
    ],
)
def test_non_public_answers_are_blocked_before_connecting(
    tmp_path: Path, acq_server: AcqServer, answer: Tuple[str, ...]
) -> None:
    """解析结果里只要有一条不可访问地址，整次抓取就被拒（不"挑一个能连的"）。"""
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return answer

    response = _get_sync(
        client_for(tmp_path, UrlPolicy(resolver=_resolver)),
        "http://evil.test:%d/echo-host" % acq_server.port,
    )

    assert response.failure is FetchStatus.POLICY_BLOCKED
    assert response.error_code == "private_address"
    assert lookups == ["evil.test"]
    assert acq_server.hits() == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://metadata/latest/metadata",
    ],
)
def test_cloud_metadata_targets_are_blocked(tmp_path: Path, url: str) -> None:
    """元数据服务在静态检查阶段就拒绝（连解析都不做）。"""
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return ()

    response = _get_sync(client_for(tmp_path, UrlPolicy(resolver=_resolver)), url)

    assert response.failure is FetchStatus.POLICY_BLOCKED
    assert response.error_code == "cloud_metadata_host"
    assert lookups == []


def test_resolution_failure_is_a_classified_error(tmp_path: Path) -> None:
    """解析失败必须变成 ``NETWORK_ERROR``/``dns_error``，不能让异常穿透 ``get()``。"""

    def _resolver(host: str) -> Sequence[str]:
        raise socket.gaierror(socket.EAI_NONAME, "nxdomain")

    response = _get_sync(
        client_for(tmp_path, UrlPolicy(resolver=_resolver)), "http://nxdomain.test/feed.xml"
    )

    assert response.failure is FetchStatus.NETWORK_ERROR
    assert response.error_code == "dns_error"
    assert response.status == 0


# ─────────────────── 三、重定向每一跳都重新校验 + 重新钉住 ───────────────────


def test_redirect_hop_is_revalidated(tmp_path: Path, acq_server: AcqServer) -> None:
    """同主机重定向：两跳各自解析一次（不能只校验首跳）。"""
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return ("127.0.0.1",)

    response = _get_sync(
        client_for(tmp_path, UrlPolicy(resolver=_resolver, allow_private_networks=True)),
        acq_server.url("/redirect"),
    )

    assert response.status == 200 and response.redirect_hops == 1
    assert lookups == ["127.0.0.1", "127.0.0.1"]
    assert acq_server.hits() == 2


def test_redirect_across_hosts_is_revalidated_and_rebound(tmp_path: Path) -> None:
    """跨主机重定向：新主机重新解析 + 重新校验，连接落在**新主机**的已校验地址。"""
    first = AcqServer()
    second = AcqServer(host="::1")
    lookups: List[str] = []

    def _resolver(host: str) -> Sequence[str]:
        lookups.append(host)
        return {"start.test": ("127.0.0.1",), "cross.test": ("::1",)}[host]

    target = "http://cross.test:%d/echo-host" % second.port
    start = "http://start.test:%d/redirect-to?to=%s" % (first.port, target)

    with first, second:
        response = _get_sync(
            client_for(tmp_path, UrlPolicy(resolver=_resolver, allow_private_networks=True)), start
        )
        hits = (first.hits(), second.hits())

    assert response.status == 200 and response.redirect_hops == 1
    assert hits == (1, 1)
    assert second.last_host_header() == "cross.test:%d" % second.port
    assert lookups == ["start.test", "cross.test"]


def test_redirect_to_private_address_is_blocked(tmp_path: Path, acq_server: AcqServer) -> None:
    """``Location`` 指向私有地址：第二跳必须被拒，且不会真的发出去。"""
    # 只精确放行 fixture 主机（不用 allow_private_networks）：第二跳的 10.0.0.1 仍被拒
    policy = UrlPolicy(resolver=lambda _host: ("127.0.0.1",), allowed_hosts=["127.0.0.1"])

    response = _get_sync(client_for(tmp_path, policy), acq_server.url("/redirect-private"))

    assert response.failure is FetchStatus.POLICY_BLOCKED
    assert response.error_code == "private_address"
    assert response.redirect_hops == 1
    assert acq_server.hits() == 1


# ─────────────────── 四、钉住解析器本身（失败即关闭） ───────────────────


def test_pinned_resolver_refuses_unregistered_hosts() -> None:
    """未登记的 host 一律失败：绝不回退到系统解析（回退就等于把校验作废）。"""

    async def _exercise() -> None:
        resolver = PinnedResolver({"pinned.test": ("127.0.0.1", "::1")})
        try:
            both = await resolver.resolve("pinned.test", 80, socket.AF_UNSPEC)
            assert [item["host"] for item in both] == ["127.0.0.1", "::1"]
            only_v4 = await resolver.resolve("PINNED.test", 80, socket.AF_INET)
            assert [item["host"] for item in only_v4] == ["127.0.0.1"]
            with pytest.raises(OSError):
                await resolver.resolve("fallback.test", 80)
        finally:
            await resolver.close()

    asyncio.run(_exercise())


def test_pinned_connector_keeps_tls_verification() -> None:
    """连接器只替换"解析"这一步：TLS 校验保持默认，永不 ``ssl=False``。"""
    resolver = PinnedResolver({"example.com": ("93.184.216.34",)})

    async def _inspect() -> None:
        connector = build_pinned_connector(resolver)
        try:
            context = connector._ssl
            assert isinstance(context, ssl.SSLContext)
            assert context.verify_mode is ssl.CERT_REQUIRED
            assert context.check_hostname is True
            # 钉住表就是连接器的解析入口，且不缓存解析结果（否则"每跳重新钉住"失效）
            assert connector._resolver is resolver
            assert connector._use_dns_cache is False
        finally:
            await connector.close()

    asyncio.run(_inspect())
    context = default_ssl_context()
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname is True


def test_tls_hostname_verification_applies_to_the_hostname_not_the_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真握手：证书只对 ``good.test`` 有效，钉到同一地址的 ``bad.test`` 必须 TLS 失败。

    这是"SNI 与证书校验仍以**主机名**为对象"的硬证据。证书用系统 ``openssl`` 现场签，
    缺 openssl 时跳过（不引入新依赖）。
    """
    if shutil.which("openssl") is None:  # pragma: no cover - 环境缺 openssl 时跳过
        pytest.skip("需要系统 openssl 生成自签证书")
    cert, key = _make_self_signed_cert(tmp_path, common_name="good.test")
    policy = UrlPolicy(resolver=lambda _host: ("127.0.0.1",), allow_private_networks=True)

    with _HttpsServer(cert, key) as server:
        trusted = ssl.create_default_context(cafile=str(cert))
        monkeypatch.setattr(async_http, "default_ssl_context", lambda: trusted)
        good = _get_sync(client_for(tmp_path, policy), "https://good.test:%d/ok.xml" % server.port)
        bad = _get_sync(client_for(tmp_path, policy), "https://bad.test:%d/ok.xml" % server.port)

    assert good.status == 200
    assert bad.failure is FetchStatus.TLS_ERROR
    assert server.hits == 1


# ─────────────────── 五、G38：入库路径 DIRECT only ───────────────────


def test_http_proxy_on_ingest_path_is_an_explicit_error(tmp_path: Path) -> None:
    """``BLOG_FEEDS_HTTP_PROXY`` 非空时入库路径显式报配置错误，而不是静默直连。"""
    settings = Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_HTTP_PROXY": "http://127.0.0.1:7890",
        }
    )

    async def _enter() -> None:
        async with AsyncHttpClient(settings, UrlPolicy()):
            pass

    with pytest.raises(ProxyNotSupportedError) as exc:
        asyncio.run(_enter())

    message = str(exc.value)
    assert "proxy_curl" in message  # 错误消息必须给出唯一可用的替代路径
    assert "BLOG_FEEDS_HTTP_PROXY" in message
    assert ProxyNotSupportedError.exit_code == EXIT_CONFIG == 3


def test_production_client_is_never_given_an_external_session() -> None:
    """只有测试会注入 session；生产构造点必须不传 session（否则连接层无法钉住）。"""
    source = (REPO_ROOT / "src/blogfeeds/acquisition/service.py").read_text(encoding="utf-8")
    call = source.split("AsyncHttpClient(")[1].split(")")[0]
    assert "session=" not in call


def test_ingest_path_never_uses_the_legacy_transport_stack() -> None:
    """守卫：``feed.py fetch`` 的入库路径只经 ``AsyncHttpClient``（不走 curl / fetcher 链）。"""
    for relative in (
        "src/blogfeeds/acquisition/service.py",
        "src/blogfeeds/application/fetch_service.py",
    ):
        source = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "curl_transport" not in source, relative
        assert "fetch_text" not in source, relative
        assert "fetchers.direct" not in source and "fetchers.proxy_curl" not in source, relative


# ─────────────────── 六、legacy 路径不是旁路 ───────────────────


def test_direct_fetcher_goes_through_url_policy(tmp_path: Path) -> None:
    """legacy ``direct`` 也必须先过策略：元数据地址绝不发出去。"""
    fetcher = DirectFetcher(settings=make_settings(tmp_path), session=object())

    result = asyncio.run(fetcher.fetch("http://169.254.169.254/latest/meta-data"))

    assert result.status is FetchStatus.POLICY_BLOCKED
    assert result.error_code == "cloud_metadata_host"


def test_proxy_curl_fetcher_validates_target_before_spawning_curl(tmp_path: Path) -> None:
    """legacy ``proxy_curl`` 也必须先过策略（子进程之前拒绝）。"""
    fetcher = ProxyCurlFetcher(settings=make_settings(tmp_path))

    result = asyncio.run(fetcher.fetch("http://10.0.0.5/feed.xml"))

    assert result.status is FetchStatus.POLICY_BLOCKED
    assert result.error_code == "private_address"


def test_build_command_pins_the_resolved_address_and_stops_redirects() -> None:
    """curl 侧：把已校验地址钉进 ``--resolve``，并停止自动跟随重定向。"""
    command = curl_transport.build_command(
        "https://example.com/feed.xml", None, 5.0, resolve=("example.com", 443, "203.0.113.7")
    )

    assert command[command.index("--resolve") + 1] == "example.com:443:203.0.113.7"
    assert command[command.index("--max-redirs") + 1] == "0"
    assert "-L" not in command and "--location" not in command


def test_build_command_without_pin_still_stops_redirects() -> None:
    command = curl_transport.build_command("https://example.com/feed.xml", None, 5.0)

    assert "--resolve" not in command
    assert command[command.index("--max-redirs") + 1] == "0"


def test_build_command_formats_ipv6_pins_in_brackets() -> None:
    command = curl_transport.build_command(
        "https://example.com/feed.xml", None, 5.0, resolve=("example.com", 443, "2001:db8::1")
    )

    assert command[command.index("--resolve") + 1] == "example.com:443:[2001:db8::1]"


# ─────────────────── 辅助：本地自签 HTTPS server ───────────────────


def _make_self_signed_cert(tmp_path: Path, common_name: str) -> Tuple[Path, Path]:
    """用系统 openssl 签一张只对 ``common_name`` 有效的自签证书。"""
    cert = tmp_path / ("%s-cert.pem" % common_name)
    key = tmp_path / ("%s-key.pem" % common_name)
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=%s" % common_name,
            "-addext",
            "subjectAltName=DNS:%s" % common_name,
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


class _TlsHandler(http.server.BaseHTTPRequestHandler):
    """最小 HTTPS handler：只回一条合法 RSS，并记录到达次数。"""

    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.server.hits += 1  # type: ignore[attr-defined]
        body = (
            b'<?xml version="1.0"?><rss version="2.0"><channel><title>tls</title>'
            b"<description>" + b"p" * 240 + b"</description></channel></rss>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/rss+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class _TlsServer(http.server.ThreadingHTTPServer):
    """HTTPS server：握手失败（证书不被信任 / 主机名不匹配）不是测试错误，不刷 traceback。"""

    daemon_threads = True
    hits: int = 0

    def handle_error(self, request: Any, client_address: Any) -> None:
        with contextlib.suppress(Exception):
            super().handle_error(request, client_address)


class _HttpsServer:
    """线程内的 HTTPS server（自签证书，随机端口）。"""

    def __init__(self, cert: Path, key: Path) -> None:
        self._server = _TlsServer(("127.0.0.1", 0), _TlsHandler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def hits(self) -> int:
        return self._server.hits

    def __enter__(self) -> _HttpsServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
