"""P2-C Task 1：任务队列增量迁移与持久状态约束。"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from pathlib import Path
from typing import Iterator

import pytest

from blogfeeds.storage.database import MIGRATIONS_DIR, Database

STAMP = "2026-12-15T00:00:00.000000Z"
INSERT_JOB = (
    "INSERT INTO jobs(job_id, job_type, payload_json, state, "
    "available_at, created_at, updated_at, idempotency_key)"
    " VALUES (?, ?, '{}', 'PENDING', ?, ?, ?, ?)"
)


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[Database]:
    with Database(tmp_path / "jobs.db") as database:
        assert database.migrate() == [1, 2, 3, 4]
        yield database


def seed_job(db: Database, job_id: str, key: str | None = None) -> None:
    """插入合法的待领取任务。"""
    with db.transaction() as conn:
        conn.execute(INSERT_JOB, (job_id, "FETCH_FEEDS", STAMP, STAMP, STAMP, key))


def test_jobs_table_shape_and_migration_checksum(db: Database) -> None:
    cols = {row[1] for row in db.conn.execute("PRAGMA table_info(jobs)")}
    assert cols == {
        "job_id",
        "job_type",
        "payload_json",
        "idempotency_key",
        "state",
        "priority",
        "attempt_count",
        "max_attempts",
        "available_at",
        "lease_owner",
        "lease_until",
        "lease_token",
        "last_error",
        "progress_json",
        "created_at",
        "updated_at",
        "completed_at",
    }
    indexes = {row[1] for row in db.conn.execute("PRAGMA index_list(jobs)")}
    assert {"idx_jobs_claim", "idx_jobs_expired", "idx_jobs_lease_token"} <= indexes
    checksum = hashlib.sha256((MIGRATIONS_DIR / "0003_jobs_and_fts.sql").read_bytes())
    row = db.conn.execute("SELECT checksum FROM schema_migrations WHERE version = 3").fetchone()
    assert row[0] == checksum.hexdigest()
    assert db.migrate() == []
    assert db.verify_applied_migrations() == [1, 2, 3, 4]
    assert db.integrity_check() == "ok"
    assert db.foreign_key_check() == []


@pytest.mark.parametrize(
    "assignment",
    [
        "state='BOGUS'",
        "attempt_count=-1",
        "max_attempts=0",
        "attempt_count=4",
        "state='RUNNING'",
        "state='SUCCEEDED'",
        "lease_token='orphan'",
        "completed_at='t'",
        "idempotency_key=''",
        "priority=0.5",
    ],
)
def test_invalid_job_state_is_rejected(db: Database, assignment: str) -> None:
    seed_job(db, "j1")
    # 参数来自上面的固定测试向量，不接受用户输入。
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute("UPDATE jobs SET " + assignment + " WHERE job_id='j1'")
    assert db.conn.execute("SELECT state FROM jobs").fetchone()[0] == "PENDING"


def test_idempotency_key_is_scoped_to_job_type(db: Database) -> None:
    seed_job(db, "j1", "same")
    with pytest.raises(sqlite3.IntegrityError):
        seed_job(db, "j2", "same")
    with db.transaction() as conn:
        conn.execute(INSERT_JOB, ("j2", "EXTRACT", STAMP, STAMP, STAMP, "same"))
    seed_job(db, "j3")
    seed_job(db, "j4")
    assert db.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 4


def test_running_and_terminal_rows_are_consistent(db: Database) -> None:
    seed_job(db, "j1")
    seed_job(db, "j2")
    claim = (
        "UPDATE jobs SET state='RUNNING', attempt_count=1, lease_owner='w',"
        " lease_until=?, lease_token='token' WHERE job_id=?"
    )
    with db.transaction(immediate=True) as conn:
        conn.execute(claim, (STAMP, "j1"))
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute(claim, (STAMP, "j2"))
    with db.transaction(immediate=True) as conn:
        conn.execute(
            "UPDATE jobs SET state='SUCCEEDED', lease_owner=NULL, lease_until=NULL,"
            " lease_token=NULL, completed_at=? WHERE job_id='j1'",
            (STAMP,),
        )
    row = db.conn.execute(
        "SELECT state, lease_token, completed_at FROM jobs WHERE job_id='j1'"
    ).fetchone()
    assert row[:] == ("SUCCEEDED", None, STAMP)


def test_upgrade_v2_preserves_existing_data_and_checksums(tmp_path: Path) -> None:
    prior = tmp_path / "v2_migrations"
    prior.mkdir()
    for name in ("0001_initial.sql", "0002_article_content.sql"):
        shutil.copy2(MIGRATIONS_DIR / name, prior / name)
    with Database(tmp_path / "upgrade.db") as db:
        assert db.migrate(prior) == [1, 2]
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO sources(source_id, name, feed_url, synced_at)"
                " VALUES ('s1', 'source', 'https://example.invalid/feed', ?)",
                (STAMP,),
            )
        before = db.conn.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert db.migrate() == [3, 4]
        after = db.conn.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert after[:2] == before
        assert db.conn.execute("SELECT name FROM sources").fetchone()[0] == "source"
        assert db.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
