"""数据仓储：运行记录、抓取尝试、文章增量入库（P1-C）。

文章身份解析顺序（需求 10.2）
-----------------------------
1. 同一信源内的稳定 ``external_id``（GUID/ID）；
2. 已验证的 URL 别名（``article_identities`` 里 type=url 的历史键）；
3. 保守规范化后的 URL（兜底查 ``articles.canonical_url``）；
4. 以上都无 -> **不建行**：抛出 :class:`IncompleteIdentityError`，由 :meth:`ingest_source`
   逐条捕获、计为 ``skipped_no_identity`` 并继续处理同源其余条目（gotchas G35 已在
   P2-B Task 2 修复：旧实现会无条件 ``INSERT``，而 SQLite 把多个 NULL 视为互不相同，
   于是同一份只有标题的 Feed 每轮多插一条）。**标题从不参与身份判定。**

**冲突而非静默取第一个（BF-ID-001）**：上述三段命中会先**全部**收集，再看它们是否指向同一
篇文章。多个键指向**不同**文章时不覆盖、不合并、不删除，只留证据并跳过该条目
（判定表见 :meth:`Repository._resolve_article` 的 docstring）。证据有两层：当轮
``IngestSummary.identity_conflicts``、``crawl_runs.failure_categories`` 与结构化日志是汇总；
0002 迁移的 ``article_identity_conflicts`` 表是可逐条查询的持久记录（写库见
:meth:`Repository._record_identity_conflict`）。

版本规则（需求 10.3）
--------------------
* 先算内容指纹 ``content_hash = sha256(title|summary|url|published|updated)``；
* 与当前版本指纹相同 -> 不建新版本，只更新 ``last_seen_at`` + 观察记录；
* 指纹与**任一已有版本**相同（内容回退 A -> B -> A）-> 不建新版本，把
  ``articles.current_version_id`` 指回那一行。回退是真实事件，但重复插入同一个哈希
  会撞 ``UNIQUE(article_id, content_hash)``，所以版本历史里一版只保留一行；
* 否则 -> 新建 ``version_number + 1``，并把旧版本保留在历史里。

写库策略
--------
单写者：一批写操作都在**一个事务**里完成（:meth:`Repository.ingest_source` 一源一事务、
:meth:`Repository.apply_extraction` 一条版本一事务），调用方（采集引擎 / 提取流水线）在写阶段
串行调用，避免 SQLite 并发写竞争。两个入口**互不改写对方负责的列**：``ingest_source`` 管
身份/版本/观察，``apply_extraction`` 只管版本上的正文与提取审计（七列 + attempt 行）。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..acquisition.normalize import ArticleCandidate
from ..domain.errors import IncompleteIdentityError, StorageError
from ..domain.identity import SKIPPED_NO_IDENTITY, resolve_identity_keys
from ..domain.quality import ContentQuality
from ..domain.sources import FeedSource
from ..runtime.logging import get_logger
from .content_snapshots import (
    SnapshotInput,
    ensure_initial_snapshot,
    select_snapshot,
    store_snapshot,
)
from .database import Database, format_ts, parse_ts
from .raw_store import RawObjectStore

if TYPE_CHECKING:  # pragma: no cover - 仅类型：processing.extract 会连带 import trafilatura
    from ..processing.extract import ExtractionResult

logger = get_logger("db.repository")

#: 版本的初始提取状态（0002 迁移的默认值）："这次提取还没发生过"。
#: 它不是一种提取结论，所以 :meth:`Repository.apply_extraction` 的不降级规则**不**把它当作
#: "更好的存量内容"（理由见该方法的 docstring）。
EXTRACTION_NOT_ATTEMPTED = "not_attempted"

#: 内容等级由低到高的顺序（"绝不降级"规则用它比较；顺序 = coverage 顺序，见 domain.quality）。
_QUALITY_RANK: Dict[str, int] = {
    ContentQuality.L0_TITLE_ONLY.value: 0,
    ContentQuality.L1_FEED_SUMMARY.value: 1,
    ContentQuality.L2_PARTIAL_CONTENT.value: 2,
    ContentQuality.L3_FULL_CONTENT.value: 3,
}

#: 提取所需的版本投影（三条选择 SQL 共用；列名与 ``ExtractionRequest`` 字段一一对应）。
_EXTRACTION_PROJECTION = (
    "SELECT v.version_id, v.article_id, v.title, v.url, v.summary, v.feed_content"
    " FROM article_versions v"
)


class IdentityConflictKind(str, Enum):
    """身份冲突的分类（判定表见 :meth:`Repository._resolve_article`）。"""

    MULTI_KEY_DIFFERENT_ENTITY = "multi_key_different_entity"
    CANONICAL_URL_CONFLICT = "canonical_url_conflict"
    URL_ALIAS_COLLISION = "url_alias_collision"
    EXTERNAL_ID_REUSE = "external_id_reuse"


@dataclass(frozen=True)
class IdentityConflict:
    """一次拒绝入库的身份冲突证据（冲突条目**一行都不写**，只留下这份记录）。"""

    source_id: str
    external_id: Optional[str]
    url: Optional[str]
    title: str
    article_ids: Tuple[int, ...]
    kind: IdentityConflictKind
    observed_at: str


@dataclass(frozen=True)
class ArticleResolution:
    """一条候选的身份解析结果。

    Attributes:
        article_id: 命中/新建的文章；**冲突时为 None**（调用方必须跳过该条目）。
        is_new: 是否新建了文章。
        conflict: 冲突证据；无冲突时为 None。
    """

    article_id: Optional[int]
    is_new: bool
    conflict: Optional[IdentityConflict]


@dataclass
class IngestSummary:
    """一次信源入库的结果。"""

    new_articles: int = 0
    updated_articles: int = 0
    unchanged_articles: int = 0
    new_observations: int = 0
    #: 身份冲突计数（``IdentityConflictKind`` 值 -> 次数）
    identity_conflicts: Dict[str, int] = field(default_factory=dict)
    #: 既无 ``external_id`` 也无可用 URL 而被跳过的条目数（gotchas G35）
    skipped_no_identity: int = 0

    def merge(self, other: IngestSummary) -> None:
        self.new_articles += other.new_articles
        self.updated_articles += other.updated_articles
        self.unchanged_articles += other.unchanged_articles
        self.new_observations += other.new_observations
        self.skipped_no_identity += other.skipped_no_identity
        for kind, count in other.identity_conflicts.items():
            self.identity_conflicts[kind] = self.identity_conflicts.get(kind, 0) + count


def content_fingerprint(candidate: ArticleCandidate) -> str:
    """计算内容指纹（用于判断"内容是否变化"）。

    刻意**不包含** ``discovered_at``——否则每次采集都会产生新版本。
    """
    payload = "\x1f".join(
        [
            candidate.title or "",
            candidate.summary or "",
            candidate.url or "",
            candidate.published_at.isoformat() if candidate.published_at else "",
            candidate.updated_at.isoformat() if candidate.updated_at else "",
            candidate.author or "",
        ]
    )
    if candidate.feed_content:
        # 中文注释：旧的无显式正文 Feed 指纹字节不变；正文出现或变化才产生新版本。
        payload = json.dumps(
            ["feed-content-v1", payload, candidate.feed_content], ensure_ascii=False
        )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Repository:
    """数据库读写入口。

    Args:
        database: 数据库（须已迁移）。
        raw_store: 原始响应存储（可为 None，则不存原文）。
    """

    def __init__(self, database: Database, raw_store: Optional[RawObjectStore] = None) -> None:
        self.db = database
        self.raw_store = raw_store

    # ── 信源同步 ─────────────────────────────────────────────
    def sync_sources(self, sources: Iterable[FeedSource]) -> int:
        """把注册表快照写入 ``sources``（幂等）。"""
        now = format_ts(datetime.now(timezone.utc))
        count = 0
        with self.db.transaction() as conn:
            for source in sources:
                conn.execute(
                    """
                    INSERT INTO sources(source_id, name, feed_url, website_url, enabled, synced_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        name = excluded.name,
                        feed_url = excluded.feed_url,
                        website_url = excluded.website_url,
                        enabled = excluded.enabled,
                        synced_at = excluded.synced_at
                    """,
                    (
                        source.source_id,
                        source.name,
                        source.feed_url,
                        source.website_url,
                        1 if source.enabled else 0,
                        now,
                    ),
                )
                count += 1
        return count

    # ── 运行与尝试 ───────────────────────────────────────────
    def start_run(
        self,
        run_id: str,
        started_at: datetime,
        *,
        configured_sources: int,
        enabled_sources: int,
    ) -> bool:
        """创建 ``crawl_runs`` 行（``status='running'``），**必须在抓取之前调用**。

        重复的 ``run_id`` 走**续跑**语义：复用已有那一行，把它重新置为 ``running``，
        不新建、不删行、不清空计数（``finish_run`` 收尾时才写终态与汇总）。

        为什么是续跑而不是报错：``run_id`` 由调用方显式给出时，那个值就是"这一轮的身份"；
        进程被 ``kill -9`` 之后运维用同一个 ``run_id`` 重跑是最自然的补救路径，而报错会让
        "已经死在半路的这一轮"永远无法收尾。文章身份解析本身幂等（见模块 docstring 的身份
        规则），所以续跑不会重复插文章——``article_observations`` 还有
        ``UNIQUE(article_id, run_id)`` 兜着。

        Args:
            run_id: 运行标识（调用方生成或显式接受）。
            started_at: 本轮开始时间。
            configured_sources: 注册表里的信源总数。
            enabled_sources: 其中启用的数量。

        Returns:
            ``True`` = 本次新建；``False`` = 该 ``run_id`` 已存在（续跑）。
        """
        with self.db.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT 1 FROM crawl_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing is not None:
                conn.execute("UPDATE crawl_runs SET status = 'running' WHERE run_id = ?", (run_id,))
                return False
            conn.execute(
                """
                INSERT INTO crawl_runs(
                    run_id, started_at, status, configured_sources, enabled_sources)
                VALUES (?, ?, 'running', ?, ?)
                """,
                (run_id, format_ts(started_at), int(configured_sources), int(enabled_sources)),
            )
            return True

    def note_run_progress(self, run_id: str, *, attempted: int, failed: int) -> None:
        """把抓取阶段的进度刷进 ``crawl_runs``（每源收尾即调用）。

        目的不是汇总，而是**可见性**：抓取进行中（真实规模下约 77 秒）库里就能查到
        "已试了几个源、失败几个"，而不是等 ``finish_run`` 一次性写回。只更新仍是
        ``running`` 的行——已收尾的 run 不再被进度回调改写。
        """
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE crawl_runs SET attempted_sources = ?, failed_sources = ?"
                " WHERE run_id = ? AND status = 'running'",
                (int(attempted), int(failed), run_id),
            )

    def record_attempt(  # noqa: PLR0917 - 逐字段记录，全部关键字调用
        self,
        run_id: str,
        source_id: str,
        attempt_number: int,
        status: str,
        http_status: Optional[int] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        elapsed_ms: int = 0,
        content_hash: Optional[str] = None,
        created_at: Optional[datetime] = None,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO fetch_attempts(
                    run_id, source_id, attempt_number, status, http_status,
                    error_code, error_message, elapsed_ms, content_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    source_id,
                    attempt_number,
                    status,
                    http_status,
                    error_code,
                    (error_message or "")[:500] or None,
                    elapsed_ms,
                    content_hash,
                    format_ts(created_at or datetime.now(timezone.utc)),
                ),
            )

    def finish_run(self, report: Any, status: str = "completed") -> None:
        """把运行汇总写回 ``crawl_runs``（收尾的唯一出口）。

        Args:
            report: 采集报告（只读它的计数字段与 ``failure_categories``）。
            status: 终态，取 ``completed`` / ``cancelled`` / ``failed``。

        注意 ``failure_categories`` 里**不全是整数**：``recover_stale_runs`` 会写对象值
        （``abandoned``），``_record_identity_conflict`` 写整数计数。这里原样 ``json.dumps``，
        不做数值归一化——读它的代码不得假设 ``int``。
        """
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE crawl_runs SET
                    finished_at = ?, status = ?,
                    attempted_sources = ?, successful_sources = ?,
                    not_modified_sources = ?, empty_sources = ?,
                    failed_sources = ?, cancelled_sources = ?,
                    new_articles = ?, updated_articles = ?,
                    duration_ms = ?, failure_categories = ?
                WHERE run_id = ?
                """,
                (
                    format_ts(report.finished_at),
                    status,
                    report.attempted_sources,
                    report.successful_sources,
                    report.not_modified_sources,
                    report.empty_sources,
                    report.failed_sources,
                    report.cancelled_sources,
                    report.new_articles,
                    report.updated_articles,
                    int(report.duration_seconds * 1000),
                    json.dumps(report.failure_categories, ensure_ascii=False, sort_keys=True),
                    report.run_id,
                ),
            )

    def recover_stale_runs(
        self, *, now: datetime, stale_after_seconds: float
    ) -> List[Dict[str, object]]:
        """把"停在 ``running`` 太久"的运行收尾为 ``failed``（进程被 kill -9 后的唯一补救）。

        判定：``status='running'`` **且** ``started_at < now - stale_after_seconds``。
        ``stale_after_seconds`` 默认远大于 ``run_timeout_seconds``（见
        :class:`blogfeeds.application.fetch_service.IngestionRunner`），避免把并发中的长跑
        误判；测试注入 ``0``。

        动作（只碰 ``running`` 行，``completed`` / ``cancelled`` / ``failed`` 一律不动，
        "绝不静默改写历史"；``UPDATE`` 再带一次 ``status='running'`` 条件，防并发覆盖）：

        * ``status = 'failed'``——这是**既有**合法状态，不新增状态值（两个外键指向
          ``crawl_runs``，CHECK 只允许 ``running``/``completed``/``cancelled``/``failed``）；
        * ``finished_at = <detected_at>``，``duration_ms`` 按 ``started_at`` 到 ``detected_at`` 计；
        * ``failure_categories["abandoned"] = {detected_at, started_at,
          reason: "stale_running_on_startup", last_attempt_at, attempts}``——结构化证据，
          其中 ``last_attempt_at`` = 该 run 的 ``MAX(fetch_attempts.created_at)``，
          ``attempts`` = 该 run 的尝试行数（"抓到了哪一步"可核对）。

        幂等：被收尾的行下一轮不再满足 ``status='running'``，返回空列表且一个字节都不改。

        Args:
            now: 判定"现在"的时刻（可注入）。
            stale_after_seconds: 陈旧阈值（秒）。

        Returns:
            本次真正被收尾的 run 证据字典列表（``run_id`` / ``started_at`` /
            ``last_attempt_at`` / ``attempts`` / ``detected_at``），按 ``started_at`` 升序。
        """
        cutoff = format_ts(now - timedelta(seconds=stale_after_seconds))
        detected_at = format_ts(now)
        assert cutoff is not None and detected_at is not None, "format_ts 不会返回 None"
        recovered: List[Dict[str, object]] = []
        with self.db.transaction(immediate=True) as conn:
            rows = conn.execute(
                """
                SELECT r.run_id, r.started_at, r.failure_categories,
                       (SELECT MAX(a.created_at) FROM fetch_attempts a
                         WHERE a.run_id = r.run_id) AS last_attempt_at,
                       (SELECT COUNT(*) FROM fetch_attempts a
                         WHERE a.run_id = r.run_id) AS attempts
                  FROM crawl_runs r
                 WHERE r.status = 'running' AND r.started_at < ?
                 ORDER BY r.started_at, r.run_id
                """,
                (cutoff,),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"] or 0)
                raw_last = row["last_attempt_at"]
                last_attempt_at = None if raw_last is None else str(raw_last)
                categories = _as_category_dict(row["failure_categories"])
                categories["abandoned"] = {
                    "detected_at": detected_at,
                    "started_at": str(row["started_at"]),
                    "reason": "stale_running_on_startup",
                    "last_attempt_at": last_attempt_at,
                    "attempts": attempts,
                }
                conn.execute(
                    """
                    UPDATE crawl_runs SET
                        status = 'failed', finished_at = ?, duration_ms = ?,
                        failure_categories = ?
                    WHERE run_id = ? AND status = 'running'
                    """,
                    (
                        detected_at,
                        _elapsed_ms(str(row["started_at"]), now),
                        json.dumps(categories, ensure_ascii=False, sort_keys=True),
                        str(row["run_id"]),
                    ),
                )
                recovered.append(
                    {
                        "run_id": str(row["run_id"]),
                        "started_at": str(row["started_at"]),
                        "last_attempt_at": last_attempt_at,
                        "attempts": attempts,
                        "detected_at": detected_at,
                    }
                )
        return recovered

    # ── 原始响应 ─────────────────────────────────────────────
    def store_raw(
        self, payload: bytes, content_hash: Optional[str] = None, content_type: Optional[str] = None
    ) -> Optional[str]:
        """保存原始响应并登记引用。

        Args:
            payload: 原始字节。
            content_hash: 已知哈希；缺省时由 :class:`RawObjectStore` 从内容算出。
                哈希的**唯一决定处**是存储层——调用方不要自己算一个再传进来，
                否则 ``article_versions.raw_object_hash`` 可能指向不存在的行（外键失败）。
            content_type: 响应 Content-Type（可选）。

        Returns:
            实际存下的内容哈希；未配置 ``raw_store`` 时返回 ``None``
            （此时调用方必须写 NULL，不得引用任何哈希）。
        """
        if self.raw_store is None:
            return None
        digest = self.raw_store.put(payload, content_hash)
        target = self.raw_store.path_for(digest)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO raw_objects(
                    content_hash, byte_size, content_type, stored_path, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(content_hash) DO NOTHING
                """,
                (
                    digest,
                    len(payload),
                    content_type,
                    str(target),
                    format_ts(datetime.now(timezone.utc)),
                ),
            )
        return digest

    # ── 文章增量入库 ─────────────────────────────────────────
    def ingest_source(  # noqa: PLR0917 - 逐字段入库，全部关键字调用
        self,
        run_id: str,
        source_id: str,
        candidates: Sequence[ArticleCandidate],
        raw_object_hash: Optional[str] = None,
        observed_at: Optional[datetime] = None,
        extraction_method: Optional[str] = None,
    ) -> IngestSummary:
        """把一次抓取得到的候选文章增量写入数据库（单事务）。

        Args:
            run_id: 运行 ID（必须已存在）。
            source_id: 信源 ID（必须已在 ``sources`` 表中）。
            candidates: 候选文章（顺序无所谓）。
            raw_object_hash: 本次响应内容的哈希（可选，用于回溯）。
            observed_at: 观察时间；缺省为当前 UTC。
            extraction_method: 新建版本的来源标记（如 legacy 导入的 ``legacy_markdown``）。
                缺省 None = 不写，Feed 采集路径保持原样；只影响**本次新建**的版本行，
                已存在的版本不改写（它是不可变快照，见模块 docstring）。

        Returns:
            :class:`IngestSummary`（新增/更新/未变化/新观察计数）。
        """
        summary = IngestSummary()
        moment = observed_at or datetime.now(timezone.utc)
        stamp = format_ts(moment)
        assert stamp is not None, "moment 一定非 None，format_ts 不会返回 None"
        with self.db.transaction() as conn:
            for candidate in candidates:
                try:
                    resolution = self._resolve_article(conn, source_id, candidate, stamp)
                except IncompleteIdentityError:
                    # 身份不完整的条目**一行都不写**（不建文章/版本/观察，也不按标题判重），
                    # 只留证据 + 计数，然后继续处理同源其余条目。
                    self._record_skipped_identity(
                        conn, run_id, source_id, candidate, stamp, summary
                    )
                    continue
                if resolution.article_id is None:
                    conflict = resolution.conflict
                    assert conflict is not None, "解析结果必须二选一：文章或冲突"
                    # 冲突条目**一行都不写**（不改 canonical_url、不写别名、不新增版本/观察、
                    # 不删任何行），只留证据，然后继续处理同源的其余条目。
                    self._record_identity_conflict(conn, run_id, conflict, summary)
                    continue
                article_id = resolution.article_id
                is_new = resolution.is_new
                fingerprint = content_fingerprint(candidate)
                version_id, changed = self._apply_version(
                    conn,
                    article_id,
                    candidate,
                    fingerprint,
                    stamp,
                    raw_object_hash,
                    extraction_method,
                )
                conn.execute(
                    """
                    UPDATE articles SET last_seen_at = ?, current_version_id = ?, current_hash = ?,
                        first_published_at = COALESCE(first_published_at, ?)
                    WHERE article_id = ?
                    """,
                    (
                        stamp,
                        version_id,
                        fingerprint,
                        format_ts(candidate.published_at),
                        article_id,
                    ),
                )
                inserted = conn.execute(
                    """
                    INSERT INTO article_observations(
                        article_id, run_id, observed_at, seen_version_id)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(article_id, run_id) DO NOTHING
                    """,
                    (article_id, run_id, stamp, version_id),
                )
                if inserted.rowcount:
                    summary.new_observations += 1
                if is_new:
                    summary.new_articles += 1
                elif changed:
                    summary.updated_articles += 1
                else:
                    summary.unchanged_articles += 1
        return summary

    def _resolve_article(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        candidate: ArticleCandidate,
        stamp: str,
    ) -> ArticleResolution:
        """先收集**全部**身份命中，再判定归属；冲突时不写任何行。

        身份键（同信源作用域）：``E`` = ``external_id`` 别名命中，``U`` = ``url`` 别名命中，
        ``C`` = 历史 ``articles.canonical_url`` 兜底命中；``S = E ∪ U ∪ C``。

        | ``|S|`` | 可观察条件 | 结果 |
        |---|---|---|
        | 0 | — | 新建文章（``is_new=True``） |
        | 1 | — | 复用该文章，并把本次观察到的键补成别名 |
        | ≥2 | ``E``、``U`` 各指一篇，``E`` 那篇已有别的 URL | ``external_id_reuse`` |
        | ≥2 | ``E``、``U`` 各指一篇，``E`` 那篇没有 URL | ``multi_key_different_entity`` |
        | ≥2 | ``C`` 命中 ``E ∪ U`` 之外的文章，且 ``E`` 非空 | ``canonical_url_conflict`` |
        | ≥2 | ``C`` 命中 ``E ∪ U`` 之外的文章，且 ``E`` 为空 | ``url_alias_collision`` |

        两行 ``external_id`` 类冲突的区别**不是判定顺序**，而是对已存状态的查询结论：
        ``external_id_reuse`` 命中的那篇文章在 ``articles.canonical_url`` 或 url 别名里已经写着
        一个与本条不同的 URL（这个 GUID 此前跟着别的 URL 出现过）；
        ``multi_key_different_entity`` 命中的那篇文章一个 URL 都没有（当初只靠 GUID 建起来）。
        两者都能用一条 SQL 复现，维护者不必相信这里的副词。

        后两行描述的是**已经存在的历史冲突库**：``articles.canonical_url`` 指向某篇，而同一
        URL 的别名行在另一篇或根本不存在（旧实现逐键 ``break`` + ``ON CONFLICT DO NOTHING``
        能写出这种形状，当前代码已写不出）。``E`` 是否为空区分"还有一个 GUID 可判定归属，
        确实涉及三篇"与"只有 URL 可看，别名已被占用"。

        两条如实声明：单次观测无法区分"GUID 不变但 URL 变了"与"GUID 被复用"（反之亦然），
        唯一判据是**是否产生多实体命中**；标题从不参与身份判定（见
        ``acquisition/normalize.py``）。

        **两个键都缺的条目进不了本表**：:func:`blogfeeds.domain.identity.resolve_identity_keys`
        会在任何查询之前抛 :class:`IncompleteIdentityError`（gotchas G35），调用方据此跳过并
        计数。不要在这里补按标题判重的半个补丁。

        Args:
            conn: 当前事务连接。
            source_id: 信源 ID（身份作用域）。
            candidate: 待入库候选。
            stamp: 本次观察时间（库内格式）。

        Returns:
            :class:`ArticleResolution`（文章或冲突证据，二选一）。

        Raises:
            IncompleteIdentityError: 既无 ``external_id`` 也无可用 URL。
        """
        keys = resolve_identity_keys(external_id=candidate.external_id, url=candidate.url)
        external_hit = self._identity_article(conn, source_id, "external_id", keys.external_id)
        url_hit = self._identity_article(conn, source_id, "url", keys.canonical_url)
        canonical_hit: Optional[int] = None
        if keys.canonical_url:
            # 兼容"历史上没有身份别名、但 canonical_url 相同"的记录
            row = conn.execute(
                "SELECT article_id FROM articles WHERE source_id = ? AND canonical_url = ?",
                (source_id, keys.canonical_url),
            ).fetchone()
            canonical_hit = None if row is None else int(row[0])

        matched = {
            article_id
            for article_id in (external_hit, url_hit, canonical_hit)
            if article_id is not None
        }
        if len(matched) >= 2:
            return ArticleResolution(
                article_id=None,
                is_new=False,
                conflict=IdentityConflict(
                    source_id=source_id,
                    external_id=keys.external_id,
                    url=keys.canonical_url,
                    title=candidate.title,
                    article_ids=tuple(sorted(matched)),
                    kind=self._classify_conflict(conn, keys.canonical_url, external_hit, url_hit),
                    observed_at=stamp,
                ),
            )

        article_id = next(iter(matched), None)
        if article_id is None:
            cursor = conn.execute(
                """
                INSERT INTO articles(source_id, canonical_url, title, first_seen_at, last_seen_at,
                                     current_hash)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source_id, keys.canonical_url, candidate.title, stamp, stamp, ""),
            )
            article_id = int(cursor.lastrowid or 0)
            is_new = True
        else:
            is_new = False
            if keys.canonical_url:
                conn.execute(
                    "UPDATE articles SET canonical_url = COALESCE(canonical_url, ?)"
                    " WHERE article_id = ?",
                    (keys.canonical_url, article_id),
                )

        # 补齐身份别名（同一篇文章可以同时有 external_id 与 url 两种键）
        for identity_type, value in (
            ("external_id", keys.external_id),
            ("url", keys.canonical_url),
        ):
            if not value:
                continue
            conn.execute(
                """
                INSERT INTO article_identities(
                    article_id, source_id, identity_type, identity_value, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_id, identity_type, identity_value) DO NOTHING
                """,
                (article_id, source_id, identity_type, value, stamp),
            )
        return ArticleResolution(article_id=article_id, is_new=is_new, conflict=None)

    def _identity_article(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        identity_type: str,
        identity_value: Optional[str],
    ) -> Optional[int]:
        """某种身份键当前指向哪篇文章（没有键或没命中 -> ``None``）。"""
        if not identity_value:
            return None
        row = conn.execute(
            "SELECT article_id FROM article_identities"
            " WHERE source_id = ? AND identity_type = ? AND identity_value = ?",
            (source_id, identity_type, identity_value),
        ).fetchone()
        return None if row is None else int(row[0])

    def _classify_conflict(
        self,
        conn: sqlite3.Connection,
        candidate_url: Optional[str],
        external_hit: Optional[int],
        url_hit: Optional[int],
    ) -> IdentityConflictKind:
        """给"多实体命中"定性（判定表与证据见 :meth:`_resolve_article` 的 docstring）。"""
        if external_hit is not None and url_hit is not None and external_hit != url_hit:
            # 两个显式键各指一篇：看 external_id 那篇是否已经写着另一个 URL
            if self._owns_url_other_than(conn, external_hit, candidate_url):
                return IdentityConflictKind.EXTERNAL_ID_REUSE
            return IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY
        # 显式键至多命中一篇，剩下的分歧只能来自历史 canonical_url 兜底
        if external_hit is not None:
            return IdentityConflictKind.CANONICAL_URL_CONFLICT
        return IdentityConflictKind.URL_ALIAS_COLLISION

    def _owns_url_other_than(
        self,
        conn: sqlite3.Connection,
        article_id: int,
        candidate_url: Optional[str],
    ) -> bool:
        """该文章是否已持有**一个不同于** ``candidate_url`` 的 URL（canonical_url 或 url 别名）。"""
        values = set()
        row = conn.execute(
            "SELECT canonical_url FROM articles WHERE article_id = ?", (article_id,)
        ).fetchone()
        if row is not None and row[0]:
            values.add(str(row[0]))
        values.update(
            str(alias[0])
            for alias in conn.execute(
                "SELECT identity_value FROM article_identities"
                " WHERE article_id = ? AND identity_type = 'url'",
                (article_id,),
            ).fetchall()
        )
        return any(value != candidate_url for value in values)

    def _record_identity_conflict(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        conflict: IdentityConflict,
        summary: IngestSummary,
    ) -> None:
        """记录一次身份冲突：内存计数 + 冲突表 + ``failure_categories`` + 结构化日志。

        落库键是 ``identity_conflict_<kind>``。**注意值不全是整数**：``failure_categories``
        里还会出现对象值（P2-B.0 的 ``abandoned`` 证据），读它的代码不得假设 ``int``。

        0002 之前这里只有汇总计数与日志；现在同一条冲突还要写进
        ``article_identity_conflicts``（逐条可查的持久证据），原本的计数/日志保持不变——
        两处证据回答的问题不同：汇总回答"这一轮冲突几次"，表回答"哪几篇文章被哪组键
        同时命中"。``article_ids`` 用 JSON 数组文本保存，顺序即判定时的升序。
        """
        kind = conflict.kind.value
        summary.identity_conflicts[kind] = summary.identity_conflicts.get(kind, 0) + 1
        _bump_run_category(conn, run_id, "identity_conflict_" + kind)
        conn.execute(
            """
            INSERT INTO article_identity_conflicts(
                run_id, source_id, kind, external_id, url, title, article_ids, detected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                conflict.source_id,
                kind,
                conflict.external_id,
                conflict.url,
                conflict.title,
                json.dumps(list(conflict.article_ids)),
                conflict.observed_at,
            ),
        )
        logger.warning(
            "ingest.identity_conflict",
            extra={
                "run_id": run_id,
                "source_id": conflict.source_id,
                "kind": kind,
                "external_id": conflict.external_id,
                "url": conflict.url,
                "title": conflict.title,
                "article_ids": list(conflict.article_ids),
                "observed_at": conflict.observed_at,
            },
        )

    def _record_skipped_identity(  # noqa: PLR0917 - 逐字段记录，调用点固定
        self,
        conn: sqlite3.Connection,
        run_id: str,
        source_id: str,
        candidate: ArticleCandidate,
        stamp: str,
        summary: IngestSummary,
    ) -> None:
        """记录一次"无身份跳过"：内存计数 + ``crawl_runs.failure_categories`` + 结构化日志。

        跳过的条目**没有 article_id**，所以写不了 ``article_observations``（外键要求文章存在）。
        可留的证据是"这次观察确实发生过"：``run_id`` / ``source_id`` / 标题 / 观察时间；
        日志与 ``crawl_runs.failure_categories[skipped_no_identity]`` 都能查到。
        """
        summary.skipped_no_identity += 1
        _bump_run_category(conn, run_id, SKIPPED_NO_IDENTITY)
        logger.warning(
            "ingest.skipped_no_identity",
            extra={
                "run_id": run_id,
                "source_id": source_id,
                "title": candidate.title,
                "observed_at": stamp,
                "reason": "missing_external_id_and_url",
            },
        )

    def _apply_version(  # noqa: PLR0917 - 内部方法，调用点固定
        self,
        conn: sqlite3.Connection,
        article_id: int,
        candidate: ArticleCandidate,
        fingerprint: str,
        stamp: Optional[str],
        raw_object_hash: Optional[str],
        extraction_method: Optional[str] = None,
    ) -> Tuple[int, bool]:
        """按内容指纹决定当前版本；返回 ``(version_id, 是否有变化)``。

        判定顺序：
          1. 指纹等于**某个历史版本**（不限最新那个）-> 复用那一行，不新建版本。
             内容回退（A -> B -> A）是真实事件，但重复插入哈希 A 会撞
             ``UNIQUE(article_id, content_hash)``，旧实现因此让整轮采集失败；
             正确行为是把 ``current_version_id`` 指回已有版本。
          2. 指纹等于最新版本 -> 无变化。
          3. 其余 -> 新建 ``version_number + 1``。
        """
        existing = conn.execute(
            "SELECT version_id FROM article_versions WHERE article_id = ? AND content_hash = ?",
            (article_id, fingerprint),
        ).fetchone()
        latest = conn.execute(
            "SELECT version_id, content_hash, version_number FROM article_versions"
            " WHERE article_id = ? ORDER BY version_number DESC LIMIT 1",
            (article_id,),
        ).fetchone()
        if existing is not None:
            # 内容与某个已有版本一致：不新建行；是否"有变化"取决于它是不是当前最新版本
            changed = latest is not None and latest[1] != fingerprint
            return int(existing[0]), changed

        next_number = 1 if latest is None else int(latest[2]) + 1

        cursor = conn.execute(
            """
            INSERT INTO article_versions(
                article_id, version_number, content_hash, title, summary, url, author,
                published_at, updated_at, fetched_at, raw_object_hash, extraction_method,
                feed_content)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                article_id,
                next_number,
                fingerprint,
                candidate.title,
                candidate.summary,
                candidate.url,
                candidate.author,
                format_ts(candidate.published_at),
                format_ts(candidate.updated_at),
                stamp,
                raw_object_hash,
                extraction_method,
                candidate.feed_content,
            ),
        )
        version_id = int(cursor.lastrowid or 0)
        assert stamp is not None
        ensure_initial_snapshot(conn, version_id, stamp)
        return version_id, True

    # ── legacy 导入账本（P2-B Task 6）───────────────────────
    def record_legacy_import(  # noqa: PLR0917 - 逐字段记录，调用点固定
        self,
        run_id: str,
        path: str,
        sha256: str,
        parsed_entries: int,
        inserted_articles: int,
        inserted_versions: int,
        deduplicated: int,
        skipped: int,
        created_at: Optional[datetime] = None,
    ) -> None:
        """登记**一个**被 legacy 导入消费的文件（一行 = 一份 Markdown 快照）。

        ``legacy_import_records`` 回答的是“这一轮到底读了哪些文件、各自摘要与产出多少”：
        文件是只读的历史资产，账本是唯一能让读者核对“消费了什么”的地方（``sha256`` 与
        ``legacy/MANIFEST.json`` 可比）。每次运行都追加新行，不更新旧行——同一文件在不同
        run 里的产出会变化（首次导入 207 篇，第二次 0 篇），历史不能被最后一次覆盖。

        Args:
            run_id: 本次导入的 run（必须已存在）。
            path: 相对 ``legacy_root`` 的 POSIX 路径。
            sha256: 该文件字节的 sha256（同时用于核对 ``legacy/`` 未被改写）。
            parsed_entries: 从该文件解析出的条目数（含被去重/跳过的）。
            inserted_articles: 本次因该文件新建的文章数。
            inserted_versions: 本次因该文件新建的版本数。
            deduplicated: 与同日 summary 重复而被计数的条目数。
            skipped: 被跳过的条目数（原因分布见导入报告）。
            created_at: 写入时间；缺省为当前 UTC。
        """
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO legacy_import_records(
                    run_id, path, sha256, parsed_entries, inserted_articles,
                    inserted_versions, deduplicated, skipped, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    path,
                    sha256,
                    int(parsed_entries),
                    int(inserted_articles),
                    int(inserted_versions),
                    int(deduplicated),
                    int(skipped),
                    format_ts(created_at or datetime.now(timezone.utc)),
                ),
            )

    def finish_import_run(
        self,
        run_id: str,
        *,
        new_articles: int = 0,
        updated_articles: int = 0,
        finished_at: Optional[datetime] = None,
        status: str = "completed",
    ) -> None:
        """收尾一次 **非采集** 的 run（当前唯一使用者是 legacy 导入）。

        为什么不能复用 :meth:`finish_run`：那个入口的参数是一份 ``AcquisitionReport``
        （抓取轮次的字段：attempted/successful/empty/cancelled 信源数），而 legacy 导入根本
        没有抓取，硬造一份报告只会让 ``crawl_runs`` 里出现假的抓取统计。这里只写回真实存在的
        三项：终态、结束时间、实际新增/更新的文章数（``runs list`` 才不会把 207 篇显示成 0）。

        ``duration_ms`` 按 ``started_at`` 到本次结束计算；``run_id`` 不存在时静默不写
        （与 ``UPDATE ... WHERE`` 的语义一致），因为账本行已带 run_id，读者能看出没有收尾。

        Args:
            run_id: 要收尾的 run。
            new_articles: 本次新建的文章数。
            updated_articles: 本次更新（新增版本）的文章数。
            finished_at: 结束时间；缺省为当前 UTC。
            status: 终态，只允许 ``crawl_runs`` 的既有取值（默认 ``completed``）。
        """
        moment = finished_at or datetime.now(timezone.utc)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT started_at FROM crawl_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            started_at = None if row is None else _iso(row[0])
            conn.execute(
                """
                UPDATE crawl_runs SET
                    finished_at = ?, status = ?, duration_ms = ?,
                    new_articles = ?, updated_articles = ?
                WHERE run_id = ?
                """,
                (
                    format_ts(moment),
                    status,
                    _elapsed_ms(started_at, moment),
                    int(new_articles),
                    int(updated_articles),
                    run_id,
                ),
            )

    def registered_source_ids(self) -> Set[str]:
        """返回 ``sources`` 表里的全部信源 ID（注册表快照）。

        legacy 导入用它判定 ``missing_source``：``articles.source_id`` 有外键指向 ``sources``，
        所以“不在注册表里”与“不可能入库”是同一件事——这类条目只能保持 pending，
        等信源同步后再跑一次。
        """
        rows = self.db.conn.execute("SELECT source_id FROM sources").fetchall()
        return {str(row[0]) for row in rows}

    def count_versions(self) -> int:
        """``article_versions`` 的当前行数（legacy 导入据此给出“本次新增了几个版本”）。"""
        return int(self.db.conn.execute("SELECT COUNT(*) FROM article_versions").fetchone()[0])

    # ── 正文提取（P2-B Task 7）───────────────────────────────
    def apply_extraction(self, version_id: int, result: ExtractionResult) -> bool:
        """把一次提取结果回填到版本行，并留下一条 ``extraction_attempts`` 记录（单事务）。

        回填的七列：``content_text`` / ``content_quality`` / ``extraction_method`` /
        ``extractor_version`` / ``extraction_status`` / ``error_reason`` / ``content_length``。
        刻意**不动** ``content_hash``：那是 Feed 内容指纹（身份/版本规则的输入），
        抓回来的正文改不了“这一版 Feed 说了什么”，重跑提取也不得让它变化。

        **不降级规则**：存量版本的等级**高于**本次结果时，只写 attempt 行，版本行的
        ``content_text`` / ``content_quality`` / ``content_length``（连同状态、方法、原因）
        一律保持原样 —— 已经有了 ``L3`` 全文，一次 ``L1`` 的失败重试不得把全文掘成摘要。
        “更高”按 ``L0 < L1 < L2 < L3`` 比较（coverage 顺序，见 :mod:`blogfeeds.domain.quality`）。

        ``extraction_status='not_attempted'`` 的行**不受**上述规则保护：那个状态意味着“还没有
        任何一次提取结论”，它的 ``L1`` 只是 0002 迁移给旧行写的默认值，不是内容。若把它当成
        “更好的存量”，一次 ``L0/skipped``（既无正文也无摘要）就永远写不进去，该行会永远停在
        ``not_attempted`` 而反复被 ``--pending`` 选中（甚至把后面真正待处理的版本饿死）。

        快照、结构块、当前投影和 attempt 同事务；低质量尝试也保存独立快照但不切换投影。
        幂等：同一份 ``result`` 重复应用，版本行逐字段相同，仅每次多一条 attempt 行
        （“一次调用一行”是 attempt 表的本意，它记录**尝试次数**而不是快照）。

        Args:
            version_id: 要回填的版本 id（必须已存在）。
            result: 提取结论（:class:`blogfeeds.processing.extract.ExtractionResult`）。

        Returns:
            ``True`` = 版本行被本次结果覆盖；``False`` = 因不降级只写了 attempt 行。

        Raises:
            StorageError: ``version_id`` 不存在（回填无处可写，不静默丢弃结果）。
        """
        if result.version_id != str(version_id):
            raise StorageError("extraction result version mismatch")
        content_length = None if result.content_text is None else len(result.content_text)
        # 中文注释：attempt 行里的 content_hash 是**提取出来的正文**的指纹（不是版本指纹），
        # 用来回答“两次尝试抽到的正文是否一模一样”；没有正文时就是 NULL。
        extracted_hash = (
            None
            if result.content_text is None
            else hashlib.sha256(result.content_text.encode("utf-8")).hexdigest()
        )
        now = format_ts(datetime.now(timezone.utc))
        assert now is not None, "format_ts(datetime.now()) 不会返回 None"
        with self.db.transaction(immediate=True) as conn:
            ensure_initial_snapshot(conn, version_id, now)
            row = conn.execute(
                "SELECT article_id, content_quality, extraction_status, raw_object_hash"
                " FROM article_versions WHERE version_id = ?",
                (version_id,),
            ).fetchone()
            if row is None:
                raise StorageError("version_id=%s 不存在，提取结果无处回填" % version_id)
            applied = not _is_downgrade(
                stored_quality=str(row["content_quality"]),
                stored_status=str(row["extraction_status"]),
                incoming_quality=result.quality,
            )
            raw_ref = (
                row["raw_object_hash"]
                if result.source_kind in {"feed_content", "feed_summary"}
                else None
            )
            snapshot_id = store_snapshot(
                conn,
                version_id,
                SnapshotInput(
                    text=result.content_text or "",
                    quality=result.quality,
                    method=result.method,
                    extractor_version=result.extractor_version,
                    source_kind=result.source_kind,
                    blocks=result.blocks,
                    raw_sha256=raw_ref or result.raw_sha256,
                    raw_object_ref=raw_ref,
                ),
                now,
            )
            if applied:
                select_snapshot(conn, version_id, snapshot_id)
                conn.execute(
                    """
                    UPDATE article_versions SET
                        content_text = ?, content_quality = ?, extraction_method = ?,
                        extractor_version = ?, extraction_status = ?, error_reason = ?,
                        content_length = ?
                    WHERE version_id = ?
                    """,
                    (
                        result.content_text,
                        result.quality,
                        result.method,
                        result.extractor_version,
                        result.status,
                        result.error_reason,
                        content_length,
                        version_id,
                    ),
                )
            conn.execute(
                """
                INSERT INTO extraction_attempts(
                    article_id, version_id, method, extractor_version, raw_sha256,
                    content_hash, content_length, quality, status, error_reason, created_at,
                    snapshot_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(row["article_id"]),
                    version_id,
                    result.method,
                    result.extractor_version,
                    result.raw_sha256 or raw_ref,
                    extracted_hash,
                    content_length,
                    result.quality,
                    result.status,
                    result.error_reason,
                    now,
                    snapshot_id,
                ),
            )
        logger.debug(
            "extract.applied",
            extra={
                "version_id": version_id,
                "status": result.status,
                "quality": result.quality,
                "applied": applied,
            },
        )
        return applied

    def pending_extraction_versions(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """选出尚未提取过的版本（``extraction_status='not_attempted'``），按版本号升序。

        ``ORDER BY version_id`` 是**续跑契约**的一部分：被处理过的版本写成终态后离开这个集合，
        所以同样的 ``limit`` 第二次调用拿到的是**下一批**，不是同一批。

        Args:
            limit: 本批最多几条；``None`` 表示不设上限。

        Returns:
            版本投影行：``version_id`` / ``article_id`` / ``title`` / ``url`` / ``summary``。
        """
        sql = _EXTRACTION_PROJECTION + " WHERE v.extraction_status = ? ORDER BY v.version_id"
        params: List[Any] = [EXTRACTION_NOT_ATTEMPTED]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(row) for row in self.db.conn.execute(sql, params).fetchall()]

    def current_version_for_extraction(self, article_id: int) -> Optional[Dict[str, Any]]:
        """文章的**当前**版本（``articles.current_version_id``）的提取投影。

        刻意**不看** ``extraction_status``：显式点名一篇文章就是“就算已经试过也再来一次”，
        重试已终态的版本（例如换了一个提取器版本之后）必须办得到。

        Args:
            article_id: 文章 id。

        Returns:
            版本投影行；文章不存在或没有当前版本时返回 ``None``。
        """
        row = self.db.conn.execute(
            _EXTRACTION_PROJECTION
            + " JOIN articles a ON a.current_version_id = v.version_id WHERE a.article_id = ?",
            (article_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def observed_versions_for_extraction(self, run_id: str) -> List[Dict[str, Any]]:
        """本轮（``run_id``）观察到的版本（``fetch --extract`` 用：只提取刚入库的那些）。

        依据 ``article_observations.seen_version_id``，不靠时间窗口推断：同一篇文章被重复观察到
        也只返回一行（``GROUP BY``），并且不包含“以前入库、本轮没被看到”的口径不明版本。

        Args:
            run_id: 运行 id。

        Returns:
            版本投影行（按 ``version_id`` 升序）；该轮没有可提取的版本时为空列表。
        """
        rows = self.db.conn.execute(
            _EXTRACTION_PROJECTION
            + " JOIN article_observations o ON o.seen_version_id = v.version_id"
            " WHERE o.run_id = ? GROUP BY v.version_id ORDER BY v.version_id",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    # ── 查询 ─────────────────────────────────────────────────
    def list_runs(self, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT * FROM crawl_runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.conn.execute(
            "SELECT * FROM crawl_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row else None

    def run_attempts(self, run_id: str) -> List[Dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT * FROM fetch_attempts WHERE run_id = ? ORDER BY attempt_id", (run_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def list_articles(
        self,
        limit: int = 50,
        new_only: bool = False,
        source_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """列出文章（可按"本次运行新增"过滤）。"""
        sql = [
            "SELECT a.article_id, a.source_id, a.title, a.canonical_url,",
            " a.first_seen_at, a.last_seen_at, a.first_published_at, a.current_hash,",
            " v.summary, v.author, v.published_at",
            " FROM articles a LEFT JOIN article_versions v ON v.version_id = a.current_version_id",
        ]
        params: List[Any] = []
        where: List[str] = []
        if source_id:
            where.append("a.source_id = ?")
            params.append(source_id)
        if new_only and run_id:
            where.append(
                "a.article_id IN (SELECT article_id FROM article_observations WHERE run_id = ?)"
            )
            params.append(run_id)
            where.append(
                "a.first_seen_at = (SELECT MIN(observed_at) FROM article_observations"
                " WHERE article_id = a.article_id)"
            )
        if where:
            sql.append(" WHERE " + " AND ".join(where))
        sql.append(" ORDER BY COALESCE(a.first_published_at, a.first_seen_at) DESC LIMIT ?")
        params.append(limit)
        rows = self.db.conn.execute("".join(sql), params).fetchall()
        return [dict(row) for row in rows]

    def article_versions(self, article_id: int) -> List[Dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT * FROM article_versions WHERE article_id = ? ORDER BY version_number",
            (article_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def stats(self) -> Dict[str, Any]:
        conn = self.db.conn
        counts = self.db.table_counts()
        first_published = conn.execute(
            "SELECT MIN(first_published_at) FROM articles WHERE first_published_at IS NOT NULL"
        ).fetchone()[0]
        latest_published = conn.execute(
            "SELECT MAX(first_published_at) FROM articles WHERE first_published_at IS NOT NULL"
        ).fetchone()[0]
        return {
            "table_counts": counts,
            "published_at_range": {
                "earliest": _iso(first_published),
                "latest": _iso(latest_published),
            },
            "raw_objects_bytes": self.raw_store.total_bytes() if self.raw_store else 0,
        }

    def audit_identity(self, limit: int = 20) -> Dict[str, Any]:
        """只读审计：找出"身份不稳定"的历史文章（gotchas G35 的存量）。

        判据与 :meth:`_resolve_article` 的三个身份键**严格互补**：既没有任何
        ``external_id`` / ``url`` 别名，``canonical_url`` 也不是可用 URL（NULL，或非 http(s)
        的占位值）。能被这三个键中任意一个重新命中的行都是稳定的，不算在内。
        这种行只可能来自修复前的代码：修复后的 :meth:`ingest_source` 会把同形状的条目直接跳过。

        **只读**：全是 SELECT，不合并、不删除、不改写。存量怎么处置是人的决定（见
        ``docs/evidence/P2/knowledge-evaluation.md`` 的剩余风险），本方法只负责让它们可见。

        Args:
            limit: 返回的样本条数上限。

        Returns:
            ``{"total_articles", "unstable_articles", "by_source", "samples", "read_only"}``；
            ``samples`` 每条带 ``article_id`` / ``source_id`` / ``title`` / ``canonical_url`` /
            ``first_seen_at`` / ``last_seen_at`` / ``observations`` / ``versions``。
        """
        conn = self.db.conn
        suffix = " FROM articles a " + _UNSTABLE_IDENTITY_WHERE
        total = int(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])
        unstable = int(conn.execute("SELECT COUNT(*) " + suffix).fetchone()[0])
        by_source = [
            {"source_id": str(row[0]), "unstable_articles": int(row[1])}
            for row in conn.execute(
                "SELECT a.source_id, COUNT(*) "
                + suffix
                + " GROUP BY a.source_id ORDER BY COUNT(*) DESC, a.source_id"
            ).fetchall()
        ]
        samples = [
            dict(row)
            for row in conn.execute(
                "SELECT a.article_id, a.source_id, a.title, a.canonical_url,"
                " a.first_seen_at, a.last_seen_at,"
                " (SELECT COUNT(*) FROM article_observations o"
                "   WHERE o.article_id = a.article_id) AS observations,"
                " (SELECT COUNT(*) FROM article_versions v"
                "   WHERE v.article_id = a.article_id) AS versions"
                + suffix
                + " ORDER BY a.article_id LIMIT ?",
                (int(limit),),
            ).fetchall()
        ]
        return {
            "total_articles": total,
            "unstable_articles": unstable,
            "by_source": by_source,
            "samples": samples,
            "read_only": True,
        }

    def raw_referenced_hashes(self) -> Set[str]:
        rows = self.db.conn.execute("SELECT content_hash FROM raw_objects").fetchall()
        return {str(row[0]) for row in rows}


#: 身份不稳定行的 WHERE 条件（与 :meth:`Repository._resolve_article` 的三个身份键互补）。
#: 一条行只要**能**被 external_id 别名、url 别名或非空 canonical_url 中任意一个重新命中，
#: 它就是稳定的；剩下的就是修复前按“宁可重复”写出来的存量。
_UNSTABLE_IDENTITY_WHERE = (
    "WHERE NOT EXISTS (\n"
    "        SELECT 1 FROM article_identities i\n"
    "         WHERE i.article_id = a.article_id AND i.identity_type IN ('external_id', 'url'))\n"
    "  AND (a.canonical_url IS NULL\n"
    "       OR (a.canonical_url NOT LIKE 'http://%' AND a.canonical_url NOT LIKE 'https://%'))"
)


def _is_downgrade(*, stored_quality: str, stored_status: str, incoming_quality: str) -> bool:
    """本次结果是否会把存量内容写成更差的一级（是则不得覆盖）。

    只有当存量**已有提取结论**（``extraction_status`` 不是 ``not_attempted``）时才比较等级：
    ``not_attempted`` 行的等级是迁移默认值，不是内容（判定与理由见
    :meth:`Repository.apply_extraction` 的 docstring）。
    """
    if stored_status == EXTRACTION_NOT_ATTEMPTED:
        return False
    return _QUALITY_RANK[stored_quality] > _QUALITY_RANK[incoming_quality]


def _bump_run_category(conn: sqlite3.Connection, run_id: str, key: str, count: int = 1) -> None:
    """把 ``crawl_runs.failure_categories[key]`` 加 ``count``（单写者，现读现写）。

    刻意**不**校验值类型：整数计数与 ``abandoned`` 这类对象证据混在同一列里，
    非 ``int`` 的旧值按 0 处理（不覆盖、也不假设 ``int``）。
    """
    row = conn.execute(
        "SELECT failure_categories FROM crawl_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    categories = _as_category_dict(None if row is None else row[0])
    previous = categories.get(key, 0)
    categories[key] = (previous if isinstance(previous, int) else 0) + count
    conn.execute(
        "UPDATE crawl_runs SET failure_categories = ? WHERE run_id = ?",
        (json.dumps(categories, ensure_ascii=False, sort_keys=True), run_id),
    )


def _as_category_dict(raw: object) -> Dict[str, Any]:
    """把 ``crawl_runs.failure_categories`` 的原始文本读成字典（坏值/空值 -> 空字典）。

    刻意**不**校验值类型：整数计数与 ``abandoned`` 这类对象证据混在同一列里，
    任何"只允许 ``int``"的假设都会在第一次恢复之后崩掉。
    """
    if raw is None or raw == "":
        return {}
    try:
        loaded = json.loads(str(raw))
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _elapsed_ms(started_at: Optional[str], finished_at: datetime) -> int:
    """``started_at``（库内时间字符串）到 ``finished_at`` 的毫秒数（解析不了时为 0）。"""
    started = parse_ts(started_at)
    if started is None:
        return 0
    return max(0, int((finished_at - started).total_seconds() * 1000))


def _iso(value: Optional[str]) -> Optional[str]:
    """把数据库时间字符串转成 ISO-8601（None 安全）。"""
    parsed = parse_ts(value)
    return parsed.isoformat() if parsed else None
