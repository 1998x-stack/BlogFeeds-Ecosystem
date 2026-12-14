"""可控 HTTP fixture server（集成测试与基准脚本共用）。

刻意实现**真实 HTTP 行为**（状态码、条件请求、重定向、限流、截断、慢响应），
而不是 mock aiohttp —— 只有这样才能验证 HTTP 客户端的真实行为。

端点
----
| 路径 | 行为 |
|------|------|
| ``/ok.xml`` | 200，2 条 RSS 条目 |
| ``/title-only.xml`` | 200，3 条 RSS 条目：2 条只有标题（无 link/guid，gotchas G35）+ 1 条正常 |
| ``/many.xml`` | 200，25 条 RSS 条目（验证入库不被展示上限截断） |
| ``/atom.xml`` | 200，1 条 Atom 条目 |
| ``/empty.xml`` | 200，语法合法但零条目 |
| ``/invalid.xml`` | 200，截断 XML（bozo） |
| ``/html.html`` | 200，HTML 页面（伪装成 Feed） |
| ``/conditional.xml`` | 200 + ETag；带匹配的 ``If-None-Match`` 时返回 304 |
| ``/lastmod.xml`` | 200 + Last-Modified；``If-Modified-Since`` 命中返回 304 |
| ``/404`` / ``/500`` | 固定错误 |
| ``/429`` | 429 + ``Retry-After: 1`` |
| ``/flaky?fails=N`` | 前 N 次 500，之后 200（按客户端计数） |
| ``/slow?ms=N`` | 延迟 N 毫秒后返回 200 |
| ``/redirect`` | 302 -> ``/ok.xml`` |
| ``/redirect-loop`` | 302 -> 自身（死循环） |
| ``/redirect-private`` | 302 -> ``http://127.0.0.1:1/x``（应被策略拦截） |
| ``/redirect-to?to=URL`` | 302 -> ``URL``（用于跨主机重定向的钉住测试） |
| ``/echo-host`` | 200 + 回显收到的 ``Host`` 头与客户端源端口（用于证明连接钉在哪个地址） |
| ``/redirect-bad-port`` | 302 -> ``http://127.0.0.1:99999/x``（端口越界，应被策略拦截） |
| ``/big`` | 2 MB 正文（验证大小上限） |
| ``/big-gzip`` | gzip 压缩后很小、解压后 2 MB（验证解压后上限） |
| ``/interrupt`` | 声明更大 Content-Length 后提前断开（验证连接中断） |
| ``/post/full`` | 200 完整文章页（正文字数足够被判成全文） |
| ``/post/rich`` | 200 完整文章页，含代码块 + 表格 + LaTeX |
| ``/post/short`` | 200 摘要页（正文远不足 400 字） |
| ``/post/403`` | 403（付费墙/反爬的常见形态） |
| ``/post/zh`` | 200 中文文章页（验证提取后不乱码） |
"""

from __future__ import annotations

import contextlib
import gzip
import http.server
import socket
import socketserver
import threading
import time
from typing import Dict, Iterator, Optional, Tuple

PAD = "p" * 240

RSS_OK = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0"><channel>\n'
    "<title>Fixture OK</title><link>{base}/</link><description>ok</description>\n"
    "<item><title>Entry One</title><link>{base}/one</link>"
    '<guid isPermaLink="false">guid-1</guid>'
    "<pubDate>Thu, 19 Jun 2026 02:00:00 GMT</pubDate></item>\n"
    "<item><title>Entry Two</title><link>{base}/two</link>"
    '<guid isPermaLink="false">guid-2</guid></item>\n'
    "</channel></rss>\n"
)

#: 只有标题的条目（无 ``<link>``、无 ``<guid>``）：RSS 允许，但没有任何可用身份键。
#: 第三项带正常链接，用来证明“同一批里的其余条目不受影响”。
RSS_TITLE_ONLY = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0"><channel>\n'
    "<title>Fixture Title Only</title><link>{base}/</link><description>title only</description>\n"
    "<item><title>Only Title A</title></item>\n"
    "<item><title>Only Title B</title></item>\n"
    "<item><title>Has Link</title><link>{base}/has-link</link></item>\n"
    "</channel></rss>\n"
)

#: 25 条 > ``max_entries_per_summary``（默认 10）：用于证明**入库**不按展示上限截断
RSS_MANY = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0"><channel>\n'
    "<title>Fixture Many</title><link>{base}/</link><description>many</description>\n"
    + "".join(
        "<item><title>Many %d</title><link>{base}/many-%d</link>"
        '<guid isPermaLink="false">many-%d</guid></item>\n' % (i, i, i)
        for i in range(1, 26)
    )
    + "</channel></rss>\n"
)

ATOM_OK = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<feed xmlns="http://www.w3.org/2005/Atom"><title>Fixture Atom</title><id>{base}/</id>\n'
    "<entry><title>Atom One</title><id>tag:fixture,2026:atom-1</id>"
    '<link href="{base}/atom-1"/><author><name>Alice</name></author>'
    "<published>2026-06-19T10:00:00Z</published><summary>hello</summary></entry>\n"
    "</feed>\n"
)

EMPTY_FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0"><channel><title>Fixture Empty</title>'
    "<link>{base}/</link><description>empty</description>"
    "<generator>fixture</generator>" + PAD + "</channel></rss>\n"
)

INVALID_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0"><channel><title>Fixture Truncated</title>'
    "<item><title>Partial</title><link>{base}/partial</link>"
    "<description>" + PAD + "</description></item>\n"
)

HTML_PAGE = (
    "<!DOCTYPE html><html><head><title>Not a feed</title></head><body>"
    + "<p>definitely not a feed " * 40
    + "</p></body></html>\n"
)

#: 文章页的公共外壳：``<nav>`` / ``<footer>`` 是提取器必须丢掉的样板，正文在 ``<article>`` 里
_ARTICLE_SHELL = (
    '<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title></head><body>'
    '<nav><a href="/">home</a></nav><article>{body}</article>'
    "<footer>copyright fixture</footer></body></html>\n"
)

#: 完整文章页（正文 480 字 > 400 字阈值）
POST_FULL = _ARTICLE_SHELL.format(
    title="Fixture Post",
    body=(
        "<h1>Fixture Post</h1><p>"
        + ("这是一段完整的正文，用来验证提取器能拿到全文。" * 20)
        + "</p>"
    ),
)

#: 含技术结构的完整文章页：代码块、表格、行内公式
POST_RICH = _ARTICLE_SHELL.format(
    title="Fixture Rich",
    body=(
        "<h2>Rich Post</h2><p>"
        + ("结构化正文段落，确保提取器不会把技术结构当噪声删掉。" * 12)
        + '</p><pre><code class="language-python">def add(a, b):\n    return a + b</code></pre>'
        "<table><tr><th>key</th><th>value</th></tr>"
        "<tr><td>alpha</td><td>1</td></tr></table>"
        '<p>公式 <span class="math">\\frac{a}{b}</span> 保留。</p>'
    ),
)

#: 摘要页：正文远不足 400 字（付费墙/跳转页的典型长度）
POST_SHORT = _ARTICLE_SHELL.format(
    title="Fixture Teaser",
    body="<h1>Teaser</h1><p>只订阅到一段很短的摘要，正文需要付费。</p>",
)

#: 中文文章页：正文 425 字（> 400），用于证明提取后没有乱码
POST_ZH = _ARTICLE_SHELL.format(
    title="Fixture 中文",
    body="<h1>中文正文</h1><p>" + ("中文内容必须原样保留，不能变成乱码。" * 25) + "</p>",
)


class _Handler(http.server.BaseHTTPRequestHandler):
    """fixture 路由表：刻意平铺成一条 if/elif，便于一眼对照端点文档。"""

    protocol_version = "HTTP/1.1"

    # ── 工具 ────────────────────────────────────────────────
    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str = "application/rss+xml",
        extra: Optional[Dict[str, str]] = None,
        length: Optional[int] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body) if length is None else length))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def _text(self, status: int, text: str, **kwargs) -> None:
        self._send(status, text.encode("utf-8"), **kwargs)

    def do_GET(self) -> None:
        from urllib.parse import parse_qs, urlsplit

        server = self.server
        server.record_request(  # type: ignore[attr-defined]
            self.headers.get("Host", ""), self.client_address[1]
        )
        base = server.base_url  # type: ignore[attr-defined]
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)

        if path == "/ok.xml":
            self._text(200, RSS_OK.format(base=base))
        elif path == "/title-only.xml":
            self._text(200, RSS_TITLE_ONLY.format(base=base))
        elif path == "/many.xml":
            self._text(200, RSS_MANY.format(base=base))
        elif path == "/atom.xml":
            self._text(200, ATOM_OK.format(base=base), content_type="application/atom+xml")
        elif path == "/empty.xml":
            self._text(200, EMPTY_FEED.format(base=base))
        elif path == "/invalid.xml":
            self._text(200, INVALID_XML.format(base=base))
        elif path == "/html.html":
            self._text(200, HTML_PAGE, content_type="text/html")
        elif path == "/conditional.xml":
            etag = '"fixture-etag-v1"'
            if self.headers.get("If-None-Match") == etag:
                self._send(304, b"", extra={"ETag": etag})
            else:
                self._text(200, RSS_OK.format(base=base), extra={"ETag": etag})
        elif path == "/lastmod.xml":
            last_modified = "Thu, 19 Jun 2026 02:00:00 GMT"
            if self.headers.get("If-Modified-Since") == last_modified:
                self._send(304, b"", extra={"Last-Modified": last_modified})
            else:
                self._text(200, RSS_OK.format(base=base), extra={"Last-Modified": last_modified})
        elif path == "/404":
            self._text(404, "<html>not found</html>", content_type="text/html")
        elif path == "/500":
            self._text(500, "<html>boom</html>", content_type="text/html")
        elif path == "/429":
            self._text(
                429,
                "<html>slow down</html>",
                content_type="text/html",
                extra={"Retry-After": "1"},
            )
        elif path == "/flaky":
            fails = int(query.get("fails", ["2"])[0])
            counter = server.counter(path)  # type: ignore[attr-defined]
            if counter <= fails:
                self._text(500, "<html>boom</html>", content_type="text/html")
            else:
                self._text(200, RSS_OK.format(base=base))
        elif path == "/slow":
            delay_ms = int(query.get("ms", ["2000"])[0])
            time.sleep(delay_ms / 1000.0)
            self._text(200, RSS_OK.format(base=base))
        elif path == "/redirect":
            self._send(302, b"", extra={"Location": "/ok.xml"})
        elif path == "/redirect-loop":
            self._send(302, b"", extra={"Location": "/redirect-loop"})
        elif path == "/redirect-private":
            self._send(302, b"", extra={"Location": "http://10.0.0.1/feed.xml"})
        elif path == "/redirect-to":
            # 绝对 URL 由查询参数给出：跨主机重定向的每一跳都必须重新校验 + 重新钉住
            target = query.get("to", [""])[0]
            if not target:
                self._text(400, "missing to=")
            else:
                self._send(302, b"", extra={"Location": target})
        elif path == "/echo-host":
            # 断言口径：**服务端**看到的 Host 头与源端口，而不是"策略函数被调用过"
            self._text(
                200,
                "host=%s client_port=%d" % (self.headers.get("Host", ""), self.client_address[1]),
                content_type="text/plain",
            )
        elif path == "/redirect-bad-port":
            # urlsplit(...).port 对越界端口抛 ValueError，必须由策略层拦成 invalid_port，
            # 否则它会一路穿透 async_http.get 的"永不抛异常"契约（C2）。
            self._send(302, b"", extra={"Location": "http://127.0.0.1:99999/ok.xml"})
        elif path == "/big":
            self._send(200, b"<rss>" + b"x" * (2 * 1024 * 1024) + b"</rss>")
        elif path == "/big-gzip":
            raw = b"<rss>" + b"y" * (2 * 1024 * 1024) + b"</rss>"
            packed = gzip.compress(raw)
            self._send(
                200,
                packed,
                extra={"Content-Encoding": "gzip"},
            )
        elif path == "/post/full":
            self._text(200, POST_FULL, content_type="text/html; charset=utf-8")
        elif path == "/post/rich":
            self._text(200, POST_RICH, content_type="text/html; charset=utf-8")
        elif path == "/post/short":
            self._text(200, POST_SHORT, content_type="text/html; charset=utf-8")
        elif path == "/post/403":
            # 中文注释：403 必须能和 200+空正文区分开（error_reason=http_403）
            self._text(403, "<html><body>forbidden</body></html>", content_type="text/html")
        elif path == "/post/zh":
            self._text(200, POST_ZH, content_type="text/html; charset=utf-8")
        elif path == "/interrupt":
            self.send_response(200)
            self.send_header("Content-Type", "application/rss+xml")
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(b"<rss><channel><title>cut")
                self.wfile.flush()
            self.close_connection = True
        else:
            self._text(404, "<html>unknown</html>", content_type="text/html")

    def log_message(self, *args: object) -> None:
        pass


class _IPv4Server(socketserver.ThreadingTCPServer):
    address_family = socket.AF_INET


class _IPv6Server(socketserver.ThreadingTCPServer):
    address_family = socket.AF_INET6


class AcqServer:
    """线程内的可控 HTTP server（随机端口）。

    Args:
        host: 绑定地址。默认 ``127.0.0.1``。DNS 绑定测试用它起**第二个实例**（``::1``），
            这样"连接实际落在哪个地址"由**哪个实例收到了请求**直接回答——
            回环地址族必须换成 IPv6，因为本机只有 ``127.0.0.1`` 一个可用回环 v4 地址。
        port: 绑定端口。默认 0（内核分配）；传固定端口可让两个地址上的实例监听同一端口，
            从而用同一个 URL 表达"同一个主机名解析到了不同地址"。
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        socketserver.TCPServer.allow_reuse_address = True
        self.host = host
        server_class = _IPv6Server if ":" in host else _IPv4Server
        self._server = server_class((host, port), _Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self.base = "http://%s:%d" % ("[%s]" % host if ":" in host else host, self.port)
        self._counters: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._hits = 0
        self._last_host_header: Optional[str] = None
        self._last_client_port: Optional[int] = None

    def counter(self, key: str) -> int:
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + 1
            return self._counters[key]

    def reset_counters(self) -> None:
        with self._lock:
            self._counters.clear()

    def record_request(self, host_header: str, client_port: int) -> None:
        """记下每一次到达本实例的请求（"连接真的打到了这里"的唯一证据）。"""
        with self._lock:
            self._hits += 1
            self._last_host_header = host_header
            self._last_client_port = client_port

    def hits(self) -> int:
        """到达本实例的请求总数。"""
        with self._lock:
            return self._hits

    def last_host_header(self) -> Optional[str]:
        """最后一个请求的 ``Host`` 头（证明主机名没有被换成 IP）。"""
        with self._lock:
            return self._last_host_header

    def last_client_port(self) -> Optional[int]:
        """最后一个请求的客户端源端口（区分"哪一次连接"落到了这里）。"""
        with self._lock:
            return self._last_client_port

    def start(self) -> AcqServer:
        self._server.base_url = self.base  # type: ignore[attr-defined]
        self._server.counter = self.counter  # type: ignore[attr-defined]
        self._server.record_request = self.record_request  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def url(self, path: str) -> str:
        return "%s%s" % (self.base, path)

    def __enter__(self) -> AcqServer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def iter_endpoints() -> Iterator[Tuple[str, str]]:
    """(path, 说明) 列表，供文档与基准脚本复用。"""
    yield "/ok.xml", "200 RSS"
    yield "/many.xml", "200 RSS（25 条）"
    yield "/atom.xml", "200 Atom"
    yield "/empty.xml", "200 合法空 Feed"
    yield "/invalid.xml", "200 截断 XML"
    yield "/html.html", "200 HTML 伪装"
    yield "/conditional.xml", "200/304 条件请求"
    yield "/404", "404"
    yield "/500", "500"
    yield "/429", "429 + Retry-After"
    yield "/flaky?fails=2", "前 2 次 500 后 200"
    yield "/slow?ms=2000", "慢响应"
    yield "/redirect", "302 -> ok.xml"
    yield "/redirect-loop", "302 死循环"
    yield "/redirect-private", "302 -> 私有地址"
    yield "/redirect-to?to=URL", "302 -> 指定绝对 URL"
    yield "/redirect-bad-port", "302 -> 越界端口"
    yield "/echo-host", "200 回显 Host 头与源端口"
    yield "/big", "2 MB 正文"
    yield "/big-gzip", "gzip 2 MB 正文"
    yield "/interrupt", "连接中断"
    yield "/post/full", "200 完整文章页"
    yield "/post/rich", "200 完整文章页（代码/表格/LaTeX）"
    yield "/post/short", "200 摘要页（正文过短）"
    yield "/post/403", "403"
    yield "/post/zh", "200 中文文章页"
