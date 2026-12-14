"""URL 安全策略（SSRF 防护、scheme 白名单、凭据剥离）。

适用对象
--------
* Feed URL（信源注册表校验）
* HTTP 重定向的每一跳
* OPML 导入
* 后续的文章 URL

设计原则
--------
1. **默认拒绝私有网络**：Loopback / 私有网段 / Link-local / 云元数据地址一律拒绝。
2. **静态检查 + 解析检查分离**：
   * :meth:`UrlPolicy.check_static` 只看字符串（scheme/凭据/端口/长度），无 I/O，可用于导入校验；
   * :meth:`UrlPolicy.check_host` 需要 DNS 解析结果，由调用方（HTTP 层）在**连接前**调用，
     并且**每一跳重定向都要重新调用**；
   * 请求路径必须用**异步版** :meth:`UrlPolicy.resolve_and_validate`（等价于
     :meth:`UrlPolicy.check_async`）：``socket.getaddrinfo`` 是阻塞调用，在事件循环里跑会卡住
     所有并发信源、也无法被整轮预算取消（P1 复审缺陷 I5）。配置/OPML 校验继续用同步版本；
   * **解析结果不能只用来判真假**：:meth:`UrlPolicy.resolve_and_validate` 返回
     :class:`ResolvedTarget`，把"已通过校验的地址集合"变成契约。调用方**只能**连到这些地址上
     ——否则会出现"校验时解析一次、连接时又解析一次"的 TOCTOU（DNS rebinding，G36）。
3. **测试专用放行是显式参数**，默认值永远是"拒绝"：只有代码内显式构造
   ``allow_private_networks=True``（或 ``allowed_hosts=...`` 精确放行单个主机），
   以及 CLI 的双重开关（``--allow-private-networks`` **且** ``BLOG_FEEDS_ENV=test``，
   见 docs/SECURITY.md §4b）才会放行。不存在"配置一下就全局削弱"的单点开关。

边界条件
--------
* 只接受 ``http`` / ``https``；拒绝 ``file:``、``ftp:``、``data:``、``gopher:`` 等。
* 拒绝 URL 内嵌用户名/密码（避免凭据被自动转发）。
* 拒绝超长 URL（默认 2048 字符），避免日志与头注入问题。
* IPv4 与 IPv6 同等对待；拒绝 IPv4-mapped 的私有地址（::ffff:127.0.0.1）。
* 解析失败（DNS 错误）视为策略检查失败，交由上层归类为 ``NETWORK_ERROR``。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Sequence, Tuple
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = ("http", "https")

#: 云厂商元数据服务地址（link-local 已覆盖大部分，这里显式列出便于阅读与测试）
CLOUD_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",  # AWS / GCP / Azure / OpenStack
        "metadata.google.internal",
        "metadata",
        "instance-data",
    }
)


class UrlPolicyError(ValueError):
    """URL 被安全策略拒绝。

    Attributes:
        reason: 机器可读原因码（用于日志与测试断言），例如 ``private_address``。
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__("%s%s" % (reason, (": " + detail) if detail else ""))


@dataclass(frozen=True)
class UrlTarget:
    """静态检查后的 URL 组成（不可变）。"""

    url: str
    scheme: str
    host: str
    port: Optional[int]
    path: str
    query: str

    @property
    def host_port(self) -> str:
        return self.host if self.port is None else "%s:%d" % (self.host, self.port)


@dataclass(frozen=True)
class ResolvedTarget:
    """静态检查 + 解析检查之后的目标：连接**只能**落在 ``addresses`` 里。

    这是 G36 的契约：策略返回它，连接层就必须照着它连——把 hostname 再交给
    系统解析一次，等于让"校验的地址"和"实际连的地址"重新脱钩。

    Attributes:
        target: :meth:`UrlPolicy.check_static` 的结果（含原始 URL/主机名/端口）。
        addresses: 已通过网段校验的 IP 字符串（**全部**可用，连接只能选其中之一）。
    """

    target: UrlTarget
    addresses: Tuple[str, ...]

    @property
    def url(self) -> str:
        return self.target.url

    @property
    def host(self) -> str:
        """URL 里的主机名（TLS 的 SNI 与证书校验对象必须是它，不能换成 IP）。"""
        return self.target.host

    @property
    def port(self) -> Optional[int]:
        return self.target.port

    @property
    def connect_port(self) -> int:
        """实际连接用的端口（URL 未写端口时按 scheme 取默认值）。"""
        if self.target.port is not None:
            return self.target.port
        return 443 if self.target.scheme == "https" else 80


#: DNS 解析函数签名：host -> IP 字符串序列。测试可注入。
Resolver = Callable[[str], Sequence[str]]


def default_resolver(host: str) -> Sequence[str]:
    """用系统解析器解析 host，返回全部 A/AAAA 地址。

    Raises:
        OSError: 解析失败（上层归类为网络错误）。
    """
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    addresses = {str(info[4][0]) for info in infos}
    return tuple(sorted(addresses))


def _looks_like_ip(value: str) -> bool:
    """判断字符串是否为 IP 字面量（v4 或 v6）。"""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def is_public_ip(value: str) -> bool:
    """判断一个 IP 字面量是否属于"可以安全抓取"的公网地址。

    拒绝：私有、回环、链路本地、多播、保留、未指定、以及 IPv4-mapped 的私有地址。
    """
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return is_public_ip(str(address.ipv4_mapped))
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


class UrlPolicy:
    """URL 安全策略。

    Args:
        allow_private_networks: **仅用于测试**。为 True 时放行私有网段，
            以便访问本地可控 HTTP server。生产代码不得暴露此开关。
        max_url_length: URL 字符长度上限。

    Example:
        >>> policy = UrlPolicy()
        >>> policy.check_static("https://example.com/feed.xml").host
        'example.com'
        >>> policy.check_static("file:///etc/passwd")
        Traceback (most recent call last):
        ...
        blogfeeds.domain.url_policy.UrlPolicyError: scheme_not_allowed: file
    """

    def __init__(
        self,
        allow_private_networks: bool = False,
        max_url_length: int = 2048,
        resolver: Optional[Resolver] = None,
        allowed_hosts: Iterable[str] = (),
    ) -> None:
        self.allow_private_networks = allow_private_networks
        self.max_url_length = max_url_length
        self._resolver = resolver or default_resolver
        #: 精确放行的主机名集合（测试 fixture 用）。**只放行这些主机**，
        #: 其余主机仍走完整生产策略——这比"整体放行私有网段"安全得多。
        self.allowed_hosts = frozenset(h.strip().lower() for h in allowed_hosts)

    def _host_is_allowed(self, host: str) -> bool:
        return host.strip("[]").lower() in self.allowed_hosts

    # ── 静态检查（无 I/O）────────────────────────────────────
    def check_static(self, url: str) -> UrlTarget:
        """只基于 URL 字符串做检查。

        Raises:
            UrlPolicyError: scheme 非 http/https、含凭据、无主机、端口非法、URL 过长。
        """
        if not url or not url.strip():
            raise UrlPolicyError("empty_url")
        text = url.strip()
        if len(text) > self.max_url_length:
            raise UrlPolicyError("url_too_long", "%d > %d" % (len(text), self.max_url_length))

        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise UrlPolicyError("scheme_not_allowed", scheme or "<missing>")
        if parts.username or parts.password:
            # 禁止"URL 内嵌凭据"：它会被 HTTP 客户端自动发出去，且会进入日志
            raise UrlPolicyError("credentials_in_url")
        host = (parts.hostname or "").strip().lower()
        if not host:
            raise UrlPolicyError("missing_host")
        if host in CLOUD_METADATA_HOSTS:
            raise UrlPolicyError("cloud_metadata_host", host)
        # IP 字面量不需要 DNS 即可判定，因此在静态阶段就拒绝私有/回环地址，
        # 这样 OPML 导入、配置校验也不会漏过 http://10.0.0.5/feed 之类。
        literal = host.strip("[]")
        if (
            not self.allow_private_networks
            and not self._host_is_allowed(host)
            and _looks_like_ip(literal)
            and not is_public_ip(literal)
        ):
            raise UrlPolicyError("private_address", literal)
        try:
            port = parts.port
        except ValueError:
            # `urlsplit(...).port` 在端口越界（如 `:99999`）或非数字时抛的是 ValueError。
            # 它是 ValueError 而**不是** UrlPolicyError/OSError，直接让它逃出去会穿透
            # `async_http.get` 的“永不抛异常”契约：远端只要回一个
            # `302 Location: https://x:99999/` 就能让整轮采集崩掉（C2）。
            raise UrlPolicyError("invalid_port", text) from None
        if port is not None and not (1 <= port <= 65535):
            raise UrlPolicyError("invalid_port", str(port))
        return UrlTarget(
            url=text,
            scheme=scheme,
            host=host,
            port=port,
            path=parts.path or "/",
            query=parts.query,
        )

    # ── 解析检查（有 I/O）────────────────────────────────────
    def check_host(self, target: UrlTarget) -> Tuple[str, ...]:
        """解析主机并校验全部地址（**同步**：配置/OPML 校验路径用）。

        发起请求时请改用 :meth:`check_host_async`，否则 DNS 会阻塞事件循环。

        Args:
            target: :meth:`check_static` 的返回值。

        Returns:
            解析得到的 IP 字符串元组（**全部**必须通过校验）。

        Raises:
            UrlPolicyError: 解析失败，或任一地址属于不可访问网段。
            OSError: DNS 解析失败（交由上层归类为网络错误）。
        """
        return self._validate_addresses(target, self._resolver(target.host))

    async def check_host_async(self, target: UrlTarget) -> Tuple[str, ...]:
        """解析主机并校验全部地址（**异步**：HTTP 请求路径用）。

        解析交给默认线程池，因此它不再阻塞事件循环，也能随任务一起被取消
        （`run_timeout_seconds` 到点后整轮不会被一个慢解析器拖住）。

        Raises:
            同 :meth:`check_host`。
        """
        loop = asyncio.get_running_loop()
        addresses = await loop.run_in_executor(None, self._resolver, target.host)
        return self._validate_addresses(target, addresses)

    def _validate_addresses(self, target: UrlTarget, addresses: Sequence[str]) -> Tuple[str, ...]:
        """对解析结果做网段校验（同步/异步共用的唯一判定处）。"""
        if not addresses:
            raise UrlPolicyError("unresolvable_host", target.host)
        if self.allow_private_networks or self._host_is_allowed(target.host):
            return tuple(addresses)
        for address in addresses:
            if not is_public_ip(address):
                raise UrlPolicyError("private_address", "%s -> %s" % (target.host, address))
        return tuple(addresses)

    def check(self, url: str) -> UrlTarget:
        """静态 + 解析一次做完（同步；用于"即将发起连接"的校验类场合）。"""
        target = self.check_static(url)
        self.check_host(target)
        return target

    async def check_async(self, url: str) -> UrlTarget:
        """静态 + 解析一次做完（异步；只关心"是否放行"时用）。

        需要拿到已校验地址去**钉住连接**时请用 :meth:`resolve_and_validate`。
        """
        return (await self.resolve_and_validate(url)).target

    async def resolve_and_validate(self, url: str) -> ResolvedTarget:
        """静态检查 + 解析 + 网段校验，返回**可直接用于连接**的目标（异步）。

        HTTP 请求路径的唯一入口（每一跳重定向都要调一次）。返回的 ``addresses``
        是"允许拨号的全部地址"，连接层不得再自行解析主机名（G36）。

        Raises:
            UrlPolicyError: 静态检查失败，或任一解析地址不可访问。
            OSError: DNS 解析失败（交由上层归类为网络错误）。
        """
        target = self.check_static(url)
        addresses = await self.check_host_async(target)
        return ResolvedTarget(target=target, addresses=addresses)

    def check_all_static(self, urls: Iterable[str]) -> Tuple[UrlTarget, ...]:
        """批量静态检查（OPML/配置导入用；不做 DNS，避免导入时大量解析）。"""
        return tuple(self.check_static(url) for url in urls)
