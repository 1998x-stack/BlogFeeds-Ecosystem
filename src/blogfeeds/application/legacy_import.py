"""legacy Markdown 快照 → 文章实体（P2-B Task 6）。

历史资产长什么样（以 ``legacy/`` 里真实文件为准，不猜）
------------------------------------------------------
``legacy/sources/{folder}/Daily/summary_{YYYY-MM-DD}.md`` 是**每信源每日**的条目清单：

```text
# Abortretry.Fail Daily Summary - 2026-06-19

- [Micro Instrumentation and Telemetry Systems](https://www.abortretry.fail/p/micro-...)
- [Hitachi Ltd, Part II](https://www.abortretry.fail/p/hitachi-ltd-part-ii)
```

``legacy/combined_raw_{YYYY-MM-DD}.md`` 是**同一天全部 summary 的逐字拼接**（每个信源一段，
段落头仍是 ``# {Title} Daily Summary - {date}``）。因此它里面的条目与 summary 条目**同源重复**。

三条硬规则（需求 D-03 / 计划 Task 6，不得偏离）
----------------------------------------------
1. **快照日期绝不是发布时间**：``summary_{date}.md`` / ``combined_raw_{date}.md`` 的文件名日期是
   "这一份快照是哪天生成的"，不是文章的 ``published_at``。所以导入的版本 ``published_at`` 一律
   ``None``（可用时间信息在 Markdown 里根本不存在），日期只写进 ``article_observations.observed_at``
   与 ``articles.first_seen_at``／``last_seen_at``。凭空把快照日期写成发布时间会让整库的时间线
   整体错位，且不可逆。
2. **``combined_raw`` 的条目是同源副本**：同日 summary 里已出现过的 ``(标题, 链接)`` 只计数
   （``records_deduplicated``），**不**再插一遍。summary 先解析、combined 后解析，"先出现的那个"
   就是保留的那条（它带信源归属）。
3. **``legacy/index.json`` 是统计索引，不是数据源**：它的 ``total_entries_on_date`` 之类只用来
   事后核对（本模块的实测去重后条数与它对得上），**绝不**据此创建任何文章。旧统计本身也已失效
   （它按 ``- [`` 前缀数行，标题里带方括号的行会被算进条目数）。

缺失/不可解析怎么处理
--------------------
* 条目既没有可用 URL 也没有 GUID（例如 ``- [Sorry ...](rss-only-post-1)``：RSS-only 占位不是 URL）
  -> 复用 Task 2 的 :func:`blogfeeds.domain.identity.resolve_identity_keys`，它抛
  :class:`~blogfeeds.domain.errors.IncompleteIdentityError`，计为
  :data:`~blogfeeds.domain.identity.SKIPPED_NO_IDENTITY` 并跳过（**不**用标题兜底）。
* 条目的来源目录不在注册表（``sources`` 表）里 -> 计为 ``missing_source`` 并**保持 pending**：
  不建文章（``articles.source_id`` 有外键，注册表里没有的信源根本写不进去），但把目录名报出来，
  等信源同步后再跑一次即可导入。
* 结构不认识（读不到、非 UTF-8、文件名日期非法、combined 的段落头无法归属、链接括号不配对）
  -> 计为 ``unparsable``；文件级问题同时计入 ``parse_errors``。

幂等与再入
----------
身份/版本规则本身幂等（见 :class:`blogfeeds.storage.repository.Repository` 的模块 docstring），
所以**第二次运行新增 0 篇文章、0 个版本**。每次运行有独立的 ``run_id``（``legacy-`` 前缀），
每个被消费的文件在 ``legacy_import_records`` 里留一行带 ``sha256`` 的账本——同一文件在两次运行里
的产出不同（207 -> 0），历史不能互相覆盖。``legacy/`` 全程只读：本模块只做 ``read_bytes()``，
``sha256`` 既进账本也用于核对文件未被改写。

dry-run 为什么不是"少写几行"
---------------------------
dry-run 用 ``VACUUM INTO`` 把真库快照到临时文件，然后在**影子库**里跑完全相同的导入代码：
报告里的数字与真跑逐字段一致（不是估算），而真库与 ``legacy/`` 一个字节都没变。若改成"解析后
不写"，``records_imported`` 就得重新实现一遍身份解析（第二条实现迟早与真路径分叉），
换来的“不写”收益也不存在：影子库在临时目录里，退出即删。
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from ..acquisition.normalize import ArticleCandidate
from ..acquisition.service import new_run_id
from ..domain.config import LEGACY_SOURCES_SUBDIR
from ..domain.errors import IncompleteIdentityError
from ..domain.identity import SKIPPED_NO_IDENTITY, resolve_identity_keys
from ..runtime.logging import get_logger
from ..storage.database import Database
from ..storage.repository import IngestSummary, Repository

logger = get_logger("legacy.import")

#: 新建版本上记录的来源标记（"这一版的内容来自历史 Markdown，不是抓取"）。
LEGACY_EXTRACTION_METHOD = "legacy_markdown"

#: 跳过原因：条目的来源目录不在注册表里（保持 pending，不静默丢弃）。
SKIPPED_MISSING_SOURCE = "missing_source"

#: 跳过原因：文件或条目结构无法解析。
SKIPPED_UNPARSABLE = "unparsable"

#: 单信源每日摘要的文件名（日期来自**文件名**，不来自文件里的标题行）。
SUMMARY_NAME_PATTERN = re.compile(r"^summary_(?P<date>\d{4}-\d{2}-\d{2})\.md$")

#: 当日全量拼接的文件名。
COMBINED_NAME_PATTERN = re.compile(r"^combined_raw_(?P<date>\d{4}-\d{2}-\d{2})\.md$")

#: 段落头：``# {Title} Daily Summary - {YYYY-MM-DD}``（生成端见
#: :func:`blogfeeds.legacy_pipeline.storage.render_summary`，这里只是它的反函数）。
SECTION_HEADER_PATTERN = re.compile(
    r"^#\s+(?P<title>.+?)\s+Daily Summary\s+-\s+(?P<date>\d{4}-\d{2}-\d{2})\s*$"
)


@dataclass
class LegacyImportReport:
    """一次 legacy 导入的结论（``as_dict()`` 是 CLI ``--json`` 的输出契约）。

    Attributes:
        run_id: 本次运行的标识（``legacy-`` 前缀；同时写进 ``crawl_runs`` 与账本）。
        dry_run: 是否影子库模拟（True 时真库与 ``legacy/`` 均未被写）。
        files_discovered: 匹配到的快照文件数（``summary_*.md`` + ``combined_raw_*.md``）。
        files_parsed: 其中真正解析成功（可以贡献条目）的文件数。
        records_discovered: 解析到的条目总数（含重复与跳过）。
        records_accepted: 通过身份与注册表检查、交给入库的条目数（含被入库拒绝的身份冲突）。
        records_imported: 本次**真正新建**的文章数（第二次运行为 0）。
        versions_inserted: 本次**真正新建**的版本数（第二次运行为 0）。
        records_deduplicated: 与同日 summary 重复而被计数的 combined 条目数。
        identity_conflicts: 入库层认定的身份冲突条数（``records_accepted`` 的子集）。
        missing_timestamps: 交给入库的条目里没有发布时间（``published_at=None``）的条数。
            本仓库的 Markdown 快照里不存在任何发布时间，因此它等于 ``records_accepted``——
            这不是缺陷，是"不伪造时间"的可见证据。
        parse_errors: 有解析问题的**文件**数（条目级细节在 ``skipped_by_reason``）。
        skipped_by_reason: 跳过原因 -> 条数（``skipped_no_identity`` / ``missing_source`` /
            ``unparsable``；无法读取的文件按 1 记）。
        pending_sources: 因未注册而保持 pending 的来源目录（升序去重）。

    不变量（测试锁定）：``records_discovered == records_accepted + records_deduplicated
    + records_skipped``。
    """

    run_id: str
    dry_run: bool
    files_discovered: int = 0
    files_parsed: int = 0
    records_discovered: int = 0
    records_accepted: int = 0
    records_imported: int = 0
    versions_inserted: int = 0
    records_deduplicated: int = 0
    identity_conflicts: int = 0
    missing_timestamps: int = 0
    parse_errors: int = 0
    skipped_by_reason: Dict[str, int] = field(default_factory=dict)
    pending_sources: List[str] = field(default_factory=list)

    @property
    def records_skipped(self) -> int:
        """被跳过的条目总数（所有原因之和）。"""
        return sum(self.skipped_by_reason.values())

    def as_dict(self) -> Dict[str, object]:
        """转为可 JSON 序列化的字典（键序固定、嵌套映射按键排序，输出可逐字节复现）。"""
        return {
            "run_id": self.run_id,
            "dry_run": self.dry_run,
            "files_discovered": self.files_discovered,
            "files_parsed": self.files_parsed,
            "records_discovered": self.records_discovered,
            "records_accepted": self.records_accepted,
            "records_imported": self.records_imported,
            "versions_inserted": self.versions_inserted,
            "records_deduplicated": self.records_deduplicated,
            "records_skipped": self.records_skipped,
            "identity_conflicts": self.identity_conflicts,
            "missing_timestamps": self.missing_timestamps,
            "parse_errors": self.parse_errors,
            "skipped_by_reason": {
                reason: self.skipped_by_reason[reason]
                for reason in sorted(self.skipped_by_reason)
                if self.skipped_by_reason[reason]
            },
            "pending_sources": sorted(self.pending_sources),
        }


def import_legacy(
    legacy_root: Path, repo: Repository, *, dry_run: bool = False
) -> LegacyImportReport:
    """把 ``legacy_root`` 下的 Markdown 快照导入``repo``（幂等、可重入、不伪造时间）。

    Args:
        legacy_root: 历史资产根目录（例如仓库里的 ``legacy/``）。**只读**。
        repo: 目标仓储（``sources`` 表即注册表快照，决定 ``missing_source``）。
        dry_run: True 时在真库的影子副本上跑完全相同的导入，只返回报告。

    Returns:
        :class:`LegacyImportReport`（dry_run 时 ``records_imported`` 与真跑一致）。

    Raises:
        StorageError: 影子库无法创建（磁盘/权限）等存储层失败。
    """
    root = Path(legacy_root)
    if dry_run:
        return replace(_simulate(root, repo), dry_run=True)
    return _import(root, repo)


# ── 真跑 / 影子跑 ───────────────────────────────────────────


def _import(root: Path, repo: Repository) -> LegacyImportReport:
    """在给定仓储上执行一次完整导入（真跑与 dry-run 共用的唯一实现）。"""
    report = LegacyImportReport(run_id="legacy-" + new_run_id(), dry_run=False)
    registered = repo.registered_source_ids()
    plans = _plan(root, registered, report)

    started_at = datetime.now(timezone.utc)
    # 中文注释：观察记录的外键指向 crawl_runs，所以 run 行必须先于入库存在（与采集同一条约束）。
    repo.start_run(
        report.run_id,
        started_at,
        configured_sources=len(registered),
        enabled_sources=len(registered),
    )
    versions_before = repo.count_versions()
    total = IngestSummary()
    for plan in plans:
        total.merge(_write_plan(plan, repo, report.run_id))
    report.versions_inserted = repo.count_versions() - versions_before
    report.records_imported = total.new_articles
    report.identity_conflicts = sum(total.identity_conflicts.values())
    repo.finish_import_run(
        report.run_id,
        new_articles=total.new_articles,
        updated_articles=total.updated_articles,
        finished_at=datetime.now(timezone.utc),
    )
    logger.info(
        "legacy.import_done",
        extra={
            "run_id": report.run_id,
            "files": report.files_discovered,
            "records": report.records_discovered,
            "imported": report.records_imported,
            "deduplicated": report.records_deduplicated,
            "skipped": report.skipped_by_reason,
            "pending_sources": report.pending_sources,
        },
    )
    return report


def _simulate(root: Path, repo: Repository) -> LegacyImportReport:
    """在真库的 ``VACUUM INTO`` 影子副本上跑真实现，返回同样的报告。

    影子副本在临时目录里，``with`` 退出即删；真库既不提交也不加写锁以外的影响，
    ``legacy/`` 只被读取。这样 dry-run 报告与真跑**逐字段一致**，不需要第二套估算逻辑。
    """
    with tempfile.TemporaryDirectory(prefix="blogfeeds-legacy-dry-run-") as tmp:
        shadow_path = Path(tmp) / "shadow.sqlite"
        # 中文注释：VACUUM INTO 复制的是"连接能看到的已提交状态"（含 WAL），所以影子库是完整的。
        repo.db.conn.execute("VACUUM INTO ?", (str(shadow_path),))
        shadow_db = Database(shadow_path)
        try:
            shadow_db.migrate()
            return _import(root, Repository(shadow_db))
        finally:
            shadow_db.close()


# ── 解析计划（纯内存，不写库）───────────────────────────────


@dataclass
class _FilePlan:
    """一个快照文件的导入计划（解析 + 分类后的确定结论）。"""

    rel_path: str
    sha256: str
    snapshot: datetime
    parsed_entries: int
    deduplicated: int
    skipped: Dict[str, int]
    #: 信源 ID -> 待入库候选（已通过身份与注册表检查）
    groups: List[Tuple[str, List[ArticleCandidate]]]


@dataclass(frozen=True)
class _DiscoveredFile:
    """一份被发现的快照文件及其归属信息。"""

    path: Path
    rel_path: str
    #: 信源目录（summary 文件来自路径；combined 文件的条目逐段归属）
    folder: Optional[str]
    snapshot: datetime


@dataclass
class _FileTally:
    """单个文件内逐条目的归类结果（分类阶段的可变累加器）。"""

    parsed_entries: int = 0
    deduplicated: int = 0
    unattributable: int = 0
    skipped: Dict[str, int] = field(default_factory=dict)
    groups: Dict[str, List[ArticleCandidate]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Section:
    """Markdown 里以 ``# `` 分隔的一段（combined 文件的每段对应一个信源）。"""

    header: Optional[str]
    links: Tuple[Tuple[str, str], ...]
    malformed: int


def _plan(root: Path, registered: Set[str], report: LegacyImportReport) -> List[_FilePlan]:
    """解析全部文件并分类每个条目，把计数写进 ``report``。

    顺序是规则的一部分：**先全部 summary，再全部 combined**。combined 只是同日 summary 的
    拼接副本，"先出现的（带信源归属的）那条"才是被保留的记录。
    """
    discovered = _discover(root)
    report.files_discovered = len(discovered)
    title_index = _title_index(root, registered)
    seen: Set[Tuple[date, str, str]] = set()
    plans: List[_FilePlan] = []
    for item in discovered:
        plan = _plan_file(item, registered, title_index, seen, report)
        if plan is not None:
            plans.append(plan)
    return plans


def _plan_file(
    item: _DiscoveredFile,
    registered: Set[str],
    title_index: Dict[str, str],
    seen: Set[Tuple[date, str, str]],
    report: LegacyImportReport,
) -> Optional[_FilePlan]:
    """解析单个文件并归类其中的每个条目；返回写库计划（读不到时返回 None）。"""
    try:
        raw = item.path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # 中文注释：读不到/不是 UTF-8 的文件没有摘要也没有内容可消费，只计数并留下原因。
        logger.warning(
            "legacy.file_unreadable",
            extra={"path": item.rel_path, "error": type(exc).__name__},
        )
        report.parse_errors += 1
        _bump(report.skipped_by_reason, SKIPPED_UNPARSABLE)
        return None
    report.files_parsed += 1
    tally = _FileTally()
    for section in _parse_sections(text):
        if section.malformed:
            _bump(tally.skipped, SKIPPED_UNPARSABLE, section.malformed)
            report.parse_errors += 1
        folder = item.folder if item.folder is not None else _section_folder(section, title_index)
        if item.folder is None and section.links and folder is None:
            # 中文注释：combined 的段落头认不出来 -> 来源不明，不能猜，整体记不可解析。
            tally.unattributable += len(section.links)
            _bump(tally.skipped, SKIPPED_UNPARSABLE, len(section.links))
            report.parse_errors += 1
            continue
        if folder is None:
            # 无链接的段落（文件开头的说明、combined 的公共标题段）没有条目可处理
            continue
        for title, url in section.links:
            _classify_entry(
                tally=tally,
                folder=folder,
                snapshot=item.snapshot,
                title=title,
                url=url,
                registered=registered,
                seen=seen,
                report=report,
            )

    for reason, count in tally.skipped.items():
        report.skipped_by_reason[reason] = report.skipped_by_reason.get(reason, 0) + count
    accepted = sum(len(candidates) for candidates in tally.groups.values())
    report.records_discovered += tally.parsed_entries + tally.unattributable
    report.records_accepted += accepted
    report.records_deduplicated += tally.deduplicated
    # 中文注释：这些条目的 published_at 一律为 None（Markdown 里没有发布时间）——如实计数，
    # 报告里“missing_timestamps == records_accepted”就是“没有伪造时间”的证据。
    report.missing_timestamps += accepted
    return _FilePlan(
        rel_path=item.rel_path,
        sha256=hashlib.sha256(raw).hexdigest(),
        snapshot=item.snapshot,
        parsed_entries=tally.parsed_entries,
        deduplicated=tally.deduplicated,
        skipped=tally.skipped,
        groups=list(tally.groups.items()),
    )


def _classify_entry(
    *,
    tally: _FileTally,
    folder: str,
    snapshot: datetime,
    title: str,
    url: str,
    registered: Set[str],
    seen: Set[Tuple[date, str, str]],
    report: LegacyImportReport,
) -> None:
    """把一个条目归入四类之一：重复 / 无身份 / 未注册（pending）/ 待入库。

    顺序即规则：先判“是不是同日 summary 已经出现过的那一条”（去重键是需求指定的
    ``(日期, 标题, 链接)``，取 Markdown 里的原样文本），再判身份与注册表。
    """
    tally.parsed_entries += 1
    key = (snapshot.date(), title, url)
    if key in seen:
        tally.deduplicated += 1
        return
    seen.add(key)
    try:
        keys = resolve_identity_keys(external_id=None, url=url)
    except IncompleteIdentityError:
        # 中文注释：非 http(s) 的占位链接（RSS-only 标记）不是身份，跳过且不按标题兜底。
        _bump(tally.skipped, SKIPPED_NO_IDENTITY)
        return
    if folder not in registered:
        # 中文注释：注册表里没有这个信源 -> 保持 pending，写不进去也不静默丢弃。
        _bump(tally.skipped, SKIPPED_MISSING_SOURCE)
        if folder not in report.pending_sources:
            report.pending_sources.append(folder)
        return
    tally.groups.setdefault(folder, []).append(
        ArticleCandidate(
            source_id=folder,
            title=title,
            # 与身份同源的保守规范化结果：不要让 url 列与 canonical_url 列各说一套
            url=keys.canonical_url,
            published_at=None,
            discovered_at=snapshot,
        )
    )


def _write_plan(plan: _FilePlan, repo: Repository, run_id: str) -> IngestSummary:
    """把一份文件计划写库：逐信源入库 + 一条带 sha256 的账本行。"""
    total = IngestSummary()
    for source_id, candidates in plan.groups:
        total.merge(
            repo.ingest_source(
                run_id,
                source_id,
                candidates,
                observed_at=plan.snapshot,
                extraction_method=LEGACY_EXTRACTION_METHOD,
            )
        )
    versions = total.new_articles + total.updated_articles
    repo.record_legacy_import(
        run_id=run_id,
        path=plan.rel_path,
        sha256=plan.sha256,
        parsed_entries=plan.parsed_entries,
        inserted_articles=total.new_articles,
        inserted_versions=versions,
        deduplicated=plan.deduplicated,
        skipped=sum(plan.skipped.values()),
    )
    return total


# ── 发现与解析 ─────────────────────────────────────────────


def _discover(root: Path) -> List[_DiscoveredFile]:
    """列出待导入的快照文件（summary 在前、combined 在后，各自按路径升序）。"""
    summaries: List[_DiscoveredFile] = []
    sources_dir = root / LEGACY_SOURCES_SUBDIR
    if sources_dir.is_dir():
        for folder_dir in sorted(path for path in sources_dir.iterdir() if path.is_dir()):
            daily = folder_dir / "Daily"
            if not daily.is_dir():
                continue
            for path in sorted(daily.glob("summary_*.md")):
                match = SUMMARY_NAME_PATTERN.match(path.name)
                if match is None:
                    continue
                summaries.append(
                    _DiscoveredFile(
                        path=path,
                        rel_path=_relative(path, root),
                        folder=folder_dir.name,
                        snapshot=_snapshot(match.group("date")),
                    )
                )
    combined: List[_DiscoveredFile] = []
    for path in sorted(root.glob("combined_raw_*.md")):
        match = COMBINED_NAME_PATTERN.match(path.name)
        if match is None:
            continue
        combined.append(
            _DiscoveredFile(
                path=path,
                rel_path=_relative(path, root),
                folder=None,
                snapshot=_snapshot(match.group("date")),
            )
        )
    return summaries + combined


def _relative(path: Path, root: Path) -> str:
    """账本里的路径：相对 ``legacy_root`` 的 POSIX 形式（跨平台稳定）。"""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:  # pragma: no cover - 发现阶段只会给出 root 之下的路径
        return path.as_posix()


def _snapshot(raw_date: str) -> datetime:
    """把文件名里的日期变成 UTC 零点的**快照时刻**（写进观察记录，不是发布时间）。"""
    parsed = datetime.strptime(raw_date, "%Y-%m-%d")
    return parsed.replace(tzinfo=timezone.utc)


def _title_index(root: Path, registered: Set[str]) -> Dict[str, str]:
    """段落头里的标题 -> 信源目录（:func:`render_summary` 标题规则的反函数）。

    索引两处的目录名：``legacy/sources`` 下真实存在的目录，与注册表里的 source_id。
    前者让"目录存在但未注册"也能归属（计入 ``missing_source`` 并保持 pending），
    后者让只有 index.md、没有 summary 的信源也能被识别。
    """
    folders = set(registered)
    sources_dir = root / LEGACY_SOURCES_SUBDIR
    if sources_dir.is_dir():
        folders.update(path.name for path in sources_dir.iterdir() if path.is_dir())
    return {folder.replace("_", " ").title().lower(): folder for folder in sorted(folders)}


def _section_folder(section: _Section, title_index: Dict[str, str]) -> Optional[str]:
    """从 combined 段落头推出信源目录；认不出来返回 None（不猜）。"""
    if not section.header:
        return None
    match = SECTION_HEADER_PATTERN.match(section.header)
    if match is None:
        return None
    return title_index.get(match.group("title").strip().lower())


def _parse_sections(text: str) -> List[_Section]:
    """把 Markdown 切成以 ``# `` 分隔的段落，并解析每段的条目与结构性错误数。"""
    sections: List[_Section] = []
    header: Optional[str] = None
    links: List[Tuple[str, str]] = []
    malformed = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("# "):
            sections.append(_Section(header, tuple(links), malformed))
            header, links, malformed = line, [], 0
            continue
        body = _list_body(line)
        if body is None:
            continue
        link = _split_link(body)
        if link is None:
            malformed += 1
            continue
        links.append(link)
    sections.append(_Section(header, tuple(links), malformed))
    return sections


def _list_body(line: str) -> Optional[str]:
    """返回 Markdown 列表项的内容；不是条目行时返回 None（标题、分隔线、斜体说明都跳过）。"""
    for marker in ("- ", "* "):
        if line.startswith(marker):
            return line[len(marker) :].strip()
    return None


def _split_link(text: str) -> Optional[Tuple[str, str]]:
    """解析 ``[标题](链接)``，标题里可以有成对的中括号（真实数据里就有）。

    例：``[Don't Trip[wire] Yourself: Testing Error Recovery in Zig](https://…/tripwire)``。
    括号不配对时返回 None（交给调用方记为不可解析，而不是猜一个标题或链接）。
    """
    if not text.startswith("["):
        return None
    end = _balanced_index(text, "[", "]")
    if end < 0:
        return None
    rest = text[end + 1 :]
    if not rest.startswith("("):
        return None
    closing = _balanced_index(rest, "(", ")")
    if closing < 0:
        return None
    title = text[1:end].strip()
    url = rest[1:closing].strip()
    if not title or not url:
        return None
    return title, url


def _balanced_index(text: str, opening: str, closing: str) -> int:
    """返回与 ``text[0]`` 处开括号配对的闭括号下标（不配对时返回 -1）。"""
    depth = 0
    for index, char in enumerate(text):
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _bump(counter: Dict[str, int], key: str, count: int = 1) -> None:
    """给原因计数加一（集中处，避免各处手写 ``get(..., 0) + 1``）。"""
    counter[key] = counter.get(key, 0) + count
