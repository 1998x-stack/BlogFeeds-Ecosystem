#!/usr/bin/env python3
"""把历史数据迁入 ``legacy/``（tracked，零丢失）—— P2-A Task 2。

迁移内容
--------
* 92 个信源数据目录 ``{folder}/`` → ``legacy/sources/{folder}/``：**整目录**移动，
  因此 ``index.md``、``Daily/summary_*.md``、``crawler.py`` 一个不少；
* 根目录的历史运行期产物 → ``legacy/``：``feeds.opml``、``index.json``、
  ``index.json.bak-*``、``combined_raw_*.md``。

零丢失证明
----------
所有移动都用 ``git mv``：git 只改索引里的路径，文件内容逐字节不变，别名历史可追溯；脚本
不删除任何文件。移动前先按 Task 1 的基线 ``docs/evidence/P2/inventory-before.json``
预校验当前内容，移动后再对 ``legacy/`` 下受 git 跟踪的文件重新计算 sha256，写成
``legacy/MANIFEST.json``，并与同一基线逐路径比对：缺失、多出、摘要不符都会逐条列出并以
退出码 ``1`` 结束（此时不写清单，交人工核对，绝不留下"看起来通过"的假清单）。

清单只覆盖**受版本控制**的文件：``__pycache__`` 之类本地产物不进清单，否则换一台机器
就会因为缺少这些文件而误报丢失。``MANIFEST.json`` 自身也不能入清单（无法包含自己的摘要）。

用法::

    python3 scripts/migrate_legacy_assets.py --dry-run    # 只打印计划 + 预校验，不改文件
    python3 scripts/migrate_legacy_assets.py --write      # 执行迁移（可重入）
    python3 scripts/migrate_legacy_assets.py --write      # 第二次：输出 no-op，不改动任何文件
    python3 scripts/migrate_legacy_assets.py --report-crawlers docs/evidence/P2/crawler-removal.json

三种模式互斥。退出码：``0`` 成功或 no-op；``1`` 与基线不一致、状态不自洽或 git 操作失败。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from audit_repository import find_references  # noqa: E402

# 归档目录的唯一定义在 ``blogfeeds.domain.config``：迁移脚本与运行期必须指向同一处
from blogfeeds.domain.config import LEGACY_ROOT, LEGACY_SOURCES_SUBDIR  # noqa: E402

#: 清单键里信源数据的前缀（相对 ``legacy/``，即 ``sources/{folder}/…``）。
_SOURCES_KEY_PREFIX = LEGACY_SOURCES_SUBDIR + "/"

#: ``git mv`` 的目标目录（相对仓库根目录）：``legacy/sources``。
_GIT_SOURCES_DIR = "%s/%s" % (LEGACY_ROOT.as_posix(), LEGACY_SOURCES_SUBDIR)

#: 清单文件名（位于 ``legacy/`` 内）。
LEGACY_MANIFEST_NAME = "MANIFEST.json"

#: Task 1 迁移前基线（相对仓库根目录）。
BASELINE_INVENTORY = Path("docs/evidence/P2/inventory-before.json")

#: 信源注册表（用于交叉核对信源目录集合，防止漏移或多移）。
SOURCE_CONFIG = Path("config/sources.yaml")

#: 根目录待归档的历史运行期产物范围（与 ``audit_repository._RUNTIME_PATTERNS`` 一致）。
_ROOT_ASSET_PATTERNS = ("index.json", "index.json.bak*", "combined_raw_*.md", "feeds.opml")

#: sha256 分块读取的块大小（1 MiB）：大文件不整体载入内存。
_HASH_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class MigrationPlan:
    """一次迁移的计划：待移动的信源目录名与根目录历史产物名（均相对仓库根目录）。"""

    source_folders: Tuple[str, ...]
    root_assets: Tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        """根目录已无待迁移资产（迁移完成或尚未开始）。"""
        return not self.source_folders and not self.root_assets


def sha256_file(path: Path) -> str:
    """分块计算文件的 sha256（十六进制小写）。

    Args:
        path: 文件路径。

    Returns:
        64 字符的十六进制摘要。
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tracked_files(root: Path, *paths: str) -> List[str]:
    """返回 ``root`` 下受 git 跟踪的文件（相对 ``root`` 的 POSIX 路径，升序）。

    Args:
        root: 仓库根目录（或其子目录）。
        paths: git pathspec；为空时取 ``"."``。

    Returns:
        跟踪文件路径列表；未跟踪的本地产物不会出现。
    """
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *(paths or (".",))],
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted(entry for entry in result.stdout.split("\0") if entry)


def legacy_manifest(root: Path) -> Dict[str, str]:
    """对 ``root``（即 ``legacy/``）下受 git 跟踪的文件计算 sha256。

    Args:
        root: 历史数据归档目录（``LEGACY_ROOT`` 的绝对路径）。

    Returns:
        相对 ``root`` 的 POSIX 路径 → sha256，按路径升序；``MANIFEST.json`` 自身除外。
    """
    manifest: Dict[str, str] = {}
    for rel_path in tracked_files(root):
        if rel_path == LEGACY_MANIFEST_NAME:  # 清单不能包含自己的摘要
            continue
        manifest[rel_path] = sha256_file(root / rel_path)
    return manifest


def discover_source_folders(root: Path) -> Tuple[str, ...]:
    """返回 ``root`` 下直接含 ``index.md`` 的顶层目录名（升序）。

    判定与 ``registry.load_from_index_md`` 一致：``index.md`` 是每个信源的入口文档，
    据此可确定"这个目录整体都是历史信源数据"。

    Args:
        root: 仓库根目录。

    Returns:
        信源目录名元组。
    """
    return tuple(
        sorted(
            entry.name
            for entry in root.iterdir()
            if entry.is_dir() and (entry / "index.md").is_file()
        )
    )


def discover_root_assets(root: Path) -> Tuple[str, ...]:
    """返回根目录下待归档的历史运行期产物文件名（升序）。

    Args:
        root: 仓库根目录。

    Returns:
        命中 :data:`_ROOT_ASSET_PATTERNS` 的文件名元组。
    """
    return tuple(
        sorted(
            entry.name
            for entry in root.iterdir()
            if entry.is_file()
            and any(fnmatch(entry.name, pattern) for pattern in _ROOT_ASSET_PATTERNS)
        )
    )


def build_plan(root: Path) -> MigrationPlan:
    """扫描根目录，生成迁移计划（只读）。

    Args:
        root: 仓库根目录。

    Returns:
        待移动的信源目录与根目录历史产物。
    """
    return MigrationPlan(
        source_folders=discover_source_folders(root),
        root_assets=discover_root_assets(root),
    )


def config_source_folders(root: Path) -> List[str]:
    """读取 ``config/sources.yaml`` 中登记的信源 ``folder`` 列表（升序）。

    Args:
        root: 仓库根目录。

    Returns:
        注册表里的 folder 名列表；文件缺失时返回空列表。
    """
    path = root / SOURCE_CONFIG
    if not path.is_file():
        return []
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return sorted(str(entry["folder"]) for entry in payload.get("sources", []))


def load_baseline(path: Path) -> Dict[str, str]:
    """读取 Task 1 的 inventory 报告，返回 ``path`` → ``sha256``。

    Args:
        path: ``inventory-before.json`` 路径。

    Returns:
        迁移前每条记录的路径与摘要。
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {record["path"]: record["sha256"] for record in payload["records"]}


def expected_manifest(
    baseline: Dict[str, str], folders: Sequence[str], assets: Sequence[str]
) -> Dict[str, str]:
    """把迁移前基线映射成"迁移后应有的清单"（键为相对 ``legacy/`` 的路径）。

    ``{folder}/…`` 的记录迁移后变成 ``sources/{folder}/…``；根目录历史产物同名移入
    ``legacy/``，键不变。

    Args:
        baseline: 迁移前 ``path`` → ``sha256``。
        folders: 参与迁移的信源目录名。
        assets: 参与迁移的根目录历史产物名。

    Returns:
        期望的 ``legacy/MANIFEST.json`` 内容。
    """
    source_folders = set(folders)
    asset_names = set(assets)
    expected: Dict[str, str] = {}
    for rel_path, digest in baseline.items():
        top, _, _rest = rel_path.partition("/")
        if top in source_folders:
            expected[_SOURCES_KEY_PREFIX + rel_path] = digest
        elif rel_path in asset_names:
            expected[rel_path] = digest
    return expected


def current_manifest(root: Path, folders: Sequence[str], assets: Sequence[str]) -> Dict[str, str]:
    """按"迁移后路径"命名，给迁移前位置上的跟踪文件算 sha256（``--dry-run`` 预校验用）。

    Args:
        root: 仓库根目录。
        folders: 待迁移的信源目录名。
        assets: 待迁移的根目录历史产物名。

    Returns:
        迁移后应有的清单内容（此时尚未移动任何文件）。
    """
    snapshot: Dict[str, str] = {}
    for rel_path in tracked_files(root, *folders):
        snapshot[_SOURCES_KEY_PREFIX + rel_path] = sha256_file(root / rel_path)
    for name in assets:
        snapshot[name] = sha256_file(root / name)
    return snapshot


def diff_manifests(actual: Dict[str, str], expected: Dict[str, str]) -> List[str]:
    """比较实际清单与期望清单，返回逐条可读的差异说明（空列表表示完全一致）。

    Args:
        actual: 实际算出的清单。
        expected: 基线推导出的清单。

    Returns:
        差异说明列表：缺失、多出、摘要不符，各按路径升序。
    """
    problems = ["基线有、迁移后缺失: %s" % path for path in sorted(set(expected) - set(actual))]
    problems += [
        "迁移后多出（基线未记录）: %s" % path for path in sorted(set(actual) - set(expected))
    ]
    problems += [
        "sha256 与基线不符: %s" % path
        for path in sorted(set(actual) & set(expected))
        if actual[path] != expected[path]
    ]
    return problems


def registry_mismatch(root: Path, folders: Sequence[str]) -> List[str]:
    """核对根目录信源目录与 ``config/sources.yaml`` 是否一一对应。

    Args:
        root: 仓库根目录。
        folders: 扫描到的信源目录名。

    Returns:
        差异说明列表；空列表表示集合完全一致。
    """
    registered = set(config_source_folders(root))
    if not registered:
        return ["%s 缺失或没有登记任何信源，无法交叉核对" % SOURCE_CONFIG]
    problems = ["注册表有、目录缺失: %s" % name for name in sorted(registered - set(folders))]
    problems += ["目录存在、注册表未登记: %s" % name for name in sorted(set(folders) - registered)]
    return problems


def _git_mv(root: Path, source: str, destination: str) -> None:
    """用 ``git mv`` 移动一个路径（保留文件内容与历史）。

    Args:
        root: 仓库根目录。
        source: 源路径（相对 ``root``）。
        destination: 目标路径（相对 ``root``）；父目录会被创建。
    """
    (root / destination).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(root), "mv", source, destination],
        capture_output=True,
        text=True,
        check=True,
    )


def _describe_plan(plan: MigrationPlan) -> List[str]:
    """把计划渲染成逐行命令预览（供 ``--dry-run`` 与 ``--write`` 共用）。"""
    lines = [
        "计划: %d 个信源目录 -> %s/" % (len(plan.source_folders), _GIT_SOURCES_DIR),
    ]
    lines += [
        "  git mv %s %s" % (name, _GIT_SOURCES_DIR + "/" + name) for name in plan.source_folders
    ]
    lines += ["计划: %d 个根目录历史产物 -> %s/" % (len(plan.root_assets), LEGACY_ROOT.as_posix())]
    lines += [
        "  git mv %s %s" % (name, LEGACY_ROOT.as_posix() + "/" + name) for name in plan.root_assets
    ]
    return lines


def _emit_problems(problems: Sequence[str]) -> None:
    """把差异说明写到 stderr（stdout 只留结论，便于脚本消费）。"""
    for problem in problems:
        print("  %s" % problem, file=sys.stderr)


def _dry_run(root: Path, plan: MigrationPlan) -> int:
    """打印计划并做迁移前预校验，不写入任何文件。"""
    for line in _describe_plan(plan):
        print(line)
    if plan.is_empty:
        print("no-op: 根目录已无待迁移资产")
        return 0

    expected = expected_manifest(
        load_baseline(root / BASELINE_INVENTORY), plan.source_folders, plan.root_assets
    )
    problems = registry_mismatch(root, plan.source_folders)
    problems += diff_manifests(
        current_manifest(root, plan.source_folders, plan.root_assets), expected
    )
    if problems:
        print("dry-run: 基线预校验失败（%d 项）" % len(problems))
        _emit_problems(problems)
        return 1
    print("dry-run: 基线预校验通过（%d 个文件 sha256 一致），未改动任何文件" % len(expected))
    return 0


def _write(root: Path, plan: MigrationPlan) -> int:
    """执行迁移：预校验 → ``git mv`` → 重算清单并与基线比对 → 写 ``MANIFEST.json``。"""
    manifest_path = root / LEGACY_ROOT / LEGACY_MANIFEST_NAME
    if plan.is_empty:
        if manifest_path.is_file():
            print(
                "no-op: %s 已存在且根目录无待迁移资产，未改动任何文件"
                % (LEGACY_ROOT / LEGACY_MANIFEST_NAME).as_posix()
            )
            return 0
        print(
            "错误: 根目录已无待迁移资产，但 %s 不存在；请人工确认后重跑迁移"
            % manifest_path.as_posix(),
            file=sys.stderr,
        )
        return 1

    baseline = load_baseline(root / BASELINE_INVENTORY)
    expected = expected_manifest(baseline, plan.source_folders, plan.root_assets)
    problems = registry_mismatch(root, plan.source_folders)
    problems += diff_manifests(
        current_manifest(root, plan.source_folders, plan.root_assets), expected
    )
    if problems:  # 先验后搬：内容已经和基线不符时不动任何文件
        print("abort: 迁移前预校验失败（%d 项），未改动任何文件" % len(problems))
        _emit_problems(problems)
        return 1

    for line in _describe_plan(plan):
        print(line)
    for name in plan.source_folders:
        _git_mv(root, name, "%s/%s" % (_GIT_SOURCES_DIR, name))
    for name in plan.root_assets:
        _git_mv(root, name, "%s/%s" % (LEGACY_ROOT.as_posix(), name))

    manifest = legacy_manifest(root / LEGACY_ROOT)
    problems = diff_manifests(manifest, expected)
    if problems:  # 已移动的文件内容与基线不符：不写清单，交人工核对
        print("错误: 迁移后核对失败（%d 项），未写 %s" % (len(problems), LEGACY_MANIFEST_NAME))
        _emit_problems(problems)
        return 1

    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        "wrote %s: %d 个文件，%d 项 sha256 与 inventory-before 一致"
        % (manifest_path.as_posix(), len(manifest), len(expected))
    )
    return 0


def git_head(root: Path) -> str:
    """返回 ``root`` 所在仓库的 HEAD sha；不可用（非 git 仓库、无子进程）时返回 ``unknown``。

    Args:
        root: 仓库根目录。

    Returns:
        40 位提交 sha，或 ``"unknown"``。
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return result.stdout.strip() or "unknown"


def crawler_report(root: Path) -> Dict[str, Any]:
    """汇总 ``legacy/sources/*/crawler.py`` 的删除前证据（Task 3 使用）。

    Args:
        root: 仓库根目录。

    Returns:
        ``head`` / ``generated_at``（证据是在哪个提交、什么时候产出的）、
        ``total``（crawler 数量）、``sources_covered_in_registry``（已被注册表覆盖的数量）、
        ``referenced_by``（被仓库内其它文件引用到的 crawler 路径，应为空）、
        ``sha256``（每项含 ``folder`` / ``path`` / ``sha256``）。
    """
    sources_dir = root / LEGACY_ROOT / LEGACY_SOURCES_SUBDIR
    registered = set(config_source_folders(root))
    references = find_references(root)
    entries: List[Dict[str, str]] = [
        {
            "folder": path.parent.name,
            "path": path.relative_to(root).as_posix(),
            "sha256": sha256_file(path),
        }
        for path in sorted(sources_dir.glob("*/crawler.py"))
    ]
    return {
        "head": git_head(root),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total": len(entries),
        "sources_covered_in_registry": sum(1 for entry in entries if entry["folder"] in registered),
        "referenced_by": [entry["path"] for entry in entries if references.get(entry["path"], 0)],
        "sha256": entries,
    }


def _report_crawlers(root: Path, out_path: Path) -> int:
    """写出 crawler 删除前证据 JSON。"""
    report = crawler_report(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        "crawler report -> %s: total=%d covered_in_registry=%d referenced=%d"
        % (
            out_path,
            report["total"],
            report["sources_covered_in_registry"],
            len(report["referenced_by"]),
        )
    )
    return 0


def main(argv: Optional[Sequence[str]] = None, root: Optional[Path] = None) -> int:
    """CLI 入口：``--dry-run`` / ``--write`` / ``--report-crawlers`` 三选一。

    Args:
        argv: 命令行参数（默认取 ``sys.argv[1:]``）。
        root: 仓库根目录（默认取本文件所在仓库，便于测试注入临时仓库）。

    Returns:
        进程退出码：``0`` 成功或 no-op；``1`` 与基线不一致或状态不自洽。
    """
    parser = argparse.ArgumentParser(description="把历史数据迁入 legacy/（git mv + sha256 清单）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="只打印计划并预校验，不改动文件")
    group.add_argument("--write", action="store_true", help="执行迁移（可重入，幂等）")
    group.add_argument(
        "--report-crawlers",
        metavar="PATH",
        default=None,
        help="只读：把 legacy/sources/*/crawler.py 的证据写成 JSON",
    )
    arguments = parser.parse_args(argv)
    repo_root = Path(root) if root is not None else REPO_ROOT

    try:
        if arguments.report_crawlers is not None:
            return _report_crawlers(repo_root, Path(arguments.report_crawlers))
        plan = build_plan(repo_root)
        return _dry_run(repo_root, plan) if arguments.dry_run else _write(repo_root, plan)
    except subprocess.CalledProcessError as exc:
        print("错误: git 命令失败: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
