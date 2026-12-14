#!/usr/bin/env python3
"""P0 缺陷复现探针（reproduce_p0）。

同一份脚本同时适用于 **修复前基线** 与 **修复后代码树**，
因此"修复前复现 / 修复后消失"是同一测量工具得出的可比证据。

设计原则（避免自证）：
  * 所有判定都通过真实 CLI 子进程执行（`python feed.py ...`），而不是调用内部函数，
    保证测的是产品行为而非探针自身的逻辑。
  * 需要受控输入时，只在临时工作区里放"信源目录 + 本地 HTTP fixture"，
    不依赖任何真实网站是否可达。
  * 探针注入的 `probe_stub` fetcher **不做任何成败判定**，只把 HTTP body 原样上交
    （等价于"传输层声称成功"），把"这份内容到底算不算成功"完全留给产品代码，
    从而能真实暴露 D5/D7 这类判定缺陷。

用法:
    python3 scripts/reproduce_p0.py [--verbose]

退出码:
    0  全部缺陷 ABSENT（修复后应有的结果）
    1  仍有缺陷 PRESENT
    2  探针自身无法完成（环境问题）
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback

PRESENT = "PRESENT"
ABSENT = "ABSENT"
BLOCKED = "BLOCKED"

FIXTURES = {}


def _build_fixtures() -> dict[str, str]:
    """构造受控 fixture。每个都刻意超过 200 字节，避免被朴素字节阈值掩盖真实判定逻辑。"""
    pad = "p" * 240
    return {
        "valid.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0"><channel>\n'
            "<title>Fixture Valid Feed</title><link>%(base)s</link>"
            "<description>valid</description>\n"
            "<item><title>Entry One</title><link>%(base)s/one</link></item>\n"
            "<item><title>Entry Two</title><link>%(base)s/two</link></item>\n"
            "</channel></rss>\n"
        ),
        # 语法合法、但没有任何条目 —— 合法空 Feed，不应判为失败
        "empty.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0"><channel>\n'
            "<title>Fixture Empty Feed</title><link>%(base)s</link>"
            "<description>legitimately empty feed, zero items</description>\n"
            "<generator>fixture</generator>\n"
            "<!-- padding beyond naive byte thresholds: " + pad + " -->\n"
            "</channel></rss>\n"
        ),
        # 截断的 XML：feedparser 置 bozo=1 但仍解析出条目 —— 非法 Feed 必须判失败
        "truncated.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0"><channel>\n'
            "<title>Fixture Truncated Feed</title><link>%(base)s</link>"
            "<description>truncated body, parser flags bozo</description>\n"
            + "".join(
                "<item><title>Entry %d</title><link>%%(base)s/%d</link>"
                "<description>%s</description></item>\n" % (i, i, pad)
                for i in range(1, 4)
            )
        ),
        "notafeed.html": (
            "<!DOCTYPE html><html><head><title>Just a Website</title></head><body>"
            + "<p>This is not a feed at all. " * 20
            + "</p></body></html>\n"
        ),
    }


FIXTURES = _build_fixtures()

BLOCKED_INDICATORS = (
    "ClientSession.__init__() missing",
    "DirectFetcher.__init__() missing",
    "no running event loop",
)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        name = self.path.lstrip("/").split("?")[0]
        path = os.path.join(self.server.fixture_root, name)  # type: ignore[attr-defined]
        if name not in FIXTURES or not os.path.isfile(path):
            body = self._error_body()
            self.send_response(404)
            ctype = "text/html"
        else:
            with open(path, "rb") as fh:
                body = fh.read()
            self.send_response(200)
            ctype = "application/rss+xml" if name.endswith(".xml") else "text/html"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _error_body() -> bytes:
        return (
            "<!DOCTYPE html><html><head><title>404 Not Found</title></head><body>"
            + "<p>Page not found. " * 20
            + "</p></body></html>\n"
        ).encode()

    def log_message(self, *args: object) -> None:
        pass


class LocalFeedServer:
    """本地可控 HTTP server —— 不依赖真实网站可达性。"""

    def __init__(self) -> None:
        self.root = tempfile.mkdtemp(prefix="bf-fixtures-")
        self._server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        self._server.fixture_root = self.root  # type: ignore[attr-defined]
        self._server.allow_reuse_address = True
        self.port = self._server.server_address[1]
        self.base = "http://127.0.0.1:%d" % self.port
        for name, template in FIXTURES.items():
            with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
                fh.write(template % {"base": self.base} if "%(base)s" in template else template)

    def __enter__(self) -> LocalFeedServer:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        shutil.rmtree(self.root, ignore_errors=True)

    def url(self, name: str) -> str:
        return "%s/%s" % (self.base, name)


PROBE_STUB = """
# 探针专用 fetcher：只负责交付字节，成败判定一律交给产品代码。
# 旧架构没有统一判定函数，只能退化为 FetchResult.ok（正是被复现的缺陷）；
# 新架构必须走 evaluate_response，与真实 fetcher 完全同构。
import urllib.error
import urllib.request

from {fetcher} import BaseFetcher, FetchResult, register_fetcher
{judge_import}


def _body(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception:
        return None, None


@register_fetcher("probe_stub")
class ProbeStubFetcher(BaseFetcher):
    fetcher_name = "probe_stub"

    {prefix}def fetch(self, url):
        status, body = _body(url)
        if body is None:
            return FetchResult.fail(self.fetcher_name)
{judge_body}
"""


#: P2-A 子包化后各模块的新落点（**仅当前布局**；基线树 ``src`` 仍是平铺旧名）。
_SUBPACKAGE_MODULES = {
    "config": "domain.config",
    "fetcher": "acquisition.fetcher",
    "core": "legacy_pipeline.core",
    "url_policy": "domain.url_policy",
}


def _module_path(pkg: str, module: str) -> str:
    """返回模块在给定布局下的可导入路径。"""
    if pkg != "blogfeeds":
        return "%s.%s" % (pkg, module)
    return "%s.%s" % (pkg, _SUBPACKAGE_MODULES.get(module, module))


def _module_file(root: str, module: str) -> str:
    """返回模块源文件路径（用于读源码做能力探测）。"""
    pkg = _package_name(root)
    if pkg != "blogfeeds":
        return os.path.join(root, "src", module + ".py")
    rel = _SUBPACKAGE_MODULES.get(module, module).replace(".", os.sep)
    return os.path.join(root, "src", "blogfeeds", rel + ".py")


def _fetch_is_async(root: str) -> bool:
    """被测树的 BaseFetcher.fetch 是否 async（决定探针 stub 的实现形态）。"""
    try:
        with open(_module_file(root, "fetcher"), encoding="utf-8") as handle:
            return "async def fetch" in handle.read()
    except OSError:
        return False


def _has_evaluate_response(root: str) -> bool:
    """被测树的 fetcher 是否提供统一的 evaluate_response（状态模型契约）。"""
    try:
        with open(_module_file(root, "fetcher"), encoding="utf-8") as handle:
            return "def evaluate_response(" in handle.read()
    except OSError:
        return False


def _package_name(root: str) -> str:
    """探测被测代码树的包名：修复后为 blogfeeds，基线为 src。"""
    if os.path.isfile(os.path.join(root, "src", "blogfeeds", "__init__.py")):
        return "blogfeeds"
    if os.path.isfile(os.path.join(root, "src", "__init__.py")):
        return "src"
    raise RuntimeError("无法在 %s 中定位包" % root)


class Workspace:
    """临时工作区：被测代码 + 受控信源目录。"""

    def __init__(self, source_root: str, server: LocalFeedServer, feeds: dict) -> None:
        self.source_root = source_root
        self.server = server
        self.feeds = feeds
        self.dir = tempfile.mkdtemp(prefix="bf-ws-")

    def __enter__(self) -> Workspace:
        for entry in os.listdir(self.source_root):
            if entry in (".git", "__pycache__", ".venv", "venv"):
                continue
            src = os.path.join(self.source_root, entry)
            dst = os.path.join(self.dir, entry)
            if os.path.isdir(src):
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                shutil.copy2(src, dst)

        # 清掉随仓库携带的 92 个真实信源目录，只保留受控 fixture 信源
        feed_dirs = set(self.feeds) | {"Daily", "archives", "tools", "07-Future"}
        for entry in os.listdir(self.dir):
            full = os.path.join(self.dir, entry)
            if not os.path.isdir(full):
                continue
            if entry in ("src", "scripts", "tests", "docs", ".github"):
                continue
            if os.path.isfile(os.path.join(full, "index.md")) or entry in feed_dirs:
                shutil.rmtree(full, ignore_errors=True)

        for folder, fixture in self.feeds.items():
            fdir = os.path.join(self.dir, folder)
            os.makedirs(fdir, exist_ok=True)
            # 产物目录：summary 写在 data/exports 下，index.md 仍在数据根目录（读路径）
            os.makedirs(self.exports(folder, "Daily"), exist_ok=True)
            with open(os.path.join(fdir, "index.md"), "w", encoding="utf-8") as fh:
                fh.write(
                    "# %s\n\n- **RSS URL**: %s\n- **Website**: %s\n"
                    % (folder, self.server.url(fixture), self.server.base)
                )

        with open(os.path.join(self.dir, "probe_stub.py"), "w", encoding="utf-8") as fh:
            judged = _has_evaluate_response(self.source_root)
            fh.write(
                PROBE_STUB.format(
                    fetcher=_module_path(_package_name(self.source_root), "fetcher"),
                    prefix="async " if _fetch_is_async(self.source_root) else "",
                    judge_import=(
                        "from %s import evaluate_response"
                        % _module_path(_package_name(self.source_root), "fetcher")
                        if judged
                        else ""
                    ),
                    judge_body=(
                        "        return evaluate_response(\n"
                        "            self.fetcher_name, url, body, status, self.settings\n"
                        "        )"
                        if judged
                        else "        return FetchResult.ok(body, self.fetcher_name)"
                    ),
                )
            )
        # 清掉随仓库携带的历史产物，避免干扰（P2-A 起产物在 data/exports 下）
        self._remove_carried_artifacts()
        return self

    def _remove_carried_artifacts(self) -> None:
        """删除工作区里随仓库复制过来的 ``index.json`` / ``combined_raw_*``。"""
        for base in (self.dir, self.exports()):
            if not os.path.isdir(base):
                continue
            for entry in os.listdir(base):
                if entry.startswith("combined_raw_") or entry == "index.json":
                    os.remove(os.path.join(base, entry))

    def __exit__(self, *exc: object) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, args, timeout=180, env=None):
        return subprocess.run(
            [sys.executable, "feed.py", *list(args)],
            cwd=self.dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, **(env or {})},
        )

    def run_stub(self, date, chain="probe_stub", timeout=180):
        """通过注入的 probe_stub 走真实 core.run 流程。"""
        code = (
            "import sys; sys.path.insert(0, '.'); sys.path.insert(0, 'src')\n"
            "import probe_stub\n"
            f"import {_module_path(_package_name(self.source_root), 'core')} as core\n"
            f"core.run(fetcher_chain=[{chain!r}], today={date!r})\n"
        )
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=self.dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def exports(self, *parts) -> str:
        """产物路径（``{workspace}/data/exports/...``）——与 ``Settings.exports_dir`` 对齐。

        P2-A 起 legacy Markdown 流水线不再向数据根目录写产物，
        否则裸跑一次 ``feed.py`` 就会把信源目录与 ``index.json`` 重新长回仓库根。
        """
        return os.path.join(self.dir, "data", "exports", *parts)

    def path(self, *parts) -> str:
        return os.path.join(self.dir, *parts)

    def summary_files(self, folder):
        ddir = self.exports(folder, "Daily")
        if not os.path.isdir(ddir):
            return []
        return sorted(os.listdir(ddir))


class Report:
    def __init__(self) -> None:
        self.rows = []

    def add(self, defect, title, verdict, detail="") -> None:
        self.rows.append(
            (defect, title, verdict, detail.strip().splitlines()[0] if detail.strip() else "")
        )

    def dump(self, verbose=False) -> None:
        width = max(len(t) for _, t, _, _ in self.rows) + 2
        for defect, title, verdict, detail in self.rows:
            print("%-5s %-*s %-8s %s" % (defect, width, title, verdict, detail))
        total = len(self.rows)
        present = sum(1 for r in self.rows if r[2] == PRESENT)
        absent = sum(1 for r in self.rows if r[2] == ABSENT)
        blocked = sum(1 for r in self.rows if r[2] == BLOCKED)
        print("\n合计 %d 项：PRESENT=%d  ABSENT=%d  BLOCKED=%d" % (total, present, absent, blocked))


def _tail(text, n=3):
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return "\n".join(lines[-n:])


# ─────────────────────────── 各缺陷探针 ───────────────────────────


def probe_d1_fetcher_instantiation(root, report, verbose):
    """D1: DirectFetcher 初始化参数不匹配 —— 链装配应当成功。"""
    pkg = _package_name(root)
    code = (
        "import asyncio, sys; sys.path.insert(0, '.'); sys.path.insert(0, 'src')\n"
        "import aiohttp\n"
        f"from {_module_path(pkg, 'fetcher')} import build_chain, list_fetchers\n"
        f"from {_module_path(pkg, 'config')} import Settings\n"
        "async def main():\n"
        "    async with aiohttp.ClientSession() as session:\n"
        "        chain = build_chain(Settings.from_env(), session=session,\n"
        "                            names=['direct', 'proxy_curl'])\n"
        "        print('CHAIN_OK', len(chain))\n"
        "asyncio.run(main())\n"
        "print('FETCHERS', ','.join(list_fetchers()))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
    present = "CHAIN_OK" not in proc.stdout
    report.add(
        "D1",
        "DirectFetcher 初始化参数不匹配",
        PRESENT if present else ABSENT,
        _tail(proc.stderr) or proc.stdout.strip().splitlines()[0],
    )


def probe_d2_session_lifecycle(root, report, verbose):
    """D2: HTTP Session 生命周期 —— direct 抓取应真实可用且不留未关闭 session。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-a.com": "valid.xml"})
        with ws:
            # 目标侧安全策略默认拒绝回环地址；探针的 fixture server 在本机，
            # 所以显式走 CLI 的测试双重闸门（--allow-private-networks + BLOG_FEEDS_ENV=test）
            proc = ws.run(
                ["--date", "2026-01-01", "--chain", "direct", "--allow-private-networks"],
                env={"BLOG_FEEDS_ENV": "test"},
            )
            text = proc.stdout + proc.stderr
            unclosed = "Unclosed client session" in text
            saved = any(f.startswith("summary_") for f in ws.summary_files("fixture-a.com"))
            blocked = any(i in text for i in BLOCKED_INDICATORS)
            if blocked:
                verdict, detail = PRESENT, "链路无法装配，direct 抓取不可达：" + _tail(text, 1)
            elif unclosed:
                verdict, detail = PRESENT, "出现 Unclosed client session"
            elif not saved:
                verdict, detail = PRESENT, "direct 抓取未产出 summary：" + _tail(text, 1)
            else:
                verdict, detail = ABSENT, "direct 抓取可用且 session 已释放"
            report.add("D2", "HTTP Session 生命周期错误", verdict, detail)


def probe_d3_date_propagation(root, report, verbose):
    """D3: --date 必须贯穿到保存函数（summary 与 combined 同日）。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-a.com": "valid.xml"})
        with ws:
            ws.run_stub("2026-01-01")
            files = ws.summary_files("fixture-a.com")
            combined = ws.exports("combined_raw_2026-01-01.md")
            combined_empty = True
            if os.path.isfile(combined):
                with open(combined, encoding="utf-8") as fh:
                    body = fh.read()
                combined_empty = not body.strip() or "Entry One" not in body
            if "summary_2026-01-01.md" in files and not combined_empty:
                report.add(
                    "D3", "指定日期未传递给保存函数", ABSENT, "summary/combined 均为请求日期"
                )
            else:
                report.add(
                    "D3",
                    "指定日期未传递给保存函数",
                    PRESENT,
                    "summary=%s combined_empty=%s" % (files or "<无>", combined_empty),
                )


def probe_d4_cli_validation(root, report, verbose):
    """D4: 无效 CLI 参数必须报错（退出码 2）且不得改动数据。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-a.com": "valid.xml"})
        with ws:
            ws.run_stub("2026-06-19")
            idx_before = None
            if os.path.isfile(ws.exports("index.json")):
                with open(ws.exports("index.json"), "rb") as fh:
                    idx_before = fh.read()
            cases = {
                "未知参数 --bogus-flag": ["--bogus-flag"],
                "--date 无值": ["--date"],
                "--date 非法格式": ["--date", "not-a-date"],
                "--chain 未知 fetcher": ["--chain", "nosuch"],
            }
            bad = []
            for label, args in cases.items():
                proc = ws.run(args)
                if proc.returncode != 2:
                    bad.append("%s→exit %d" % (label, proc.returncode))
            idx_after = None
            if os.path.isfile(ws.exports("index.json")):
                with open(ws.exports("index.json"), "rb") as fh:
                    idx_after = fh.read()
            if idx_before is not None and idx_after != idx_before:
                bad.append("无效参数仍改写了 index.json")
            report.add(
                "D4",
                "无效 CLI 参数未报错",
                PRESENT if bad else ABSENT,
                "; ".join(bad) if bad else "4 类无效参数均被拒绝",
            )


def probe_d5_invalid_feed(root, report, verbose):
    """D5: 非法（截断）Feed 不得被误判为成功。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-bad.com": "truncated.xml"})
        with ws:
            proc = ws.run_stub("2026-06-19")
            saved = ws.summary_files("fixture-bad.com")
            verdict = PRESENT if saved else ABSENT
            report.add(
                "D5",
                "非法 Feed 被误判为成功",
                verdict,
                "写了 %s；%s" % (saved, _tail(proc.stdout, 1))
                if saved
                else "未写入 summary，已判失败",
            )


def probe_d6_http_error(root, report, verbose):
    """D6: HTTP 404 不得被误判为成功（断言在 fetcher 层：传输层结论必须诚实）。"""
    pkg = _package_name(root)
    if pkg != "blogfeeds":
        report.add(
            "D6",
            "HTTP 错误响应被误判为成功",
            BLOCKED,
            "基线 proxy_curl 硬编码代理地址，无法指向本地 server；"
            "规则级证据：curl -s 对 404 返回 exit 0",
        )
        return
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-404.com": "missing-feed.xml"})
        with ws:
            url = server.url("missing-feed.xml")
            code = (
                "import asyncio, sys\n"
                "sys.path.insert(0, '.'); sys.path.insert(0, 'src')\n"
                f"from {_module_path(pkg, 'config')} import Settings\n"
                f"from {_module_path(pkg, 'fetcher')} import get_fetcher\n"
                f"from {_module_path(pkg, 'url_policy')} import UrlPolicy\n"
                "cls = get_fetcher('proxy_curl')\n"
                "fetcher = cls(settings=Settings.from_env(), session=None)\n"
                # 默认策略拒绝回环地址；探针的 fixture server 在本机，按测试路径显式放行
                "fetcher.attach_target_security(url_policy="
                "UrlPolicy(allowed_hosts=['127.0.0.1']))\n"
                "res = asyncio.run(fetcher.fetch(__URL__))\n"
                "ok = getattr(res, 'success', None)\n"
                "status = getattr(res, 'status', 'n/a')\n"
                "if not isinstance(ok, bool):\n"
                "    raw = getattr(status, 'value', str(status))\n"
                "    ok = raw in ('ok', 'empty')\n"
                "print('FETCHER_OK=%s STATUS=%s' % (ok, status))\n"
            ).replace("__URL__", repr(url))
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ws.dir,
                capture_output=True,
                text=True,
                env={**os.environ, "BLOG_FEEDS_HTTP_PROXY": ""},
                timeout=120,
            )
            line = (proc.stdout or proc.stderr).strip().splitlines()
            detail = line[-1] if line else "no output"
            verdict = PRESENT if "FETCHER_OK=True" in proc.stdout else ABSENT
            report.add("D6", "HTTP 错误响应被误判为成功", verdict, detail)


def probe_d7_empty_feed(root, report, verbose):
    """D7: 合法空 Feed 必须算成功，而不是失败。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-empty.com": "empty.xml"})
        with ws:
            proc = ws.run_stub("2026-06-19")
            failed = re.search(r"Failed \((\d+)\)", proc.stdout)
            marked_failed = bool(failed and int(failed.group(1)) > 0) or "FAIL" in proc.stdout
            report.add(
                "D7",
                "合法空 Feed 被误判为失败",
                PRESENT if marked_failed else ABSENT,
                _tail(proc.stdout, 1),
            )


def probe_d8_stats_consistency(root, report, verbose):
    """D8: index.json 统计必须绑定请求日期。"""
    with LocalFeedServer() as server:
        ws = Workspace(
            root, server, {"fixture-a.com": "valid.xml", "fixture-empty.com": "empty.xml"}
        )
        with ws:
            # 造两份不同日期的 summary，其中"最新"那份不属于请求日期
            os.makedirs(ws.exports("fixture-a.com", "Daily"), exist_ok=True)
            for date, count in (("2026-01-01", 2), ("2026-06-19", 5)):
                lines = "# fixture-a.com Daily Summary - %s\n\n" % date
                lines += "".join("- [e%d](https://x/%d)\n" % (i, i) for i in range(count))
                with open(
                    ws.exports("fixture-a.com", "Daily", "summary_%s.md" % date),
                    "w",
                    encoding="utf-8",
                ) as fh:
                    fh.write(lines)
            ws.run(["--build-raw", "--date", "2026-01-01"])
            if not os.path.isfile(ws.exports("index.json")):
                report.add("D8", "统计数据与日期不一致", BLOCKED, "index.json 未生成")
                return
            with open(ws.exports("index.json"), encoding="utf-8") as fh:
                meta = json.load(fh).get("metadata", {})
            problems = []
            if meta.get("run_date") != "2026-01-01":
                problems.append("run_date=%r" % meta.get("run_date"))
            entries = meta.get("total_entries_on_date")
            if entries is None:
                entries = meta.get("total_entries_today")
            if entries != 2:
                problems.append("请求日条目数=%r（期望 2，实际统计了最新日期）" % entries)
            report.add(
                "D8",
                "统计数据与日期不一致",
                PRESENT if problems else ABSENT,
                "; ".join(problems) if problems else "统计已绑定请求日期",
            )


def probe_d9_idempotency(root, report, verbose):
    """D9: 相同输入重复执行必须得到一致结果。"""
    with LocalFeedServer() as server:
        ws = Workspace(root, server, {"fixture-a.com": "valid.xml"})
        with ws:
            os.makedirs(ws.exports("fixture-a.com", "Daily"), exist_ok=True)
            with open(
                ws.exports("fixture-a.com", "Daily", "summary_2026-06-19.md"),
                "w",
                encoding="utf-8",
            ) as fh:
                fh.write("# fixture-a.com Daily Summary - 2026-06-19\n\n- [e](https://x/1)\n")
            args = ["--build-raw", "--date", "2026-06-19", "--deterministic"]
            ws.run(args)
            first = {
                name: open(ws.exports(name), "rb").read()
                for name in ("index.json", "combined_raw_2026-06-19.md")
                if os.path.isfile(ws.exports(name))
            }
            time.sleep(1.1)  # 基线 generated_at 取墙钟，必须跨秒才能暴露不确定性
            ws.run(args)
            second = {
                name: open(ws.exports(name), "rb").read()
                for name in ("index.json", "combined_raw_2026-06-19.md")
                if os.path.isfile(ws.exports(name))
            }
            diffs = [n for n in first if first[n] != second.get(n)]
            missing = [n for n in ("index.json", "combined_raw_2026-06-19.md") if n not in first]
            problems = diffs + ["缺少 %s" % n for n in missing]
            report.add(
                "D9",
                "重复执行产生不一致结果",
                PRESENT if problems else ABSENT,
                ("不一致产物: %s" % ", ".join(problems)) if problems else "两次执行字节一致",
            )


def _is_env_name_or_placeholder(value: str) -> bool:
    """区分"真实凭据值"与"环境变量名/占位符"，避免安全扫描自欺或误报。"""
    if not value:
        return True
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", value):  # 环境变量名
        return True
    if value.startswith("${") or value.startswith("<") or value.startswith("%"):  # 占位符
        return True
    if value.upper() in {"REDACTED", "SECRET", "CHANGEME", "PLACEHOLDER", "TODO"}:
        return True
    return "example.invalid" in value


def probe_secret_scan(root, report, verbose):
    """S2: 硬编码凭据扫描（只报告位置与数量，永不输出凭据原文）。"""
    # 匹配"字面量形态的凭据"；随后用 _is_env_name_or_placeholder 排除环境变量名/占位符，
    # 否则常量名本身（如 _ENV_API_SECRET = "BLOG_FEEDS_..."）会造成误报。
    pattern = re.compile(
        r"(?i)(?:api[_-]?secret\s*=\s*['\"]([^'\"]{6,})|bearer\s+([A-Za-z0-9_\-]{12,}))"
    )
    skip_files = {".gitleaks.toml", "reproduce_p0.py"}
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in (".git", "__pycache__", ".venv", "node_modules")
        ]
        for name in filenames:
            if not name.endswith(
                (".py", ".md", ".sh", ".yml", ".yaml", ".toml", ".json", ".example")
            ):
                continue
            full = os.path.join(dirpath, name)
            if name in skip_files:
                continue
            try:
                with open(full, encoding="utf-8", errors="replace") as fh:
                    for lineno, line in enumerate(fh, 1):
                        m = pattern.search(line)
                        if m and not _is_env_name_or_placeholder(m.group(1) or m.group(2) or ""):
                            hits.append("%s:%d" % (os.path.relpath(full, root), lineno))
            except OSError:
                continue
    report.add(
        "S2",
        "源码/文档中的硬编码凭据",
        PRESENT if hits else ABSENT,
        ("疑似命中 %d 处: %s" % (len(hits), ", ".join(hits[:8]))) if hits else "未发现硬编码凭据",
    )


PROBES = (
    probe_d1_fetcher_instantiation,
    probe_d2_session_lifecycle,
    probe_d3_date_propagation,
    probe_d4_cli_validation,
    probe_d5_invalid_feed,
    probe_d6_http_error,
    probe_d7_empty_feed,
    probe_d8_stats_consistency,
    probe_d9_idempotency,
    probe_secret_scan,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    parser.add_argument("--verbose", action="store_true")
    ns = parser.parse_args()

    root = os.path.abspath(ns.root)
    print("被测代码树: %s" % root)
    print("Python: %s" % sys.version.split()[0])
    print("包名: %s\n" % _package_name(root))

    report = Report()
    for probe in PROBES:
        try:
            probe(root, report, ns.verbose)
        except Exception:
            report.add(probe.__name__, probe.__doc__ or "", BLOCKED, traceback.format_exc())

    report.dump(ns.verbose)
    present = sum(1 for r in report.rows if r[2] == PRESENT)
    blocked = sum(1 for r in report.rows if r[2] == BLOCKED)
    if present:
        print("\n结论: 仍有 %d 项 P0 缺陷 PRESENT" % present)
        return 1
    if blocked:
        print("\n结论: %d 项无法判定（探针失败）" % blocked)
        return 2
    print("\n结论: 全部 P0 缺陷 ABSENT")
    return 0


if __name__ == "__main__":
    sys.exit(main())
