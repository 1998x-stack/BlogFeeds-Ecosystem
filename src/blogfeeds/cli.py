"""命令行入口：参数解析、校验与稳定退出码。

设计要点
--------
* 使用 :mod:`argparse` 并**严格**拒绝未知参数；所有非法输入在开始抓取之前报错，
  保证"参数错误绝不会改动数据"（修复 D4）。
* 退出码集中定义在 :mod:`blogfeeds.domain.errors`，本模块只负责映射，不散落 ``sys.exit``。
* stdout 只放人类可读结果；日志一律走 stderr。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import traceback
from typing import List, Optional, Sequence

from . import __version__
from .acquisition import registry
from .domain import errors
from .domain.config import (
    ENV_LOG_FORMAT,
    ENV_LOG_LEVEL,
    ENV_TEST_MODE,
    Settings,
    today_in_beijing,
    validate_date,
)
from .domain.errors import CliUsageError, ConfigError
from .domain.url_policy import UrlPolicy
from .legacy_pipeline import core
from .runtime.logging import configure as configure_logging
from .runtime.logging import get_logger

logger = get_logger("cli")

PROGRAM = "blogfeeds"

#: `--allow-private-networks` 真正生效所需的第二道闸门取值（`BLOG_FEEDS_ENV` 必须等于它）
TEST_MODE_VALUE = "test"

EPILOG = """\
退出码:
  0  成功（含"合法空 Feed"）
  2  命令行用法错误
  3  配置错误
  4  部分信源失败
  5  全部信源失败
  6  内部错误
"""


class _Parser(argparse.ArgumentParser):
    """把 argparse 的用法错误转换为 :class:`CliUsageError`，统一退出码。"""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise CliUsageError(message)


def build_parser() -> argparse.ArgumentParser:  # noqa: PLR0915 - 参数定义集中在一处便于审查
    parser = _Parser(
        prog=PROGRAM,
        description="BlogFeeds-Ecosystem —— 可插拔 RSS 聚合与每日摘要",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--date", metavar="YYYY-MM-DD", help="指定运行日期（默认：北京时间当天）")
    parser.add_argument(
        "--chain", metavar="NAMES", help="逗号分隔的 fetcher 链，例如 direct,proxy_curl"
    )
    parser.add_argument(
        "--build-raw",
        action="store_true",
        help="只重建 combined_raw 与 index.json，不抓取（无任何可重建内容时退出码 3）",
    )
    parser.add_argument("--list-fetchers", action="store_true", help="列出已注册的 fetcher")
    parser.add_argument("--list-sources", action="store_true", help="列出全部信源")
    parser.add_argument(
        "--deterministic",
        action="store_true",
        help="确定性输出：generated_at 固定为运行日期，便于字节级回归",
    )
    parser.add_argument(
        "--log-level",
        metavar="LEVEL",
        help="日志级别 DEBUG/INFO/WARNING/ERROR（覆盖 %s）" % ENV_LOG_LEVEL,
    )
    parser.add_argument(
        "--log-format",
        metavar="FMT",
        choices=("text", "json"),
        help="日志格式（覆盖 %s）" % ENV_LOG_FORMAT,
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    _add_test_only_policy_flag(parser)

    subcommands = parser.add_subparsers(dest="command", metavar="COMMAND")

    sources = subcommands.add_parser(
        "sources", help="信源注册表操作（list/validate/export-opml/migrate）"
    )
    actions = sources.add_subparsers(dest="sources_action", metavar="ACTION")
    actions.required = True
    for name, help_text in (
        ("list", "列出全部信源"),
        ("validate", "校验 config/sources.yaml"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
        _add_test_only_policy_flag(action)
    export = actions.add_parser("export-opml", help="导出 OPML")
    export.add_argument("--out", default=None, help="输出文件；缺省打印到 stdout")
    export.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(export)
    migrate = actions.add_parser("migrate", help="从 feeds.opml + index.md 迁移配置")
    migrate.add_argument("--write", action="store_true", help="实际写入（默认 dry-run）")
    migrate.add_argument("--dry-run", action="store_true", help="只输出报告（默认行为）")
    migrate.add_argument("--opml-out", default=None, help="可选：回写 OPML")
    migrate.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(migrate)
    health = actions.add_parser("health", help="每个信源的运行状态（来自数据库）")
    health.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(health)

    fetch = subcommands.add_parser("fetch", help="执行一轮采集并增量入库")
    fetch.add_argument("--source", default=None, help="逗号分隔的 source_id 子集")
    fetch.add_argument("--retry-failed", action="store_true", help="只重试历史失败/连续失败的源")
    fetch.add_argument("--limit", type=int, default=None, help="最多采集 N 个信源")
    fetch.add_argument("--no-raw", action="store_true", help="不保存原始响应")
    fetch.add_argument(
        "--extract", action="store_true", help="入库后立即提取本轮新增版本的正文（默认不开）"
    )
    fetch.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(fetch)

    extract = subcommands.add_parser("extract", help="正文提取（按待提取队列或指定文章）")
    extract_target = extract.add_mutually_exclusive_group(required=True)
    extract_target.add_argument(
        "--pending", action="store_true", help="提取所有 extraction_status='not_attempted' 的版本"
    )
    extract_target.add_argument(
        "--article", type=int, default=None, metavar="ARTICLE_ID", help="只重提这篇文章的当前版本"
    )
    extract.add_argument("--limit", type=int, default=None, help="--pending 时最多处理 N 条")
    extract.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(extract)

    migrate = subcommands.add_parser("migrate", help="历史数据迁移（legacy Markdown → 数据库）")
    migrate_actions = migrate.add_subparsers(dest="migrate_action", metavar="ACTION")
    migrate_actions.required = True
    migrate_legacy = migrate_actions.add_parser(
        "legacy", help="导入 legacy/ 下的 Markdown 快照（幂等，不伪造发布时间）"
    )
    migrate_legacy.add_argument(
        "--dry-run", action="store_true", help="只报告不写库（在真库影子副本上跑同一套代码）"
    )
    migrate_legacy.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")

    runs = subcommands.add_parser("runs", help="查看运行记录")
    runs_actions = runs.add_subparsers(dest="runs_action", metavar="ACTION")
    runs_actions.required = True
    runs_list = runs_actions.add_parser("list", help="最近的运行")
    runs_list.add_argument("--limit", type=int, default=20)
    runs_list.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    runs_show = runs_actions.add_parser("show", help="查看某次运行的详情")
    runs_show.add_argument("run_id")
    runs_show.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")

    articles = subcommands.add_parser("articles", help="查看文章")
    articles_actions = articles.add_subparsers(dest="articles_action", metavar="ACTION")
    articles_actions.required = True
    articles_list = articles_actions.add_parser("list", help="列出文章")
    articles_list.add_argument("--new", action="store_true", help="只显示本次运行新增")
    articles_list.add_argument("--run", default=None, help="配合 --new 指定 run_id")
    articles_list.add_argument("--source", default=None, help="按信源过滤")
    articles_list.add_argument("--limit", type=int, default=50)
    articles_list.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    articles_audit = articles_actions.add_parser(
        "audit-identity", help="只读审计身份不稳定的存量文章（gotchas G35）"
    )
    articles_audit.add_argument("--limit", type=int, default=20, help="样本条数上限")
    articles_audit.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")

    stats = subcommands.add_parser("stats", help="数据库统计")
    stats.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")

    doctor = subcommands.add_parser("doctor", help="环境/配置/数据库自检")
    doctor.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    _add_test_only_policy_flag(doctor)

    export = subcommands.add_parser("export", help="导出文章")
    export.add_argument("--format", choices=("markdown", "json"), default="markdown")
    export.add_argument("--out", default=None, help="输出文件（缺省打印到 stdout）")
    export.add_argument("--source", default=None, help="按信源过滤")
    export.add_argument("--limit", type=int, default=500)
    return parser


def _add_test_only_policy_flag(parser: argparse.ArgumentParser) -> None:
    """加入"仅测试"的 URL 策略放行开关。

    这个开关会关掉私有/回环/链路本地/云元数据地址检查，因此**不能**只靠它自己生效：
    必须同时有 ``BLOG_FEEDS_ENV=test`` 环境标记，见
    :func:`_require_test_mode_for_private_networks`。
    """
    parser.add_argument(
        "--allow-private-networks",
        action="store_true",
        help="[仅测试] 允许私有/回环地址（需 %s=%s；用于本地 fixture server）"
        % (ENV_TEST_MODE, TEST_MODE_VALUE),
    )


def _require_test_mode_for_private_networks(ns: argparse.Namespace) -> None:
    """`--allow-private-networks` 的双重闸门（显式开关 + 测试环境标记）。

    Raises:
        CliUsageError: 传了开关但环境没有标记为测试环境（退出码 2，抓取开始前就失败）。
    """
    if not bool(getattr(ns, "allow_private_networks", False)):
        return
    marker = (os.environ.get(ENV_TEST_MODE) or "").strip().lower()
    if marker != TEST_MODE_VALUE:
        raise CliUsageError(
            "--allow-private-networks 是仅测试开关，必须同时设置 %s=%s 才生效"
            "（它会关闭私有/回环/链路本地/云元数据地址检查，生产环境不得放宽 SSRF 防护）"
            % (ENV_TEST_MODE, TEST_MODE_VALUE)
        )
    print(
        "%s: 警告: --allow-private-networks 已生效 —— 私有/回环/链路本地/云元数据地址"
        "一律放行，仅限本地 fixture server（%s=%s），绝不可用于生产。"
        % (PROGRAM, ENV_TEST_MODE, marker),
        file=sys.stderr,
    )


def resolve_run_date(raw: Optional[str]) -> str:
    """校验并返回运行日期。命令行传入非法日期按"用法错误"处理（退出码 2）。"""
    if raw is None:
        return today_in_beijing()
    try:
        return validate_date(raw)
    except ConfigError as exc:
        raise CliUsageError(str(exc)) from exc


def parse_chain(raw: Optional[str]) -> Optional[List[str]]:
    """解析 ``--chain`` 参数。"""
    if raw is None:
        return None
    names = [name.strip() for name in raw.split(",") if name.strip()]
    if not names:
        raise CliUsageError("--chain 不能为空")
    return names


def _load_settings(ns: argparse.Namespace, *, tolerate_config_error: bool) -> Optional[Settings]:
    overrides = {}
    if ns.deterministic:
        overrides["deterministic"] = True
    try:
        settings = Settings.from_env()
    except ConfigError:
        if not tolerate_config_error:
            raise
        return None
    if getattr(ns, "log_level", None):
        overrides["log_level"] = ns.log_level.upper()
    if getattr(ns, "log_format", None):
        overrides["log_format"] = ns.log_format.lower()
    return settings.with_overrides(**overrides) if overrides else settings


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 主函数，返回进程退出码。"""
    parser = build_parser()
    try:
        ns = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # --help / --version
        return int(exc.code or 0)
    except CliUsageError as exc:
        print("%s: 用法错误: %s" % (parser.prog, exc), file=sys.stderr)
        print("使用 `%s --help` 查看用法。" % parser.prog, file=sys.stderr)
        return errors.EXIT_USAGE

    try:
        return _dispatch(ns)
    except CliUsageError as exc:
        print("%s: 用法错误: %s" % (parser.prog, exc), file=sys.stderr)
        return errors.EXIT_USAGE
    except ConfigError as exc:
        print("%s: 配置错误: %s" % (parser.prog, exc), file=sys.stderr)
        return errors.EXIT_CONFIG
    except errors.BlogFeedsError as exc:
        print("%s: 失败: %s" % (parser.prog, exc), file=sys.stderr)
        return exc.exit_code
    except Exception:  # pragma: no cover - 兜底，避免裸 traceback 破坏退出码契约
        print("%s: 内部错误" % parser.prog, file=sys.stderr)
        traceback.print_exc()
        return errors.EXIT_INTERNAL


def _dispatch(ns: argparse.Namespace) -> int:
    """按优先级把已解析的参数分发到具体命令。"""
    if getattr(ns, "command", None):
        # 子命令模式：配置错误必须显式暴露（不降级）
        command_settings = _load_settings(ns, tolerate_config_error=False)
        if command_settings is None:  # pragma: no cover - tolerate=False 时不会返回 None
            raise ConfigError("缺少运行所需的配置")
        configure_logging(command_settings.log_level, command_settings.log_format)
        return _dispatch_command(ns, command_settings)

    settings = _load_settings(ns, tolerate_config_error=ns.list_fetchers)
    if settings is not None:
        configure_logging(settings.log_level, settings.log_format)

    if ns.list_fetchers:
        return _cmd_list_fetchers(settings)
    if ns.list_sources:
        return _cmd_list_sources(settings)
    if settings is None:
        # --build-raw / 抓取都必须有合法配置；--list-* 已在上方处理
        raise ConfigError("缺少运行所需的配置")
    # 裸跑 crawl 的 `--allow-private-networks` 与子命令共用同一道双重闸门
    _require_test_mode_for_private_networks(ns)
    if ns.build_raw:
        return _cmd_build_raw(ns, settings)
    return _cmd_crawl(ns, settings)


def _dispatch_command(ns: argparse.Namespace, settings: Settings) -> int:
    """分发子命令（每个子命令只实现真正可用的能力）。"""
    from . import cli_fetch, cli_sources

    # 所有带 `--allow-private-networks` 的子命令都必须先过这道闸门（唯一的拦截点）
    _require_test_mode_for_private_networks(ns)

    if ns.command == "sources":
        action = getattr(ns, "sources_action", None)
        if action == "health":
            return cli_fetch.cmd_sources_health(settings, ns)
        return cli_sources.dispatch(action or "", ns, settings)

    key = (ns.command, getattr(ns, "%s_action" % ns.command, None))
    handler = cli_fetch.DISPATCH.get(key) or cli_fetch.DISPATCH.get((ns.command, None))
    if handler is None:
        raise CliUsageError("未知命令: %s" % ns.command)
    return handler(settings, ns)


def _cmd_list_fetchers(settings: Optional[Settings]) -> int:
    from .acquisition.fetcher import describe_fetchers

    rows = describe_fetchers(settings)
    print("Registered fetchers (in chain order):")
    if not rows:
        print("  <none>")
        return errors.EXIT_INTERNAL
    width = max(len(row["name"]) for row in rows) + 2
    for row in rows:
        print("  %-*s %-9s %s" % (width, row["name"], row["available"], row["description"]))
    return errors.EXIT_OK


def _cmd_list_sources(settings: Optional[Settings]) -> int:
    base_dir = settings.base_dir if settings else None
    sources = registry.all_sources(base_dir)
    print("Total sources: %d" % len(sources))
    width = max([len(source.folder) for source in sources] + [10]) + 2
    for source in sources:
        print("  %-*s %s" % (width, source.folder, source.rss_url))
    logger.info("cli.list_sources", extra={"total": len(sources)})
    return errors.EXIT_OK


def _cmd_build_raw(ns: argparse.Namespace, settings: Settings) -> int:
    """重建派生文件。

    两个 builder 都跳过（既没有 summary 也没有信源目录）时返回 ``EXIT_CONFIG``：
    这是"前置条件缺失"——数据根目录里没有可重建的输入，而不是内部错误，也不是成功。
    """
    run_date = resolve_run_date(ns.date)
    written = core.build_raw_only(settings, run_date)
    if written == 0:
        print(
            "%s: --build-raw 没有可重建的内容（%s 与 index.json 都被跳过），退出码 %d"
            % (PROGRAM, settings.combined_path(run_date).name, errors.EXIT_CONFIG),
            file=sys.stderr,
        )
        return errors.EXIT_CONFIG
    return errors.EXIT_OK


def _cmd_crawl(ns: argparse.Namespace, settings: Settings) -> int:
    run_date = resolve_run_date(ns.date)
    chain = parse_chain(ns.chain)
    if chain is not None:
        from .acquisition.fetcher import validate_chain_names

        validate_chain_names(chain)

    # 与 `feed.py fetch` 同一套策略口径：默认完整生产策略，只有双重闸门通过的测试才放行
    url_policy = UrlPolicy(
        allow_private_networks=bool(getattr(ns, "allow_private_networks", False))
    )

    print("╔══════════════════════════════════════════╗")
    print("║     BlogFeeds-Ecosystem  Daily Crawl     ║")
    print("╚══════════════════════════════════════════╝")
    print("  Date:    %s" % run_date)
    print("  Chain:   %s" % (",".join(chain) if chain else "default"))
    print()

    report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=chain,
            run_date=run_date,
            rebuild_index=True,
            url_policy=url_policy,
        )
    )
    return errors.exit_code_for(report)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
