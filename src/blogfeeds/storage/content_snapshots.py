"""不可变正文与结构块。调用者拥有事务，历史证据使用 Unicode 字符偏移。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Optional, Sequence

from ..domain.errors import StorageError
from ..domain.quality import ContentQuality
from ..processing.html import TextBlock, to_blocks, to_plain_text


@dataclass(frozen=True)
class SnapshotInput:
    """来源与文本共同构成快照身份，采集时间不参与幂等键。"""

    text: str
    quality: str
    method: str
    extractor_version: str
    source_kind: str
    blocks: Sequence[TextBlock] = ()
    raw_sha256: Optional[str] = None
    raw_object_ref: Optional[str] = None


def text_digest(text: str) -> str:
    """按 UTF-8 计算文本哈希，不改变原文本。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def store_snapshot(
    conn: sqlite3.Connection, version_id: int, content: SnapshotInput, created_at: str
) -> int:
    """在已有写事务中保存或复用快照；块必须与完整文本逐字一致。"""
    if not conn.in_transaction:
        raise StorageError("snapshot write requires an enclosing transaction")
    blocks = tuple(block for block in content.blocks if block.text)
    if not blocks and content.text:
        blocks = (TextBlock(kind="plain", text=content.text),)
    if to_plain_text(blocks) != content.text:
        raise StorageError("snapshot text and blocks differ")
    digest = text_digest(content.text)
    identity = text_digest(
        json.dumps(
            [
                digest,
                content.quality,
                content.method,
                content.extractor_version,
                content.source_kind,
                content.raw_sha256,
                content.raw_object_ref,
                [(b.kind, b.text, b.level, b.language) for b in blocks],
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
    row = conn.execute(
        "SELECT snapshot_id FROM content_snapshots WHERE version_id=? AND identity_hash=?",
        (version_id, identity),
    ).fetchone()
    if row is not None:
        return int(row[0])
    cursor = conn.execute(
        """
        INSERT INTO content_snapshots(
            version_id, normalized_text, text_hash, identity_hash, text_length, block_count,
            quality, extraction_method, extractor_version, source_kind, raw_sha256,
            raw_object_ref, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            version_id,
            content.text,
            digest,
            identity,
            len(content.text),
            len(blocks),
            content.quality,
            content.method,
            content.extractor_version,
            content.source_kind,
            content.raw_sha256,
            content.raw_object_ref,
            created_at,
        ),
    )
    snapshot_id = int(cursor.lastrowid or 0)
    start = 0
    for ordinal, block in enumerate(blocks):
        end = start + len(block.text)
        conn.execute(
            """
            INSERT INTO content_blocks(snapshot_id, block_id, kind, start_offset, end_offset,
                                       text_hash, heading_level, language)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot_id,
                ordinal,
                block.kind,
                start,
                end,
                text_digest(block.text),
                block.level,
                block.language,
            ),
        )
        start = end + 2  # 与 to_plain_text 的两个换行严格一致。
    return snapshot_id


def select_snapshot(conn: sqlite3.Connection, version_id: int, snapshot_id: int) -> None:
    """更新当前正文投影，不修改快照本身。"""
    conn.execute(
        """
        INSERT INTO current_content_snapshots(version_id, snapshot_id) VALUES (?, ?)
        ON CONFLICT(version_id) DO UPDATE SET snapshot_id=excluded.snapshot_id
        """,
        (version_id, snapshot_id),
    )


def ensure_initial_snapshot(conn: sqlite3.Connection, version_id: int, stamp: str) -> None:
    """回填仍可读的正文或摘要；历史块、网页原始字节不可凭空复原。"""
    existing = conn.execute(
        "SELECT 1 FROM current_content_snapshots WHERE version_id=?", (version_id,)
    ).fetchone()
    if existing is not None:
        return
    row = conn.execute(
        "SELECT * FROM article_versions WHERE version_id=?", (version_id,)
    ).fetchone()
    if row is None:
        raise StorageError("version does not exist: %s" % version_id)
    stored = row["content_text"]
    if stored is not None and str(stored).strip():
        # 中文注释：旧提取器没有可靠来源和截断证据。保留字节与旧尝试记录，
        # 但 L3 不能继续作为新的证据质量结论。
        quality = str(row["content_quality"])
        if quality == ContentQuality.L3_FULL_CONTENT.value:
            quality = ContentQuality.L2_PARTIAL_CONTENT.value
            if row["extraction_method"] == "feed_inline":
                quality = ContentQuality.L1_FEED_SUMMARY.value
        data = SnapshotInput(
            text=str(stored),
            quality=quality,
            method=str(row["extraction_method"] or "legacy"),
            extractor_version=str(row["extractor_version"] or "unknown"),
            source_kind="legacy_unknown",
        )
        if quality != row["content_quality"]:
            conn.execute(
                "UPDATE article_versions SET content_quality=?, extraction_status=?, "
                "error_reason='legacy_completeness_unverified' WHERE version_id=?",
                (
                    quality,
                    "failed" if quality == ContentQuality.L1_FEED_SUMMARY.value else "partial",
                    version_id,
                ),
            )
    else:
        blocks = tuple(
            block for block in to_blocks(str(row["summary"] or "")) if block.kind != "image"
        )
        text = to_plain_text(blocks)
        raw_ref = row["raw_object_hash"]
        data = SnapshotInput(
            text=text,
            quality=(
                ContentQuality.L1_FEED_SUMMARY.value if text else ContentQuality.L0_TITLE_ONLY.value
            ),
            method="feed_summary" if text else "none",
            extractor_version="initial@1",
            source_kind="feed_summary" if text else "title_only",
            blocks=blocks,
            raw_sha256=raw_ref,
            raw_object_ref=raw_ref,
        )
    select_snapshot(conn, version_id, store_snapshot(conn, version_id, data, stamp))


def backfill_content_snapshots(conn: sqlite3.Connection, stamp: str) -> None:
    """0004 专用一次性回填；与 SQL 和版本 marker 同事务。"""
    rows = conn.execute("SELECT version_id FROM article_versions ORDER BY version_id")
    for row in rows:
        ensure_initial_snapshot(conn, int(row[0]), stamp)


def verify_span(
    conn: sqlite3.Connection, snapshot_id: int, start: int, end: int, quote: str
) -> bool:
    """验证精确文本与全文哈希；不声称验证了语义支持。"""
    row = conn.execute(
        "SELECT normalized_text, text_hash FROM content_snapshots WHERE snapshot_id=?",
        (snapshot_id,),
    ).fetchone()
    if row is None:
        return False
    text = str(row[0])
    valid_range = 0 <= start < end <= len(text)
    return valid_range and text_digest(text) == row[1] and text[start:end] == quote
