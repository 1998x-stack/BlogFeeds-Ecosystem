"""异步 HTTP 客户端（P1-B）。

核心保证
--------
1. **连接钉在已校验地址上**（G36）：每一跳先用 :meth:`UrlPolicy.resolve_and_validate`
   拿到"允许拨号的全部地址"，再把它 :meth:`PinnedResolver.pin` 进客户端的钉住表；
   连接器的 resolver 就是那张表（``use_dns_cache=False``，每次连接都重新取），
   因此"校验的地址"与"实际连的地址"不会脱钩（DNS rebinding）。
   钉住表是 **session 级**配置（resolver 属于 connector，connector 属于 session），
   所以同一个 session 可以跨跳/跨请求复用，一次运行仍然只创建一个 session。
2. **逐跳重定向校验**：禁用 aiohttp 自动重定向，手动 follow，**每一跳都重新解析 + 重新校验**
   （含 DNS 解析后的私有地址检查），并**重新钉住**到当跳的新地址集合。
3. **TLS 始终校验**：只换"解析"这一步，SNI 与证书主机名校验仍然针对**主机名**
   （见 :func:`default_ssl_context`）；任何情况下不出现 ``ssl=False``。
4. **响应体大小上限**：流式读取并在超限时立即中止，区分压缩前后（aiohttp 已解压，
   因此这里限制的是**解压后**字节数）。
5. **错误分类**：把 aiohttp 的各类异常映射为 :class:`FetchStatus`，不吞异常。
6. **条件请求**：支持 ``If-None-Match`` / ``If-Modified-Since``，304 作为成功返回。
7. **入库路径 DIRECT only**（G38）：``settings.http_proxy`` 非空即抛
   :class:`ProxyNotSupportedError`，绝不静默直连，也不把代理转发给 aiohttp（远端代理自己
   解析目标，会把上面的地址钉住整个作废）。

边界条件
--------
* ``max_redirects=0`` 表示不跟随重定向（3xx 直接按 HTTP_ERROR 处理）。
* 重定向缺少 ``Location`` 头 -> ``http_error``。
* 只允许 http/https 跳转（策略层保证）。
* ``allow_private_networks`` 仅由测试显式开启。

关于注入 ``session``
--------------------
``AsyncHttpClient(..., session=..., pinned_resolver=...)`` 用于"一次运行只允许一个
session"的调用方（legacy Markdown 链由 ``legacy_pipeline/core.py`` 建 session 并传给
fetcher）。钉住是否生效取决于**外部 session 的 connector**：它必须由
:func:`build_pinned_connector` 用**同一个** ``pinned_resolver`` 实例构造，否则
``pin()`` 写进的那张表不对应任何连接器，钉住就是空转（抓取仍然逐跳校验+不自动跟随，
只是退回"校验后再按名字连接"）。生产构造点（``acquisition/service.py``）不传 session。
"""

from __future__ import annotations

import asyncio
import ssl
import time
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

import aiohttp

from ..domain.config import Settings
from ..domain.errors import ProxyNotSupportedError
from ..domain.models import FetchStatus
from ..domain.url_policy import UrlPolicy, UrlPolicyError, UrlTarget
from ..runtime.logging import get_logger
from .pinned_resolver import PinnedResolver

logger = get_logger("http")

#: 重定向状态码
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

#: 读取响应的分块大小
_CHUNK = 64 * 1024


def default_ssl_context() -> ssl.SSLContext:
    """默认 TLS 上下文：**保持**系统 CA 校验与主机名校验。

    地址被钉在 IP 上，但 aiohttp 仍用请求的**主机名**发 SNI、用主机名校验证书
    （resolver 只负责"主机名 -> 地址"）。因此连接 IP 不需要也不允许关校验：
    ``ssl=False`` 或 ``CERT_NONE`` 会把本次修复换成另一种洞。
    """
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def build_pinned_connector(
    resolver: PinnedResolver,
    ssl_context: Optional[ssl.SSLContext] = None,
) -> aiohttp.TCPConnector:
    """构造"只认钉住表里地址"的连接器（session 级配置）。

    三个非默认项各有理由：

    * ``resolver``: 连接器的唯一解析入口，未登记的 host 直接失败（不回退系统解析）；
    * ``use_dns_cache=False``: aiohttp 默认按 ``(host, port)`` 缓存解析结果，缓存会让
      "每跳重新钉住"失效（第二次请求仍用第一次的地址）；
    * ``force_close=True``: 不复用连接——复用的连接是按**上一次**校验的地址建立的。

    Args:
        resolver: 钉住表（通常是整轮运行共享的同一个实例，每跳由 :meth:`PinnedResolver.pin` 更新）。
        ssl_context: TLS 上下文（默认 :func:`default_ssl_context`，即完整校验）。
    """
    return aiohttp.TCPConnector(
        resolver=resolver,
        ssl=ssl_context if ssl_context is not None else default_ssl_context(),
        force_close=True,
        use_dns_cache=False,
        limit=0,
    )


def build_pinned_session(
    settings: Settings,
    resolver: PinnedResolver,
    timeout_seconds: Optional[float] = None,
) -> aiohttp.ClientSession:
    """用钉住连接器建一个 session（供"自己管理 session 生命周期"的调用方用）。

    Args:
        settings: 全局配置（UA、超时）。
        resolver: 钉住表；必须与后续 :class:`AsyncHttpClient` 拿到的是**同一个**实例。
        timeout_seconds: 覆盖 ``settings.http_timeout``。
    """
    timeout = timeout_seconds if timeout_seconds is not None else settings.http_timeout
    return aiohttp.ClientSession(
        connector=build_pinned_connector(resolver),
        timeout=aiohttp.ClientTimeout(total=timeout, connect=timeout),
        headers={"User-Agent": settings.user_agent},
        trust_env=False,  # 不隐式读取环境代理（G38：代理显式不支持）
        cookie_jar=aiohttp.DummyCookieJar(),  # 不跨请求保存 cookie
    )


@dataclass(frozen=True)
class HttpResponse:
    """一次 HTTP 交互的原始结果（不含业务判定）。"""

    requested_url: str
    final_url: str
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    elapsed_ms: int = 0
    redirect_hops: int = 0
    #: 传输层失败时的分类；为空表示"拿到了 HTTP 响应"
    failure: Optional[FetchStatus] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    retry_after_seconds: Optional[float] = None

    @property
    def ok_status(self) -> bool:
        return self.failure is None

    @property
    def content_type(self) -> str:
        return (self.headers.get("content-type") or "").split(";")[0].strip().lower()

    @property
    def etag(self) -> Optional[str]:
        return self.headers.get("etag")

    @property
    def last_modified(self) -> Optional[str]:
        return self.headers.get("last-modified")


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """解析 ``Retry-After``（秒数形式；HTTP-date 形式返回 None 交给退避逻辑）。"""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


class AsyncHttpClient:
    """只用**一个** aiohttp session 的异步 HTTP 客户端。

    Args:
        settings: 全局配置（超时、UA）。
        policy: URL 安全策略（逐跳校验）。
        max_bytes: 单响应体上限（解压后字节数）。
        max_redirects: 最大重定向跳数。
        session: 外部 session（仅"一次运行一个 session"的调用方）；见模块级说明。
        timeout_seconds: 覆盖 ``settings.http_timeout``。
        pinned_resolver: 与外部 session 的连接器同源的钉住表；
            不传则自建一个（只有自有 session 时才会被连接器使用）。

    Example:
        >>> async def demo():                      # doctest: +SKIP
        ...     async with AsyncHttpClient(settings, UrlPolicy()) as client:
        ...         return await client.get("https://example.com/feed.xml")
    """

    def __init__(  # noqa: PLR0917 - 构造器以关键字参数调用为主
        self,
        settings: Settings,
        policy: UrlPolicy,
        max_bytes: int = 5 * 1024 * 1024,
        max_redirects: int = 5,
        session: Optional[aiohttp.ClientSession] = None,
        timeout_seconds: Optional[float] = None,
        pinned_resolver: Optional[PinnedResolver] = None,
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.http_timeout
        )
        #: 钉住表：可跨跳/跨请求更新，所以钉住不需要重塑 session
        self.pinned_resolver = pinned_resolver if pinned_resolver is not None else PinnedResolver()
        #: 外部 session（生产路径为 ``None``：自己建一个，并在 ``aclose`` 里关）
        self._session = session
        self._owns_session = False

    async def __aenter__(self) -> AsyncHttpClient:
        self._ensure_direct_only()
        if self._session is None:
            self._session = build_pinned_session(
                self.settings, self.pinned_resolver, self.timeout_seconds
            )
            self._owns_session = True
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """关闭**自有** session（外部注入的由调用方负责）；多次调用安全。"""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()

    @property
    def session(self) -> aiohttp.ClientSession:
        """当前 session（必须在 ``async with`` 上下文中取）。

        Raises:
            RuntimeError: 尚未进入上下文，因而既没有注入 session 也没有自建。
        """
        if self._session is None:  # pragma: no cover - 由 __aenter__ 保证
            raise RuntimeError("AsyncHttpClient 必须在 async with 上下文中使用")
        return self._session

    def _ensure_direct_only(self) -> None:
        """G38：入库路径 DIRECT only —— 配了代理就显式报错，而不是静默直连。

        远端代理**自己**解析目标主机，``UrlPolicy`` 校验过的地址不再是实际连接的地址，
        接上代理等于把 G36 的修复作废。因此这里既不吞掉配置，也不把它转发给 aiohttp。
        """
        proxy = self.settings.http_proxy
        if not proxy:
            return
        raise ProxyNotSupportedError(
            "入库路径不支持 HTTP 代理：BLOG_FEEDS_HTTP_PROXY=%s 会使 DNS 地址策略失效"
            "（远端代理解析目标，校验过的地址不再是实际连接的地址）。"
            "请清空该变量后直连；确需代理排障请改用 legacy 链路 "
            "`--chain proxy_curl`（它无法钉住地址，只用于手工排障）。" % proxy
        )

    async def get(  # noqa: PLR0911,PLR0912 - 传输层错误分类天然多分支
        self,
        url: str,
        *,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
    ) -> HttpResponse:
        """发起一次 GET（含手动重定向与逐跳策略校验）。

        Args:
            url: 初始 URL。
            etag: 条件请求的 ``If-None-Match``。
            last_modified: 条件请求的 ``If-Modified-Since``。

        Returns:
            :class:`HttpResponse`。**永不抛异常**（除 ``asyncio.CancelledError``，以及
            ``http_proxy`` 非空时的 :class:`ProxyNotSupportedError`——那是配置错误，
            必须在第一次请求前就让使用者知道）。
        """
        self._ensure_direct_only()
        started = time.monotonic()
        headers: Dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        current = url
        hops = 0
        try:
            while True:
                try:
                    # 必须用异步版：同步 DNS 会阻塞事件循环，且无法被整轮预算取消。
                    # 返回值是**契约**：连接只能落在它给出的地址里（G36）。
                    resolved = await self.policy.resolve_and_validate(current)
                except UrlPolicyError as exc:
                    return self._failure(
                        url,
                        current,
                        started,
                        FetchStatus.POLICY_BLOCKED,
                        exc.reason,
                        str(exc),
                        hops,
                    )
                except OSError as exc:  # DNS 失败
                    return self._failure(
                        url,
                        current,
                        started,
                        FetchStatus.NETWORK_ERROR,
                        "dns_error",
                        str(exc),
                        hops,
                    )

                # 把当跳的校验结果写进 session 级钉住表：连接器的下一次解析只能拿到它
                self.pinned_resolver.pin(resolved.host, resolved.addresses)

                async with self.session.get(
                    current, headers=headers, allow_redirects=False
                ) as response:
                    if response.status in _REDIRECT_CODES:
                        location = response.headers.get("Location")
                        if not location:
                            return self._failure(
                                url,
                                current,
                                started,
                                FetchStatus.HTTP_ERROR,
                                "redirect_without_location",
                                "缺少 Location 头",
                                hops,
                            )
                        hops += 1
                        if hops > self.max_redirects:
                            return self._failure(
                                url,
                                current,
                                started,
                                FetchStatus.HTTP_ERROR,
                                "too_many_redirects",
                                "超过 %d 跳" % self.max_redirects,
                                hops,
                            )
                        current = _resolve_location(current, location)
                        logger.debug(
                            "http.redirect",
                            extra={"from": current, "hop": hops, "target": location},
                        )
                        continue

                    body, truncated = await self._read_body(response)
                    if truncated:
                        return self._failure(
                            url,
                            current,
                            started,
                            FetchStatus.POLICY_BLOCKED,
                            "response_too_large",
                            "超过 %d 字节" % self.max_bytes,
                            hops,
                            status_code=response.status,
                        )
                    return HttpResponse(
                        requested_url=url,
                        final_url=current,
                        status=response.status,
                        body=body,
                        # 统一小写键：不同服务器对 Etag/ETag 的大小写不一致
                        headers={k.lower(): v for k, v in response.headers.items()},
                        elapsed_ms=_elapsed_ms(started),
                        redirect_hops=hops,
                        retry_after_seconds=_parse_retry_after(response.headers.get("Retry-After")),
                    )
        except asyncio.CancelledError:
            raise
        except aiohttp.ClientSSLError as exc:
            return self._failure(
                url, current, started, FetchStatus.TLS_ERROR, "tls_error", str(exc), hops
            )
        except asyncio.TimeoutError:
            return self._failure(
                url,
                current,
                started,
                FetchStatus.TIMEOUT,
                "timeout",
                "超过 %.1fs" % self.settings.http_timeout,
                hops,
            )
        except aiohttp.ClientPayloadError as exc:
            # 连接中断 / 响应体截断
            return self._failure(
                url, current, started, FetchStatus.NETWORK_ERROR, "payload_error", str(exc), hops
            )
        except aiohttp.ClientError as exc:
            return self._failure(
                url,
                current,
                started,
                FetchStatus.NETWORK_ERROR,
                type(exc).__name__,
                str(exc),
                hops,
            )

    async def _read_body(self, response: aiohttp.ClientResponse) -> Tuple[bytes, bool]:
        """流式读取，超过 ``max_bytes`` 立即中止。"""
        chunks: List[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(_CHUNK):
            total += len(chunk)
            if total > self.max_bytes:
                return b"".join(chunks), True
            chunks.append(chunk)
        return b"".join(chunks), False

    def _failure(  # noqa: PLR0917 - 内部构造器，全部关键字调用
        self,
        requested: str,
        final: str,
        started: float,
        failure: FetchStatus,
        code: str,
        message: str,
        hops: int,
        status_code: Optional[int] = None,
    ) -> HttpResponse:
        return HttpResponse(
            requested_url=requested,
            final_url=final,
            status=status_code or 0,
            elapsed_ms=_elapsed_ms(started),
            redirect_hops=hops,
            failure=failure,
            error_code=code,
            error_message=message,
        )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _resolve_location(current: str, location: str) -> str:
    """把 ``Location`` 解析为绝对 URL（相对跳转也支持）。"""
    from urllib.parse import urljoin

    return urljoin(current, location)


def target_of(policy: UrlPolicy, url: str) -> Optional[UrlTarget]:
    """辅助函数：静态解析 URL（供测试与诊断）。"""
    try:
        return policy.check_static(url)
    except UrlPolicyError:
        return None
