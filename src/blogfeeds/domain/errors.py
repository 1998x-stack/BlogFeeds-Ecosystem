"""显式异常层级与稳定 CLI 退出码。

退出码是对外契约，改动必须有回归测试覆盖（``tests/test_cli_contract.py``）。

    0  EXIT_OK               全部信源成功（或合法空 Feed）
    2  EXIT_USAGE            命令行用法错误（未知参数、非法日期、未知 fetcher…）
    3  EXIT_CONFIG           配置错误（环境变量非法、数据目录缺失…）
    4  EXIT_PARTIAL_FAILURE  部分信源失败
    5  EXIT_ALL_FAILED       全部信源失败
    6  EXIT_INTERNAL         未预期内部错误（含存储失败）
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .models import RunReport

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CONFIG = 3
EXIT_PARTIAL_FAILURE = 4
EXIT_ALL_FAILED = 5
EXIT_INTERNAL = 6

#: 全部退出码 -> 人类可读语义（用于 --help 与文档，测试锁定其完整性）
EXIT_CODE_MEANINGS = {
    EXIT_OK: "success",
    EXIT_USAGE: "usage error",
    EXIT_CONFIG: "configuration error",
    EXIT_PARTIAL_FAILURE: "partial source failure",
    EXIT_ALL_FAILED: "all sources failed",
    EXIT_INTERNAL: "internal error",
}


class BlogFeedsError(Exception):
    """本系统所有已知异常的基类。

    携带 ``exit_code``，由 CLI 统一转换为进程退出码，避免散落的 ``sys.exit``。
    """

    exit_code = EXIT_INTERNAL


class CliUsageError(BlogFeedsError):
    """命令行用法错误。"""

    exit_code = EXIT_USAGE


class ConfigError(BlogFeedsError):
    """配置错误：环境变量非法或数据目录不可用。"""

    exit_code = EXIT_CONFIG


class ProxyNotSupportedError(BlogFeedsError):
    """入库路径不支持 HTTP 代理（G38 决策：DIRECT only）。

    为什么不支持：远端代理**自己**解析目标主机，``UrlPolicy`` 校验过的地址就不再是
    实际连接的地址——接上代理等于把 G36 的修复（把已校验地址钉进连接）作废。
    因此 ``BLOG_FEEDS_HTTP_PROXY`` 对入库路径是非空即报错，而不是静默直连。

    退出码是 ``EXIT_CONFIG``（3）：这是配置说错了，不是抓取失败。
    """

    exit_code = EXIT_CONFIG


class SourceRegistryError(BlogFeedsError):
    """信源注册表读取失败（index.md / OPML 损坏）。"""

    exit_code = EXIT_CONFIG


class FetchError(BlogFeedsError):
    """抓取过程中的不可恢复错误（单个信源的失败不算，走 FetchResult）。"""

    exit_code = EXIT_INTERNAL


class StorageError(BlogFeedsError):
    """落盘失败（权限、磁盘、原子替换失败）。"""

    exit_code = EXIT_INTERNAL


class IncompleteIdentityError(BlogFeedsError):
    """条目既无可信 ``external_id`` 也无可用 URL——无法建立稳定身份（gotchas G35）。

    这是**入库层的控制信号**，不是给用户看的错误：:meth:`Repository.ingest_source`
    逐条捻住它，计为 ``skipped_no_identity`` 并继续处理同源其余条目（不建文章、不用标题判重）。
    它若真的逃到 CLI，说明调用方漏了这道拦截，按内部错误（退出码 6）处理。
    """


def exit_code_for(report: RunReport) -> int:
    """把一次运行的汇总结果映射为退出码。

    语义（回归测试锁定）:
      * 有失败且有成功 -> 4
      * 全部失败      -> 5
      * 无失败        -> 0（包含"全部是合法空 Feed"的情况）
      * 无信源        -> 3（配置问题，而不是"全成功"）
    """
    total = getattr(report, "total", 0)
    if total == 0:
        return EXIT_CONFIG
    if not report.failed:
        return EXIT_OK
    if report.succeeded or report.empty:
        return EXIT_PARTIAL_FAILURE
    return EXIT_ALL_FAILED
