"""``sources`` 子命令实现（P1-A）。

设计约定
--------
* ``--json`` 时 **stdout 只能是合法 JSON**；人类可读信息全部走 stderr。
* 退出码沿用全局契约（0 成功 / 3 配置错误）。
* 不做"假功能"：只实现真正可用的动作。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .domain import errors
from .domain.config import Settings
from .domain.sources import (
    DEFAULT_CONFIG_RELPATH,
    FeedSource,
    SourceConfigError,
    SourceRegistry,
    dump_yaml,
    export_opml,
    migrate_from_legacy,
)
from .domain.url_policy import UrlPolicy
from .runtime.logging import get_logger

logger = get_logger("cli.sources")


def config_path(settings: Optional[Settings]) -> Path:
    """解析配置文件路径（``BLOG_FEEDS_BASE_DIR`` 下的 ``config/sources.yaml``）。"""
    base = settings.base_dir if settings else Path.cwd()
    return Path(base) / DEFAULT_CONFIG_RELPATH


def load_registry(settings: Optional[Settings], allow_private: bool = False) -> SourceRegistry:
    """加载注册表；文件缺失时给出可执行的修复提示。

    Args:
        allow_private: **仅测试/本地 fixture 使用**。为 True 时允许私有/回环地址。
    """
    path = config_path(settings)
    if not path.is_file():
        raise SourceConfigError(
            ["%s 不存在；请运行 `python3 scripts/migrate_sources.py --write` 生成" % path],
            path,
        )
    return SourceRegistry.load(path, policy=_policy(allow_private))


def _policy(allow_private: bool) -> UrlPolicy:
    """构造 URL 策略。

    生产路径恒为 ``allow_private=False``；本地测试服务器必须通过显式参数放行
    （见 docs/SECURITY_MODEL.md），不得通过环境变量全局削弱。
    """
    return UrlPolicy(allow_private_networks=allow_private)


def _emit(payload: Dict[str, object], as_json: bool, text_lines: Sequence[str]) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for line in text_lines:
            print(line)


def _source_row(source: FeedSource) -> Dict[str, Any]:
    return {
        "source_id": source.source_id,
        "name": source.name,
        "feed_url": source.feed_url,
        "website_url": source.website_url,
        "enabled": source.enabled,
        "language": source.language,
        "categories": list(source.categories),
        "folder": source.folder,
    }


def cmd_list(settings: Optional[Settings], as_json: bool, allow_private: bool = False) -> int:
    """列出全部信源。"""
    registry = load_registry(settings, allow_private=allow_private)
    rows: List[Dict[str, Any]] = [_source_row(s) for s in registry.all()]
    lines = ["Total sources: %d (enabled: %d)" % (len(rows), len(registry.enabled()))]
    width = max([len(r["source_id"]) for r in rows] + [10]) + 2
    for s in registry.all():
        flag = " " if s.enabled else "x"
        lines.append("  %s %-*s %s" % (flag, width, s.source_id, s.feed_url))
    _emit(
        {"ok": True, "count": len(rows), "enabled": len(registry.enabled()), "sources": rows},
        as_json,
        lines,
    )
    return errors.EXIT_OK


def cmd_validate(settings: Optional[Settings], as_json: bool, allow_private: bool = False) -> int:
    """校验配置文件（含 URL 安全策略）。"""
    path = config_path(settings)
    problems: List[str] = []
    registry: Optional[SourceRegistry] = None
    try:
        registry = SourceRegistry.load(path, policy=_policy(allow_private))
    except SourceConfigError as exc:
        problems = list(exc.problems)

    count = len(registry.all()) if registry is not None else 0
    enabled = len(registry.enabled()) if registry is not None else 0
    payload: Dict[str, object] = {
        "ok": not problems,
        "config": str(path),
        "count": count,
        "enabled": enabled,
        "problems": problems,
    }
    lines = ["config: %s" % path]
    if problems:
        lines.append("结果: 失败（%d 个问题）" % len(problems))
        lines.extend("  - %s" % p for p in problems)
    else:
        lines.append("结果: 通过（%d 个信源）" % count)
    _emit(payload, as_json, lines)
    return errors.EXIT_OK if not problems else errors.EXIT_CONFIG


def cmd_export_opml(
    settings: Optional[Settings], as_json: bool, out: Optional[str], allow_private: bool = False
) -> int:
    """把注册表导出为 OPML。"""
    registry = load_registry(settings, allow_private=allow_private)
    text = export_opml(registry.all())
    if out:
        Path(out).write_text(text, encoding="utf-8")
        logger.info("sources.exported", extra={"path": out, "count": len(registry)})
    _emit(
        {"ok": True, "count": len(registry), "path": out, "opml": None if out else text},
        as_json,
        ["已导出 %d 个信源到 %s" % (len(registry), out)] if out else [text],
    )
    return errors.EXIT_OK


def cmd_migrate(
    settings: Optional[Settings],
    as_json: bool,
    write: bool,
    opml_out: Optional[str],
    allow_private: bool = False,
) -> int:
    """从历史资产（feeds.opml + index.md）迁移到 config/sources.yaml。"""
    base = settings.base_dir if settings else Path.cwd()
    sources, report = migrate_from_legacy(base, policy=_policy(allow_private))
    path = config_path(settings)

    if not sources:
        # 迁移结果为空必须显式失败：否则就是"静默丢源"
        problems = list(report.url_conflicts) or ["未从历史资产中发现任何有效信源"]
        raise SourceConfigError(problems, base / "feeds.opml")

    existing: List[Tuple[str, str]] = []
    if path.is_file():
        try:
            existing = [
                (s.source_id, s.feed_url)
                for s in SourceRegistry.load(path, policy=_policy(allow_private)).all()
            ]
        except SourceConfigError:
            existing = []
    new: List[Tuple[str, str]] = [(s.source_id, s.feed_url) for s in sources]
    idempotent = existing == new

    written = False
    if write and not idempotent:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_yaml(sources), encoding="utf-8")
        written = True
    if write and opml_out:
        Path(opml_out).write_text(export_opml(sources), encoding="utf-8")

    payload = {
        "ok": True,
        "dry_run": not write,
        "idempotent": idempotent,
        "written": written,
        "config": str(path),
        "source_count": len(sources),
        "report": report.as_dict(),
    }
    lines = [
        "迁移报告: OPML=%d index.md=%d merged=%d"
        % (report.opml_count, report.index_md_count, report.merged_count),
        "幂等: %s  写入: %s" % ("是" if idempotent else "否", "是" if written else "否"),
    ]
    lines.extend("  URL 冲突: %s" % c for c in report.url_conflicts)
    _emit(payload, as_json, lines)
    return errors.EXIT_OK


def dispatch(action: str, ns: argparse.Namespace, settings: Optional[Settings]) -> int:
    """按子命令分发。"""
    as_json = bool(getattr(ns, "json", False))
    try:
        allow_private = bool(getattr(ns, "allow_private_networks", False))
        if action == "list":
            return cmd_list(settings, as_json, allow_private)
        if action == "validate":
            return cmd_validate(settings, as_json, allow_private)
        if action == "export-opml":
            return cmd_export_opml(settings, as_json, getattr(ns, "out", None), allow_private)
        if action == "migrate":
            return cmd_migrate(
                settings,
                as_json,
                getattr(ns, "write", False),
                getattr(ns, "opml_out", None),
                allow_private,
            )
    except SourceConfigError as exc:
        payload = {"ok": False, "problems": list(exc.problems)}
        if as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return exc.exit_code
    raise errors.CliUsageError("未知的 sources 子命令: %s" % action)
