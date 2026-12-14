"""curl 传输层封装（proxy_curl 使用）。

为什么单独抽出来
----------------
旧实现用 ``curl -s``：**HTTP 404 时 curl 退出码仍是 0**，于是响应体被当成
成功内容（P0 缺陷 D6）。这里统一改用
``-o -`` + ``--write-out <marker>%{http_code}``，
把 **HTTP 状态码** 显式取回来，交给 :mod:`blogfeeds.acquisition.feedparse` 判定。

DNS 绑定（G36）
---------------
curl 自己解析主机名，若不加干预，"策略校验的地址"和"curl 实际连的地址"就会脱钩。
因此：

* 无代理时调用方必须传入 ``resolve=(host, port, ip)``，落到 ``--resolve host:port:ip``，
  把已校验地址钉进 curl；
* 任何情况下都带 ``--max-redirs 0`` 并且不加 ``-L``：**不自动跟随重定向**，这样每一跳
  都必须回到 Python 侧重新过策略，而不是由 curl 内部悄悄跳走；
* **有代理时无法钉住**（解析发生在代理侧）。这是 G36/G38 已记录在案的残余风险，
  代理路径只用于手工排障（见 ``docs/evidence/P2/critical-hardening.md``）。
"""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Tuple

from ..runtime.logging import get_logger

logger = get_logger("curl")

#: 分隔响应体与状态码的标记（刻意足够特殊，避免与正文冲突）
STATUS_MARKER = "\n__BLOGFEEDS_HTTP_STATUS__:"

#: 传给 curl 的 TLS 上限：部分老站点不支持 TLS 1.3
TLS_MAX = "1.2"


@dataclass(frozen=True)
class CurlResponse:
    """一次 curl 调用的原始结果。"""

    exit_code: int
    body: str
    http_status: Optional[int]
    error: str = ""

    @property
    def transport_ok(self) -> bool:
        """传输层是否成功拿到 HTTP 响应（不代表业务成功）。"""
        return self.exit_code == 0 and self.http_status is not None


def format_resolve(host: str, port: int, address: str) -> str:
    """把 ``--resolve`` 的取值拼成 ``host:port:address``（IPv6 地址要加方括号）。"""
    target = "[%s]" % address if ":" in address else address
    return "%s:%d:%s" % (host, port, target)


def build_command(
    url: str,
    proxy: Optional[str],
    timeout: float,
    extra: Optional[List[str]] = None,
    resolve: Optional[Tuple[str, int, str]] = None,
) -> List[str]:
    """构造 curl 命令（独立函数，便于单元测试锁定参数）。

    Args:
        url: 目标 URL。
        proxy: 代理地址；为 ``None`` 时直连（直连才可能钉住地址）。
        timeout: ``--max-time`` 秒数。
        extra: 追加参数（调用方自定义）。
        resolve: ``(host, port, ip)``——把已校验地址钉进 curl 的 ``--resolve``。
            有代理时不要传：解析发生在代理侧，钉住无意义且 curl 会忽略。
    """
    cmd = ["curl", "-sS"]
    if proxy:
        cmd += ["-x", proxy]
    cmd += [
        "--tls-max",
        TLS_MAX,
        "--max-time",
        "%g" % timeout,
        # 不自动跟随重定向：每一跳都必须回到 Python 侧重新校验 + 重新钉住
        "--max-redirs",
        "0",
        "-o",
        "-",
        "--write-out",
        STATUS_MARKER + "%{http_code}",
    ]
    if resolve is not None:
        cmd += ["--resolve", format_resolve(*resolve)]
    if extra:
        cmd += extra
    cmd.append(url)
    return cmd


def parse_output(stdout: str) -> Tuple[str, Optional[int]]:
    """从 curl 输出中拆出 (body, http_status)。"""
    if STATUS_MARKER not in stdout:
        return stdout, None
    body, _, raw_status = stdout.rpartition(STATUS_MARKER)
    try:
        status: Optional[int] = int(raw_status.strip())
    except ValueError:
        status = None
    return body, status


async def fetch_text(
    url: str,
    proxy: Optional[str],
    timeout: float,
    extra: Optional[List[str]] = None,
    resolve: Optional[Tuple[str, int, str]] = None,
) -> CurlResponse:
    """异步执行一次 curl 抓取。永不抛异常，失败信息放在返回值里。"""
    cmd = build_command(url, proxy, timeout, extra=extra, resolve=resolve)
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + 5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CurlResponse(exit_code=-1, body="", http_status=None, error=type(exc).__name__)

    body, status = parse_output(proc.stdout or "")
    error = (
        (proc.stderr or "").strip().splitlines()[-1] if proc.returncode != 0 and proc.stderr else ""
    )
    if error:
        logger.debug("curl.error", extra={"url": url, "exit": proc.returncode, "error": error})
    return CurlResponse(exit_code=proc.returncode, body=body, http_status=status, error=error)
