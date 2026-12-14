"""把连接钉在**已校验**的地址上：aiohttp 的 ``AbstractResolver`` 实现（G36）。

为什么是自定义 resolver，而不是"直连 IP + 手写 Host 头"
--------------------------------------------------------
直连 IP 会把 TLS 的 SNI 与证书校验对象换成 IP，必须手工构造 ``SSLContext`` 并传
``server_hostname``——一旦写错就退化成"关掉主机名校验"。``AbstractResolver`` 是
aiohttp 的公开扩展点，只替换"主机名 -> 地址"这一步；连接仍然按**原始主机名**发
SNI、按原始主机名验证证书，TLS 参数与校验对象保持原样。

为什么是"可变的钉住表"而不是"每跳一个新 resolver"
----------------------------------------------------
``resolver`` 是 **session 级**配置：``TCPConnector(resolver=...)`` 只能在
``ClientSession`` 构造时给定，aiohttp 没有"每请求换 resolver"的公开能力。若坚持
"每跳新建 connector + session"，一次运行就会创建 N 个 session（D2 不变量要求 1 个）。
因此这里让钉住表**可按跳更新**：调用方每跳先用 URL 策略拿到 :class:`ResolvedTarget`，
再 :meth:`PinnedResolver.pin` 进同一个 resolver，同一个 session 的下一跳就只可能连到
**刚校验过的**地址。配合连接器的 ``use_dns_cache=False``（见
``async_http.build_pinned_connector``），每次连接都会回到这里取当前钉住的地址，
不会命中 aiohttp 自己的 DNS 缓存。

这张表里只可能出现过"通过了 URL 策略校验"的地址（写入点只有 :meth:`pin`），
所以"连接落在表里的地址"仍然等价于"连接落在已校验地址"。

失败即关闭
----------
只解析登记过的主机。未登记的 host 抛 ``OSError``，**绝不**回退到系统解析——
回退意味着"策略没校验过的地址又可能被连上"，本次修复就白做了。
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Dict, List, Mapping, Optional, Sequence

import aiohttp

#: 地址族 0（``AF_UNSPEC``）：aiohttp 默认按"任意族"请求，两种地址都要能返回
_AF_UNSPEC = getattr(socket, "AF_UNSPEC", 0)


class PinnedResolver(aiohttp.abc.AbstractResolver):
    """把 ``host`` 钉在预先校验过的地址集合上。

    Args:
        pinned: ``{主机名: 已校验地址序列}``。主机名按小写、去方括号归一化；
            地址必须非空（空集合等于"这个主机没有可连的地址"）。缺省为空表：
            典型用法是连接器创建时传入空 resolver，之后每跳 :meth:`pin` 一次。

    Example:
        ``PinnedResolver({"example.com": ("93.184.216.34",)}).resolve("example.com", 443)``
        返回唯一一条指向 ``93.184.216.34`` 的解析结果；请求 ``other.com`` 则抛 ``OSError``。
    """

    def __init__(self, pinned: Optional[Mapping[str, Sequence[str]]] = None) -> None:
        self._pinned: Dict[str, tuple[str, ...]] = {}
        for host, addresses in (pinned or {}).items():
            self.pin(host, addresses)

    @staticmethod
    def _normalize(host: str) -> str:
        """主机名归一化：小写、去掉 IPv6 字面量的方括号（与 ``UrlTarget.host`` 同形）。"""
        return host.strip("[]").lower()

    def pin(self, host: str, addresses: Sequence[str]) -> None:
        """把 ``host`` 钉在 ``addresses`` 上（每跳一次，写的是**刚校验过**的地址）。

        Args:
            host: URL 里的主机名（会被归一化）。
            addresses: 已通过 :meth:`UrlPolicy.resolve_and_validate` 的地址。

        Raises:
            ValueError: 地址集合为空——"这个主机没有可连的地址"不能表达成"不钉住"。
        """
        normalized = self._normalize(host)
        if not addresses:
            raise ValueError("PinnedResolver: 主机 %s 没有已校验地址" % normalized)
        self._pinned[normalized] = tuple(addresses)

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> List[aiohttp.abc.ResolveResult]:
        """返回**已校验**地址对应的解析结果。

        Args:
            host: 请求里的主机名（aiohttp 传入的是 URL 主机名，不是 IP）。
            port: 连接端口（原样回填到结果里）。
            family: 期望地址族；``AF_UNSPEC`` 表示两种都要。

        Raises:
            OSError: 该主机未登记，或登记的地址与请求的地址族不匹配。
                用 ``OSError`` 而不是自定义异常：aiohttp 把它当连接器错误处理，
                最终归类为网络错误，不会穿透 ``AsyncHttpClient.get`` 的"永不抛异常"契约。
        """
        addresses = self._pinned.get(self._normalize(host))
        if addresses is None:
            raise OSError("pinned_resolver: 主机 %r 未经 URL 策略校验，拒绝回退到系统解析" % host)
        results: List[aiohttp.abc.ResolveResult] = []
        for address in addresses:
            parsed = ipaddress.ip_address(address)
            address_family = socket.AF_INET6 if parsed.version == 6 else socket.AF_INET
            if family not in (_AF_UNSPEC, address_family):
                continue
            results.append(
                aiohttp.abc.ResolveResult(
                    hostname=host,
                    host=address,
                    port=port,
                    family=address_family,
                    proto=0,
                    flags=0,
                )
            )
        if not results:
            raise OSError(
                "pinned_resolver: 主机 %r 的已校验地址没有匹配的地址族 %s" % (host, family)
            )
        return results

    async def close(self) -> None:
        """无需释放资源（保留接口实现，aiohttp 关闭连接器时会调用）。"""
