-- 0002_article_content.sql —— P2-B Task 3：正文/质量/提取审计 + 身份冲突持久化
--
-- 设计约束：
--   * 不改 0001_initial.sql（它已被 checksum 锁定）；本文件只做增量扩展；
--   * 旧行必须有确定的默认值：``content_quality`` 默认 'L1_FEED_SUMMARY'、
--     ``extraction_status`` 默认 'not_attempted'，下游永远不会读到 NULL 枚举；
--   * 正文直接挂在不可变版本 ``article_versions`` 上（不另建 article_contents）：
--     版本已经是"一次快照"的载体，正文与 title/summary 同生命周期，拆表只会多一次 JOIN；
--   * 身份冲突证据（P2-B.0 只能计数）在这里落成可逐条查询的表；
--   * legacy 导入的逐文件账本也先建表，Task 6 负责写入。

-- ── 版本正文与提取状态 ────────────────────────────────────
-- 中文注释：ALTER TABLE 加 NOT NULL DEFAULT 列时，SQLite 会把默认值写进既有行，
-- 所以 v1 老库的每个版本都会得到 L1 / not_attempted，而不是 NULL。
ALTER TABLE article_versions ADD COLUMN content_text TEXT;
ALTER TABLE article_versions ADD COLUMN content_quality TEXT NOT NULL DEFAULT 'L1_FEED_SUMMARY'
    CHECK (content_quality IN (
        'L0_TITLE_ONLY', 'L1_FEED_SUMMARY', 'L2_PARTIAL_CONTENT', 'L3_FULL_CONTENT'));
ALTER TABLE article_versions ADD COLUMN extraction_method TEXT;
ALTER TABLE article_versions ADD COLUMN extractor_version TEXT;
ALTER TABLE article_versions ADD COLUMN extraction_status TEXT NOT NULL DEFAULT 'not_attempted'
    CHECK (extraction_status IN (
        'not_attempted', 'succeeded', 'partial', 'failed', 'skipped'));
ALTER TABLE article_versions ADD COLUMN error_reason TEXT;
ALTER TABLE article_versions ADD COLUMN content_length INTEGER
    CHECK (content_length IS NULL OR content_length >= 0);

-- ── 文章语言（可空：旧行与未知语言都保留 NULL）─────────────
ALTER TABLE articles ADD COLUMN language TEXT;

-- ── 每次提取尝试（一次调用一行，版本上只保留最后一次结果）──
CREATE TABLE IF NOT EXISTS extraction_attempts (
    attempt_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id        INTEGER NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    version_id        INTEGER NOT NULL REFERENCES article_versions(version_id) ON DELETE CASCADE,
    method            TEXT    NOT NULL,
    extractor_version TEXT    NOT NULL,
    raw_sha256        TEXT,
    content_hash      TEXT,
    content_length    INTEGER CHECK (content_length IS NULL OR content_length >= 0),
    quality           TEXT    NOT NULL
                      CHECK (quality IN (
                          'L0_TITLE_ONLY', 'L1_FEED_SUMMARY',
                          'L2_PARTIAL_CONTENT', 'L3_FULL_CONTENT')),
    status            TEXT    NOT NULL
                      CHECK (status IN ('succeeded', 'partial', 'failed', 'skipped')),
    error_reason      TEXT,
    created_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_extraction_attempts_version
    ON extraction_attempts(version_id, created_at);
CREATE INDEX IF NOT EXISTS idx_extraction_attempts_article
    ON extraction_attempts(article_id, created_at);

-- ── 身份冲突的持久证据（BF-ID-001 的欠账）─────────────────
-- 中文注释：冲突条目本身**不写** articles/versions/observations；这张表是唯一可逐条查询的
-- 证据。``article_ids`` 是 JSON 数组文本（如 '[1, 2]'），保留"哪几篇文章被同时命中"。
CREATE TABLE IF NOT EXISTS article_identity_conflicts (
    conflict_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT REFERENCES crawl_runs(run_id) ON DELETE SET NULL,
    source_id   TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    kind        TEXT NOT NULL
                CHECK (kind IN (
                    'multi_key_different_entity', 'canonical_url_conflict',
                    'url_alias_collision', 'external_id_reuse')),
    external_id TEXT,
    url         TEXT,
    title       TEXT,
    article_ids TEXT NOT NULL CHECK (article_ids <> ''),
    detected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_identity_conflicts_run
    ON article_identity_conflicts(run_id);
CREATE INDEX IF NOT EXISTS idx_identity_conflicts_source
    ON article_identity_conflicts(source_id, detected_at);

-- ── legacy Markdown 导入账本（Task 6 写入）─────────────────
CREATE TABLE IF NOT EXISTS legacy_import_records (
    record_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            TEXT REFERENCES crawl_runs(run_id) ON DELETE SET NULL,
    path              TEXT    NOT NULL,
    sha256            TEXT    NOT NULL,
    parsed_entries    INTEGER NOT NULL DEFAULT 0 CHECK (parsed_entries >= 0),
    inserted_articles INTEGER NOT NULL DEFAULT 0 CHECK (inserted_articles >= 0),
    inserted_versions INTEGER NOT NULL DEFAULT 0 CHECK (inserted_versions >= 0),
    deduplicated      INTEGER NOT NULL DEFAULT 0 CHECK (deduplicated >= 0),
    skipped           INTEGER NOT NULL DEFAULT 0 CHECK (skipped >= 0),
    created_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_legacy_import_records_path
    ON legacy_import_records(path, created_at);
