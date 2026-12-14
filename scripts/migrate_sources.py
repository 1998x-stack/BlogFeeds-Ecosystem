#!/usr/bin/env python3
"""从历史资产迁移生成 `config/sources.yaml`（P1-A）。

用法
----
    python3 scripts/migrate_sources.py --dry-run          # 只打印审计报告，不写文件
    python3 scripts/migrate_sources.py --write            # 写入 config/sources.yaml
    python3 scripts/migrate_sources.py --write --opml-out feeds.opml   # 同时回写 OPML

特性
----
* **幂等**：若现有配置与迁移结果一致（同样的 source_id/feed_url 顺序），不重写文件。
* **不静默覆盖**：URL 冲突、只存在于一侧、重复 URL 都会打印进报告。
* **保留全部信源**：迁移结果默认 enabled=True，不丢弃任何条目。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from blogfeeds.domain.sources import (  # noqa: E402
    DEFAULT_CONFIG_RELPATH,
    SourceRegistry,
    dump_yaml,
    export_opml,
    migrate_from_legacy,
)
from blogfeeds.domain.url_policy import UrlPolicy  # noqa: E402


def _existing_pairs(path: Path) -> list:
    if not path.is_file():
        return []
    try:
        registry = SourceRegistry.load(path, policy=UrlPolicy())
    except Exception:
        return []
    return [(s.source_id, s.feed_url) for s in registry.all()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="迁移历史信源到 config/sources.yaml")
    parser.add_argument("--base-dir", default=str(REPO_ROOT), help="仓库根目录")
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / DEFAULT_CONFIG_RELPATH),
        help="输出配置文件（默认 config/sources.yaml）",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只输出报告，不写文件（默认行为）")
    mode.add_argument("--write", action="store_true", help="实际写入文件")
    parser.add_argument("--opml-out", default=None, help="可选：把迁移结果回写为该 OPML 文件")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出报告")
    ns = parser.parse_args(argv)

    base = Path(ns.base_dir).resolve()
    out = Path(ns.out).resolve()
    sources, report = migrate_from_legacy(base)

    existing = _existing_pairs(out)
    new_pairs = [(s.source_id, s.feed_url) for s in sources]
    idempotent = existing == new_pairs

    payload = {
        "base_dir": str(base),
        "out": str(out),
        "dry_run": not ns.write,
        "idempotent": idempotent,
        "source_count": len(sources),
        "report": report.as_dict(),
    }

    if ns.write and not idempotent:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(dump_yaml(sources), encoding="utf-8")
        payload["written"] = True
    else:
        payload["written"] = False

    if ns.opml_out and ns.write:
        Path(ns.opml_out).write_text(export_opml(sources), encoding="utf-8")
        payload["opml_written"] = ns.opml_out

    if ns.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("迁移报告")
        print("  OPML 条目      : %d" % report.opml_count)
        print("  index.md 信源  : %d" % report.index_md_count)
        print("  合并后信源     : %d" % report.merged_count)
        print("  已存在配置一致 : %s" % ("是（幂等，不重写）" if idempotent else "否"))
        print("  URL 冲突       : %d" % len(report.url_conflicts))
        for item in report.url_conflicts:
            print("    - %s" % item)
        if report.only_in_opml:
            print("  仅存在于 OPML  : %s" % ", ".join(report.only_in_opml))
        if report.only_in_index_md:
            print("  仅存在于 index : %s" % ", ".join(report.only_in_index_md))
        if report.duplicate_urls:
            print("  重复 URL       : %s" % "; ".join(report.duplicate_urls))
        print("  写入           : %s" % ("是" if payload["written"] else "否（dry-run 或已一致）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
