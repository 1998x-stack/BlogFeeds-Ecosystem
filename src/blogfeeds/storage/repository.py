"""数据仓储：运行记录、抓取尝试、文章增量入库（P1-C）。

文章身份解析顺序（需求 10.2）
-----------------------------
1. 同一信源内的稳定 ``external_id``（GUID/ID）；
2. 已验证的 URL 别名（``article_identities`` 里 type=url 的历史键）；
3. 保守规范化后的 URL；
4. 以上都无 -> **不复用**任何已有记录，新建独立文章（宁可重复，不可错并）。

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
单写者：所有写操作都在 :meth:`Repository.ingest_source` 内部的**一个事务**里完成，
调用方（采集引擎）在写阶段串行调用，避免 SQLite 并发写竞争。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..acquisition.normalize import ArticleCandidate
from ..domain.sources import FeedSource
from ..runtime.logging import get_logger
from .database import Database, format_ts, parse_ts
from .raw_store import RawObjectStore

logger = get_logger("db.repository")


@dataclass
class IngestSummary:
    """一次信源入库的结果。"""

    new_articles: int = 0
    updated_articles: int = 0
    unchanged_articles: int = 0
    new_observations: int = 0

    def merge(self, other: IngestSummary) -> None:
        self.new_articles += other.new_articles
        self.updated_articles += other.updated_articles
        self.unchanged_articles += other.unchanged_articles
        self.new_observations += other.new_observations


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
    def start_run(self, run_id: str, started_at: datetime, report_like: Any) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO crawl_runs(
                    run_id, started_at, status, configured_sources, enabled_sources)
                VALUES (?, ?, 'running', ?, ?)
                ON CONFLICT(run_id) DO NOTHING
                """,
                (
                    run_id,
                    format_ts(started_at),
                    int(getattr(report_like, "configured_sources", 0)),
                    int(getattr(report_like, "enabled_sources", 0)),
                ),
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
        """把运行汇总写回 ``crawl_runs``。"""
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
    def ingest_source(
        self,
        run_id: str,
        source_id: str,
        candidates: Sequence[ArticleCandidate],
        raw_object_hash: Optional[str] = None,
        observed_at: Optional[datetime] = None,
    ) -> IngestSummary:
        """把一次抓取得到的候选文章增量写入数据库（单事务）。

        Args:
            run_id: 运行 ID（必须已存在）。
            source_id: 信源 ID（必须已在 ``sources`` 表中）。
            candidates: 候选文章（顺序无所谓）。
            raw_object_hash: 本次响应内容的哈希（可选，用于回溯）。
            observed_at: 观察时间；缺省为当前 UTC。

        Returns:
            :class:`IngestSummary`（新增/更新/未变化/新观察计数）。
        """
        summary = IngestSummary()
        moment = observed_at or datetime.now(timezone.utc)
        stamp = format_ts(moment)
        with self.db.transaction() as conn:
            for candidate in candidates:
                article_id, is_new = self._resolve_article(conn, source_id, candidate, stamp)
                fingerprint = content_fingerprint(candidate)
                version_id, changed = self._apply_version(
                    conn, article_id, candidate, fingerprint, stamp, raw_object_hash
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
        stamp: Optional[str],
    ) -> Tuple[int, bool]:
        """按"外部 ID -> URL 别名 -> 规范化 URL"顺序解析文章身份。"""
        keys: List[Tuple[str, str]] = []
        if candidate.external_id:
            keys.append(("external_id", candidate.external_id))
        if candidate.url:
            keys.append(("url", candidate.url))

        found: Optional[int] = None
        for identity_type, value in keys:
            row = conn.execute(
                "SELECT article_id FROM article_identities"
                " WHERE source_id = ? AND identity_type = ? AND identity_value = ?",
                (source_id, identity_type, value),
            ).fetchone()
            if row is not None:
                found = int(row[0])
                break

        if found is None and candidate.url:
            # 兼容"历史上没有身份别名、但 canonical_url 相同"的记录
            row = conn.execute(
                "SELECT article_id FROM articles WHERE source_id = ? AND canonical_url = ?",
                (source_id, candidate.url),
            ).fetchone()
            if row is not None:
                found = int(row[0])

        if found is None:
            cursor = conn.execute(
                """
                INSERT INTO articles(source_id, canonical_url, title, first_seen_at, last_seen_at,
                                     current_hash)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source_id, candidate.url, candidate.title, stamp, stamp, ""),
            )
            article_id = int(cursor.lastrowid or 0)
            is_new = True
        else:
            article_id = found
            is_new = False
            if candidate.url:
                conn.execute(
                    "UPDATE articles SET canonical_url = COALESCE(canonical_url, ?)"
                    " WHERE article_id = ?",
                    (candidate.url, article_id),
                )

        # 补齐身份别名（同一篇文章可以同时有 external_id 与 url 两种键）
        for identity_type, value in keys:
            conn.execute(
                """
                INSERT INTO article_identities(
                    article_id, source_id, identity_type, identity_value, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_id, identity_type, identity_value) DO NOTHING
                """,
                (article_id, source_id, identity_type, value, stamp),
            )
        return article_id, is_new

    def _apply_version(  # noqa: PLR0917 - 内部方法，调用点固定
        self,
        conn: sqlite3.Connection,
        article_id: int,
        candidate: ArticleCandidate,
        fingerprint: str,
        stamp: Optional[str],
        raw_object_hash: Optional[str],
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
                published_at, updated_at, fetched_at, raw_object_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            ),
        )
        return int(cursor.lastrowid or 0), True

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

    def raw_referenced_hashes(self) -> Set[str]:
        rows = self.db.conn.execute("SELECT content_hash FROM raw_objects").fetchall()
        return {str(row[0]) for row in rows}


def _iso(value: Optional[str]) -> Optional[str]:
    """把数据库时间字符串转成 ISO-8601（None 安全）。"""
    parsed = parse_ts(value)
    return parsed.isoformat() if parsed else None
