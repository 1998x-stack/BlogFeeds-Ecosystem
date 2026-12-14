#!/usr/bin/env python3
"""只读仓库 inventory 审计（P2-A 仓库治理的迁移前基线）。

对一个工作树做**只读**盘点：每个文件给出 ``category``、``size_bytes``、``sha256``、
``status``、``references``、``migration_target``、``recommended_action``、``reason``，
并汇总总量、分类分布、重复文件、空文件与 ``UNKNOWN`` 清单。
脚本唯一的写操作是 ``--json`` / ``--csv`` 指定的报告文件，
不会创建、修改或删除被审计仓库中的任何文件。

用法::

    python3 scripts/audit_repository.py --json docs/evidence/P2/inventory-before.json
    python3 scripts/audit_repository.py --json /tmp/inv.json --csv /tmp/inv.csv

退出码：``0`` 表示没有 ``UNKNOWN``；``1`` 表示存在 ``UNKNOWN``（必须人工判定，禁止自动删除）。

判定规则
--------
``status`` 按以下顺序判定（先命中者生效）：

* ``LEGACY``：位于 ``legacy/`` 归档目录，或属于仓库根目录下的**信源数据目录**
  （直接含 ``index.md`` 的顶层目录，如 ``antirez.com/``）—— 历史数据，只读保留。
  这两个目录整体迁移，即使被历史文档提及也仍是历史数据，因此先于 ``ACTIVE`` 判定。
* ``ACTIVE``：至少 1 处 import 或文本引用。
* ``UNUSED``：0 字节空文件。
* ``UNKNOWN``：以上都不成立 —— 归属无法确定，**绝不**默认 ``UNUSED``。

信源数据目录不写死列表：判定时读取根目录下哪些顶层目录含 ``index.md``。迁移前数据位于
``{blog}/…``，迁移后位于 ``legacy/…``，两条分支都判 ``LEGACY``，因此迁移前后的 inventory
可以对照。

本脚本自己生成的 inventory 报告（``docs/evidence/inventory-*.json|csv``）不参与盘点，
而是列在报告的 ``excluded_generated`` 中，保证重复采集幂等。

``recommended_action`` 取值：``keep`` / ``archive`` / ``delete_candidate`` / ``manual_review``。

``migration_target`` 是该类别文件在 P2-A 迁移后的规范目录；空字符串表示"已经在规范
目录内"、"按根目录白名单原地保留"或"无固定去处，需人工决定"。
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, fields
from fnmatch import fnmatch
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: sha256 分块读取的块大小（1 MiB）：大文件不整体载入内存。
_HASH_CHUNK_BYTES = 1024 * 1024

#: 扫描时整目录跳过。前 5 项是审计要求（VCS / 虚拟环境 / 字节码缓存 / 运行时数据 /
#: 前端依赖）；其余是工具缓存与 gitignored 的 SDD 工作区 —— 它们会随本地运行变化，
#: 计入会让"迁移前/后"基线被本地产物污染。
_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "__pycache__",
        "data",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".superpowers",
    }
)

#: 扫描时跳过的本地产物文件名模式（与 ``.gitignore`` 的"本地产物"规则一致）：
#: 覆盖率库 / 日志 / 本地 SQLite 每次运行都会变，不属于仓库内容。
#: ``.gitignore`` 明确要求保留的仓库资产（92 个信源目录、``combined_raw_*.md``、
#: ``index.json``、``feeds.opml``）不在此列，仍然参与盘点。
_SKIP_FILE_PATTERNS = (
    ".coverage",
    "coverage.xml",
    "junit.xml",
    ".DS_Store",
    "*.log",
    "*.db",
    "*.db-wal",
    "*.db-shm",
)

#: 本脚本自身产出的 inventory 报告：``docs/evidence/`` 下 basename 命中 ``inventory-*`` 的
#: ``.json`` / ``.csv``。这些文件正文里含树内每一个文件路径，若参与扫描就会“给自己作证”：
#: 一次采集后全部文件都被文本引用命中而变成 ``ACTIVE``，基线因此失真且无法重现。
#: 它们不静默消失，而是列入报告的 ``excluded_generated``。
_GENERATED_REPORT_DIR = "docs/evidence/"
_GENERATED_REPORT_PATTERNS = ("inventory-*.json", "inventory-*.csv")

#: 前缀 → category。顺序即优先级（``docs/evidence`` 必须先于 ``docs/``）。
_PREFIX_CATEGORIES = (
    ("legacy/", "LEGACY_DATA"),
    (".github/", "CI"),
    ("src/", "SOURCE"),
    ("tests/", "TEST"),
    ("docs/evidence/", "EVALUATION"),
    ("evaluation/", "EVALUATION"),
    ("docs/", "DOC"),
    ("scripts/", "SCRIPT"),
    ("deploy/", "DEPLOY"),
    ("config/", "CONFIG"),
    ("data/", "RUNTIME"),
)

#: 前端资源目录（P3 起 ``blogfeeds serve`` 的模板与静态资源）。
_FRONTEND_DIRS = frozenset({"frontend", "web", "static", "templates"})

#: 已纳入治理的顶层目录；不在此列的顶层目录视为历史抓取归档（92 个信源目录）。
_KNOWN_TOP_DIRS = (
    frozenset(
        {
            "src",
            "tests",
            "docs",
            "scripts",
            "config",
            "data",
            "evaluation",
            "deploy",
            ".github",
            "legacy",
        }
    )
    | _FRONTEND_DIRS
)

#: 历史运行期 / 导出产物的文件名模式（P2-A 迁移时进入 ``legacy/``）。
_RUNTIME_PATTERNS = ("index.json", "index.json.bak*", "combined_raw_*.md", "feeds.opml")

#: 按惯例留在仓库根目录的文件（P2-A 根目录白名单）—— 迁移目标为空。
_ROOT_KEEP_NAMES = frozenset(
    {
        "README.md",
        "AGENTS.md",
        "CHANGELOG.md",
        "LICENSE",
        "pyproject.toml",
        "uv.lock",
        ".env.example",
        ".gitignore",
        "feed.py",
    }
)

#: 部署 / 环境引导脚本（P2-A 迁至 ``scripts/``）。
_DEPLOY_NAMES = frozenset({"setup.sh"})

#: 配置文件后缀与文件名。
_CONFIG_SUFFIXES = (".toml", ".yaml", ".yml", ".ini", ".cfg", ".opml", ".lock")
_CONFIG_NAMES = frozenset({"requirements.txt", ".env.example"})

#: category → 迁移后的规范目录；``""`` 表示无需迁移或需人工决定。
#: 配置文件没有统一迁移目标：根目录白名单里的 pyproject.toml / uv.lock 原地保留，
#: ``config/`` 下的 yaml 也已在规范位置。
_MIGRATION_TARGETS = {
    "SOURCE": "src/blogfeeds/",
    "FRONTEND": "web/",
    "CONFIG": "",
    "RUNTIME": "legacy/",
    "TEST": "tests/",
    "EVALUATION": "docs/evidence/",
    "SCRIPT": "scripts/",
    "DOC": "docs/",
    "DEPLOY": "scripts/",
    "CI": ".github/workflows/",
    "LEGACY_DATA": "legacy/sources/",
    "ROOT_FILE": "",
}

#: status → 建议动作。
_RECOMMENDED_ACTIONS = {
    "ACTIVE": "keep",
    "LEGACY": "archive",
    "UNUSED": "delete_candidate",
    "UNKNOWN": "manual_review",
}


@dataclass(frozen=True)
class FileRecord:
    """单个文件的 inventory 记录。``path`` 为相对仓库根目录的 POSIX 路径。"""

    path: str
    category: str
    size_bytes: int
    sha256: str
    status: str
    references: int
    migration_target: str
    recommended_action: str
    reason: str


def classify(path: str) -> str:
    """按路径判定文件的类别。

    只依赖路径字符串（不访问文件系统），因此对已规划但尚不存在的目录同样可判定。

    Args:
        path: 相对仓库根目录的 POSIX 路径，例如 ``"src/blogfeeds/cli.py"``。

    Returns:
        ``SOURCE`` / ``FRONTEND`` / ``CONFIG`` / ``RUNTIME`` / ``TEST`` / ``EVALUATION`` /
        ``SCRIPT`` / ``DOC`` / ``DEPLOY`` / ``CI`` / ``LEGACY_DATA`` / ``ROOT_FILE`` 之一。
    """
    for prefix, category in _PREFIX_CATEGORIES:
        if path.startswith(prefix):
            return category

    parts = path.split("/")
    if len(parts) > 1:  # 有上级目录：先看顶层目录归属
        if parts[0] in _FRONTEND_DIRS:
            return "FRONTEND"
        if parts[0] not in _KNOWN_TOP_DIRS:
            # 顶层出现治理清单之外的目录：92 个信源的历史抓取归档
            return "LEGACY_DATA"
    return _classify_by_name(parts[-1])


def _classify_by_name(name: str) -> str:
    """按文件名判定根目录文件（或已知目录内文件）的类别。"""
    if any(fnmatch(name, pattern) for pattern in _RUNTIME_PATTERNS):
        return "RUNTIME"
    if name in _DEPLOY_NAMES:
        return "DEPLOY"
    if name in _CONFIG_NAMES or name.endswith(_CONFIG_SUFFIXES):
        return "CONFIG"
    if name.endswith(".md"):
        return "DOC"  # 根目录文档（README / 设计报告 / 开发记录）
    return "ROOT_FILE"


def _is_generated_report(path: str) -> bool:
    """判断路径是否为本脚本自己生成的 inventory 报告。

    这类报告不参与盘点，只列在报告的 ``excluded_generated``。
    """
    if not path.startswith(_GENERATED_REPORT_DIR):
        return False
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch(name, pattern) for pattern in _GENERATED_REPORT_PATTERNS)


def _walk_files(root: Path) -> tuple[list[str], list[str]]:
    """把 ``root`` 下的文件分成 (参与盘点的路径, 被排除的自生成报告路径)，均按字典序排列。

    两者都跳过缓存目录（``_SKIP_DIR_NAMES``）、本地生产物（``_SKIP_FILE_PATTERNS``）
    和非普通文件（如断链符号链接）。
    """
    included: list[str] = []
    excluded: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in _SKIP_DIR_NAMES)
        directory = Path(dirpath)
        for name in filenames:
            absolute = directory / name
            if not absolute.is_file():  # 断链符号链接等
                continue
            rel_path = absolute.relative_to(root).as_posix()
            if _is_generated_report(rel_path):
                excluded.append(rel_path)
            elif not any(fnmatch(name, pattern) for pattern in _SKIP_FILE_PATTERNS):
                included.append(rel_path)
    return sorted(included), sorted(excluded)


def _iter_files(root: Path) -> list[str]:
    """按字典序返回 ``root`` 下参与盘点的文件路径（跳过缓存目录、本地产物、自生成报告）。"""
    return _walk_files(root)[0]


def find_generated_reports(root: Path) -> list[str]:
    """返回被排除、但需要写进 ``excluded_generated`` 的自生成 inventory 报告路径（升序）。"""
    return _walk_files(root)[1]


def _sha256_file(path: Path) -> str:
    """分块计算文件的 sha256（十六进制小写）。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_text(path: Path) -> str | None:
    """读取文本内容；二进制或非 UTF-8 文件返回 ``None``（不参与文本引用统计）。"""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data:  # 含 NUL 视为二进制
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _module_name(rel_path: str) -> str:
    """把 ``src/blogfeeds/cli.py`` 转成点分模块名 ``blogfeeds.cli``。

    ``src/`` 是源码根，不计入模块路径；``__init__.py`` 代表包本身。
    """
    parts = rel_path.removesuffix(".py").split("/")
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imported_module_names(path: Path, rel_path: str) -> set[str]:
    """解析单个 Python 文件，返回其 import 语句涉及的点分模块名集合。

    同一个 ``import`` 语句可能同时引用包（``from blogfeeds import cli`` 之于
    ``blogfeeds/__init__.py``）与模块（``blogfeeds.cli``），两者都会返回。
    历史脚本可能是 Python 2 语法或非 UTF-8 编码：解析失败时返回空集而不中断审计。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()

    module = _module_name(rel_path)
    # 相对导入以"当前文件所属的包"为基准：包本身去掉最后一段模块名
    package_parts = module.split(".") if module else []
    if not rel_path.endswith("__init__.py"):
        package_parts = package_parts[:-1]

    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module.split(".") if node.module else []
            if node.level:
                base = package_parts[: len(package_parts) - (node.level - 1)] + base
            if not base:
                continue
            source = ".".join(base)
            names.add(source)
            names.update(f"{source}.{alias.name}" for alias in node.names if alias.name != "*")
    return names


def find_references(root: Path) -> dict[str, int]:
    """统计每个文件被引用的次数。

    引用 = 其它文件的 AST import（模块名解析回文件路径）+ 其它文件正文中出现的
    仓库相对路径。文本匹配用"完整相对路径"而非裸文件名，宁可少算也不虚高；
    文件对自身的引用不计入。键覆盖被扫描的全部文件，未被引用者计数为 0。

    Args:
        root: 仓库根目录。

    Returns:
        相对路径 → 引用次数。
    """
    paths = _iter_files(root)
    counts: dict[str, int] = dict.fromkeys(paths, 0)

    # 1) AST：模块名 → 文件路径，再把 import 语句折算成对被引用文件的计数
    module_index: dict[str, str] = {}
    for rel_path in paths:
        if rel_path.endswith(".py"):
            module_index.setdefault(_module_name(rel_path), rel_path)
    for rel_path in paths:
        if not rel_path.endswith(".py"):
            continue
        for imported in _imported_module_names(root / rel_path, rel_path):
            target = module_index.get(imported)
            if target is not None and target != rel_path:
                counts[target] += 1

    # 2) 文本：一次扫描即可统计所有路径的出现次数（按长度降序优先匹配更长的路径，
    #    避免 ``index.json.bak-...`` 被算成 ``index.json``）
    if not counts:
        return counts
    pattern = re.compile(
        "|".join(re.escape(item) for item in sorted(counts, key=len, reverse=True))
    )
    for rel_path in paths:
        text = _read_text(root / rel_path)
        if text is None:
            continue
        for match in pattern.finditer(text):
            target = match.group(0)
            if target != rel_path:
                counts[target] += 1
    return counts


def _blog_data_dirs(root: Path) -> frozenset[str]:
    """返回仓库根目录下信源数据目录的名字：直接包含 ``index.md`` 的顶层目录。

    ``index.md`` 是每个信源的入口文档（当前 92 个信源各 1 个），据此可确定整个目录
    （含 ``Daily/summary_*.md``、``crawler.py``）的历史数据归属。
    """
    return frozenset(
        entry.name for entry in root.iterdir() if entry.is_dir() and (entry / "index.md").is_file()
    )


def _judge_status(
    path: str, size_bytes: int, references: int, blog_data_dirs: frozenset[str]
) -> tuple[str, str]:
    """按 ``LEGACY`` → ``ACTIVE`` → ``UNUSED`` → ``UNKNOWN`` 的顺序判定状态与理由。"""
    if path.startswith("legacy/"):
        return "LEGACY", "位于 legacy/ 归档目录，只读保留"
    if "/" in path and path.split("/", 1)[0] in blog_data_dirs:
        # 迁移前信源数据仍在根目录的 ``{blog}/``；迁移后整棵目录移入 ``legacy/``，
        # 由上一条 legacy/ 规则命中。两条规则并存才能让迁移前后同为 LEGACY。
        # 先于 ACTIVE 判定：整目录迁移的历史数据，被历史文档提一句也不算“在用代码”。
        return "LEGACY", "位于信源数据目录（含 index.md），随该目录整体归档，只读保留"
    if references > 0:
        return "ACTIVE", f"被引用 {references} 次（import 或文本）"
    if size_bytes == 0:
        return "UNUSED", "0 字节空文件，无内容可保留"
    return "UNKNOWN", "无引用、非 legacy、非空文件，需人工判定（禁止自动删除）"


def _migration_target(path: str, category: str) -> str:
    """返回该类别文件的规范目录；已在其中、按惯例留在根目录或无固定去处时返回空字符串。"""
    if "/" not in path and path in _ROOT_KEEP_NAMES:
        return ""
    target = _MIGRATION_TARGETS[category]
    if not target or path.startswith(target):
        return ""
    return target


def scan(root: Path) -> list[FileRecord]:
    """只读扫描 ``root``，返回按路径排序的 inventory 记录。

    Args:
        root: 仓库根目录。

    Returns:
        ``FileRecord`` 列表，按 ``path`` 字典序排列（保证两次运行结果一致）。
    """
    references = find_references(root)
    blog_data_dirs = _blog_data_dirs(root)
    records: list[FileRecord] = []
    for rel_path in _iter_files(root):
        absolute = root / rel_path
        try:
            size_bytes = absolute.stat().st_size
        except OSError:
            continue
        category = classify(rel_path)
        reference_count = references.get(rel_path, 0)
        status, reason = _judge_status(rel_path, size_bytes, reference_count, blog_data_dirs)
        records.append(
            FileRecord(
                path=rel_path,
                category=category,
                size_bytes=size_bytes,
                sha256=_sha256_file(absolute),
                status=status,
                references=reference_count,
                migration_target=_migration_target(rel_path, category),
                recommended_action=_RECOMMENDED_ACTIONS[status],
                reason=reason,
            )
        )
    return records


def build_report(
    records: list[FileRecord], refs: dict[str, int], excluded_generated: list[str] | None = None
) -> dict[str, object]:
    """汇总 inventory：``totals``、``by_category``、``duplicates``、``empty_files``、``unknown``、
    ``excluded_generated``。

    重复文件按 sha256 分组（只列成员数 ≥ 2 的组）；空文件单独列在 ``empty_files``，
    不参与重复分组，否则所有空文件都会被算成一个巨大的“重复组”。

    Args:
        records: ``scan()`` 产生的记录。
        refs: ``find_references()`` 的结果（用于统计有引用文件数）。
        excluded_generated: ``find_generated_reports()`` 的结果：被排除的自生成报告路径，
            让读者看到本次审计到底排除了什么；为 ``None`` 时输出空列表。

    Returns:
        JSON 可序列化的报告字典。
    """
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    digest_groups: dict[str, list[str]] = {}
    for record in records:
        by_category[record.category] = by_category.get(record.category, 0) + 1
        by_status[record.status] = by_status.get(record.status, 0) + 1
        if record.size_bytes > 0:
            digest_groups.setdefault(record.sha256, []).append(record.path)

    duplicates = sorted(sorted(group) for group in digest_groups.values() if len(group) > 1)
    empty_files = sorted(record.path for record in records if record.size_bytes == 0)
    unknown = sorted(record.path for record in records if record.status == "UNKNOWN")
    return {
        "totals": {
            "files": len(records),
            "size_bytes": sum(record.size_bytes for record in records),
            "referenced_files": sum(1 for count in refs.values() if count > 0),
            "duplicate_groups": len(duplicates),
            "duplicate_files": sum(len(group) for group in duplicates),
            "empty_files": len(empty_files),
            "unknown_files": len(unknown),
            "by_status": dict(sorted(by_status.items())),
        },
        "by_category": dict(sorted(by_category.items())),
        "duplicates": duplicates,
        "empty_files": empty_files,
        "unknown": unknown,
        "excluded_generated": list(excluded_generated or []),
    }


def _write_json(path: Path, payload: dict[str, object]) -> None:
    """把 inventory 报告写为 UTF-8 JSON（缩进 2，保留中文）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_csv(path: Path, records: list[FileRecord]) -> None:
    """把逐文件记录写为 CSV（表头即 ``FileRecord`` 字段顺序）。

    ``lineterminator`` 显式固定为 ``\\n``：``csv`` 模块默认写 ``\\r\\n``，会让本脚本成为
    仓库里唯一的 CRLF 生产者，与全仓 LF 约定（及其行尾校验）冲突。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[field.name for field in fields(FileRecord)],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(asdict(record) for record in records)


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：采集 inventory 并按是否存在 ``UNKNOWN`` 返回退出码。"""
    parser = argparse.ArgumentParser(description="只读仓库 inventory 审计（不改动被审计文件）")
    parser.add_argument("--json", required=True, dest="json_out", help="inventory JSON 输出路径")
    parser.add_argument(
        "--csv", default=None, dest="csv_out", help="inventory CSV 输出路径（可选）"
    )
    arguments = parser.parse_args(argv)

    records = scan(REPO_ROOT)
    # scan() 内部已算过引用，这里直接从记录还原映射，避免再扫一遍文件树
    references = {record.path: record.references for record in records}
    report = build_report(records, references, find_generated_reports(REPO_ROOT))
    payload: dict[str, object] = {**report, "records": [asdict(record) for record in records]}

    _write_json(Path(arguments.json_out), payload)
    print(f"inventory -> {arguments.json_out}", file=sys.stderr)
    if arguments.csv_out:
        _write_csv(Path(arguments.csv_out), records)
        print(f"inventory -> {arguments.csv_out}", file=sys.stderr)

    print(json.dumps(report["totals"], ensure_ascii=False, indent=2))
    return 1 if report["unknown"] else 0


if __name__ == "__main__":
    sys.exit(main())
