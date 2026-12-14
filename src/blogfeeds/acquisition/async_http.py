"""异步 HTTP 客户端（P1-B）。

核心保证
--------
1. **单例 session**：一个 :class:`AsyncHttpClient` 拥有**恰好一个** ``aiohttp.ClientSession``，
   由 ``async with`` 创建并保证关闭；禁止每个请求新建 session 或新事件循环。
2. **逐跳重定向校验**：禁用 aiohttp 自动重定向，手动 follow，**每一跳都重新执行
   URL 策略**（含 DNS 解析后的私有地址检查），防止重定向到内网/元数据服务。
3. **响应体大小上限**：流式读取并在超限时立即中止，区分压缩前后（aiohttp 已解压，
   因此这里限制的是**解压后**字节数）。
4. **错误分类**：把 aiohttp 的各类异常映射为 :class:`FetchStatus`，不吞异常。
5. **条件请求**：支持 ``If-None-Match`` / ``If-Modified-Since``，304 作为成功返回。

边界条件
--------
* ``max_redirects=0`` 表示不跟随重定向（3xx 直接按 HTTP_ERROR 处理）。
* 重定向缺少 ``Location`` 头 -> ``http_error``。
* 只允许 http/https 跳转（策略层保证）。
* ``allow_private_networks`` 仅由测试显式开启。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

import aiohttp

from ..domain.config import Settings
from ..domain.models import FetchStatus
from ..domain.url_policy import UrlPolicy, UrlPolicyError, UrlTarget
from ..runtime.logging import get_logger

logger = get_logger("http")

#: 重定向状态码
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

#: 读取响应的分块大小
_CHUNK = 64 * 1024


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
    """拥有单一 aiohttp session 的异步 HTTP 客户端。

    Args:
        settings: 全局配置（超时、UA）。
        policy: URL 安全策略（逐跳校验）。
        max_bytes: 单响应体上限（解压后字节数）。
        max_redirects: 最大重定向跳数。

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
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.http_timeout
        )
        self._session = session
        self._owns_session = session is None

    async def __aenter__(self) -> AsyncHttpClient:
        if self._session is None:
            timeout = aiohttp.ClientTimeout(
                total=self.timeout_seconds, connect=self.timeout_seconds
            )
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"User-Agent": self.settings.user_agent},
                trust_env=False,  # 不隐式读取环境代理；代理必须显式配置
                cookie_jar=aiohttp.DummyCookieJar(),  # 不跨请求保存 cookie
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """关闭自有 session（多次调用安全）。"""
        if self._session is not None and self._owns_session and not self._session.closed:
            await self._session.close()

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None:  # pragma: no cover - 由 __aenter__ 保证
            raise RuntimeError("AsyncHttpClient 必须在 async with 上下文中使用")
        return self._session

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
            :class:`HttpResponse`。**永不抛异常**（除 ``asyncio.CancelledError``）。
        """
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
                    # 必须用异步版：同步 DNS 会阻塞事件循环，且无法被整轮预算取消
                    await self.policy.check_async(current)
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
