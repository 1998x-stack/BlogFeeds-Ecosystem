"""pytest 公共夹具。

设计原则
--------
* **不依赖真实网络**：所有 HTTP 交互都打到本进程内启动的 ``127.0.0.1`` server
  （端口 0 由内核分配），因此测试是确定性的、可离线运行的。
* **不污染仓库**：每个用例在 ``tmp_path`` 里构造一个"迷你仓库"
  （若干信源目录 + index.md），通过 ``BLOG_FEEDS_BASE_DIR`` 指过去。
"""

from __future__ import annotations

import http.server
import os
import socketserver
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Optional

import pytest

from blogfeeds.domain.config import Settings
from blogfeeds.domain.url_policy import UrlPolicy

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"

#: 受控 fixture 内容：全部刻意超过 200 字节，避免被遗留字节阈值掩盖判定逻辑
PAD = "p" * 240

FIXTURES: Dict[str, str] = {
    "valid.xml": (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>\n'
        "<title>Fixture Valid Feed</title><link>{base}</link><description>valid</description>\n"
        "<item><title>Entry One</title><link>{base}/one</link></item>\n"
        "<item><title>Entry Two</title><link>{base}/two</link></item>\n"
        "</channel></rss>\n"
    ),
    # 语法合法但零条目 —— 合法空 Feed
    "empty.xml": (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>\n'
        "<title>Fixture Empty Feed</title><link>{base}</link>"
        "<description>legitimately empty feed</description>\n"
        "<generator>fixture</generator>\n"
        "<!-- " + PAD + " -->\n"
        "</channel></rss>\n"
    ),
    # 截断 XML：feedparser 置 bozo=1，但仍能解析出条目
    "truncated.xml": (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>\n'
        "<title>Fixture Truncated Feed</title><link>{base}</link>"
        "<description>truncated</description>\n"
        + "".join(
            "<item><title>Entry %d</title><link>{base}/%d</link>"
            "<description>%s</description></item>\n" % (i, i, PAD)
            for i in range(1, 4)
        )
    ),
    "notafeed.html": (
        "<!DOCTYPE html><html><head><title>Just a Website</title></head><body>"
        + "<p>This is not a feed at all. " * 20
        + "</p></body></html>\n"
    ),
    "atom.xml": (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">\n'
        "<title>Fixture Atom Feed</title><id>{base}/</id>\n"
        "<entry><title>Atom One</title><id>{base}/atom-1</id>"
        '<link href="{base}/atom-1"/></entry>\n'
        "</feed>\n"
    ),
}

ERROR_PAGE = (
    "<!DOCTYPE html><html><head><title>404 Not Found</title></head><body>"
    + "<p>Page not found. " * 20
    + "</p></body></html>\n"
)


class _Handler(http.server.BaseHTTPRequestHandler):
    """极简 HTTP handler：命中 fixture 返回 200；否则返回 404（body 故意很长）。"""

    def do_GET(self) -> None:
        name = self.path.lstrip("/").split("?")[0]
        root = Path(self.server.fixture_root)  # type: ignore[attr-defined]
        target = root / name
        if name in FIXTURES and target.is_file():
            body = target.read_bytes()
            self.send_response(200)
            content_type = "application/rss+xml" if name.endswith(".xml") else "text/html"
        else:
            body = ERROR_PAGE.encode()
            self.send_response(404)
            content_type = "text/html"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class FixtureServer:
    """本地可控 HTTP server。"""

    def __init__(self) -> None:
        self._tmp: Optional[str] = None
        self._server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        self._thread: Optional[threading.Thread] = None
        self.port = self._server.server_address[1]
        self.base = "http://127.0.0.1:%d" % self.port

    def start(self) -> FixtureServer:
        import tempfile

        self._tmp = tempfile.mkdtemp(prefix="bf-test-fixtures-")
        self._server.fixture_root = self._tmp  # type: ignore[attr-defined]
        for name, template in FIXTURES.items():
            Path(self._tmp, name).write_text(template.format(base=self.base), encoding="utf-8")
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._tmp:
            import shutil

            shutil.rmtree(self._tmp, ignore_errors=True)

    def url(self, name: str) -> str:
        return "%s/%s" % (self.base, name)


@pytest.fixture()
def feed_server() -> Iterator[FixtureServer]:
    server = FixtureServer().start()
    try:
        yield server
    finally:
        server.stop()


def write_source(base: Path, folder: str, rss_url: str) -> Path:
    """在迷你仓库中写入一个信源目录（index.md）。

    ``index.md`` 是**读**路径（注册表从这里取 URL），仍在数据根目录下；
    summary 等**写**产物一律落在 :func:`exports_dir` 下。
    """
    source_dir = base / folder
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "index.md").write_text(
        "# %s\n\n- **RSS URL**: %s\n- **Website**: %s\n" % (folder, rss_url, rss_url),
        encoding="utf-8",
    )
    return source_dir


def exports_dir(base: Path) -> Path:
    """legacy Markdown 流水线的产物根目录（``{base}/data/exports``）。

    产物不写进数据根目录（正常运行时即仓库根），这样裸跑 ``feed.py`` 不会把
    信源目录与 ``index.json`` 重新长出到仓库根（P2 要求 §6）。
    """
    return make_settings(base).exports_dir


@pytest.fixture()
def local_url_policy() -> UrlPolicy:
    """显式放行 fixture server 的 ``127.0.0.1``——**只有**这个主机被放行。

    默认策略始终是完整生产策略（拒绝回环/私有/链路本地/云元数据地址）；本地 server 能跑通
    靠的是调用方把这一条策略**显式**传进流水线（``core.run_async(url_policy=...)`` /
    ``fetcher.attach_target_security(...)``），而不是环境变量开关。
    """
    return UrlPolicy(allowed_hosts=["127.0.0.1"])


@pytest.fixture()
def mini_repo(tmp_path: Path, feed_server: FixtureServer) -> Path:
    """最小可运行仓库：2 个**都有条目**的信源（RSS + Atom），用于正常路径。"""
    base = tmp_path / "repo"
    base.mkdir()
    write_source(base, "fixture-a.com", feed_server.url("valid.xml"))
    write_source(base, "fixture-b.com", feed_server.url("atom.xml"))
    return base


@pytest.fixture()
def mixed_repo(tmp_path: Path, feed_server: FixtureServer) -> Path:
    """混合仓库：1 个有内容 + 1 个合法空 Feed（用于空 Feed 语义测试）。"""
    base = tmp_path / "repo-mixed"
    base.mkdir()
    write_source(base, "fixture-a.com", feed_server.url("valid.xml"))
    write_source(base, "fixture-empty.com", feed_server.url("empty.xml"))
    return base


def make_settings(base: Path, **env: str) -> Settings:
    """按给定环境变量构造配置（默认清空宿主环境，保证可重复）。"""
    environ: Dict[str, str] = {"BLOG_FEEDS_BASE_DIR": str(base)}
    environ.update(env)
    return Settings.from_env(environ=environ)


def run_cli(
    args: List[str],
    base_dir: Path,
    extra_env: Optional[Mapping[str, str]] = None,
    timeout: int = 180,
) -> subprocess.CompletedProcess:
    """以子进程方式运行仓库根的 ``feed.py``（真实 CLI 契约测试）。

    固定把 ``BLOG_FEEDS_ENV=test`` 交给子进程：``--allow-private-networks`` 是双重开关
    （显式参数 + 测试环境标记），fixture 测试本来就需要放行 ``127.0.0.1``。
    要验证“非测试环境应被拒”，请用 ``extra_env={"BLOG_FEEDS_ENV": ""}`` 覆盖。
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("BLOG_FEEDS_")}
    env["BLOG_FEEDS_BASE_DIR"] = str(base_dir)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["BLOG_FEEDS_ENV"] = "test"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "feed.py"), *list(args)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )
