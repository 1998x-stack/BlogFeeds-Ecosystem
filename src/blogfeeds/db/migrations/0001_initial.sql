-- 0001_initial.sql —— P1-C 最小持久化 schema
--
-- 设计约束（需求 10）：
--   * 外键开启；WAL；显式事务；busy_timeout；版本化迁移；
--   * 文章身份稳定（同源 external_id / URL 别名），内容变化才产生新版本；
--   * 原始响应按 SHA-256 内容寻址存储，DB 只存引用。

PRAGMA foreign_keys = ON;

-- ── 迁移版本 ───────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT    NOT NULL
);

-- ── 信源快照（来自 config/sources.yaml）────────────────────
CREATE TABLE IF NOT EXISTS sources (
    source_id    TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    feed_url     TEXT NOT NULL UNIQUE,
    website_url  TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    synced_at    TEXT NOT NULL
);

-- ── 信源运行时状态（与配置分离）───────────────────────────
CREATE TABLE IF NOT EXISTS source_state (
    source_id            TEXT PRIMARY KEY REFERENCES sources(source_id) ON DELETE CASCADE,
    etag                 TEXT,
    last_modified        TEXT,
    content_hash         TEXT,
    last_checked_at      TEXT,
    last_success_at      TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_status          TEXT
);

-- ── 采集运行 ───────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS crawl_runs (
    run_id            TEXT PRIMARY KEY,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL DEFAULT 'running'
                      CHECK (status IN ('running', 'completed', 'cancelled', 'failed')),
    configured_sources INTEGER NOT NULL DEFAULT 0,
    enabled_sources    INTEGER NOT NULL DEFAULT 0,
    attempted_sources  INTEGER NOT NULL DEFAULT 0,
    successful_sources INTEGER NOT NULL DEFAULT 0,
    not_modified_sources INTEGER NOT NULL DEFAULT 0,
    empty_sources      INTEGER NOT NULL DEFAULT 0,
    failed_sources     INTEGER NOT NULL DEFAULT 0,
    cancelled_sources  INTEGER NOT NULL DEFAULT 0,
    new_articles       INTEGER NOT NULL DEFAULT 0,
    updated_articles   INTEGER NOT NULL DEFAULT 0,
    duration_ms        INTEGER NOT NULL DEFAULT 0,
    failure_categories TEXT NOT NULL DEFAULT '{}'
);

-- ── 每次抓取尝试（可追踪每个信源每一次请求）───────────────
CREATE TABLE IF NOT EXISTS fetch_attempts (
    attempt_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT NOT NULL REFERENCES crawl_runs(run_id) ON DELETE CASCADE,
    source_id     TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    status        TEXT NOT NULL,
    http_status   INTEGER,
    error_code    TEXT,
    error_message TEXT,
    elapsed_ms    INTEGER NOT NULL DEFAULT 0,
    content_hash  TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fetch_attempts_run ON fetch_attempts(run_id, source_id);

-- ── 原始响应对象（内容寻址）───────────────────────────────
CREATE TABLE IF NOT EXISTS raw_objects (
    content_hash TEXT PRIMARY KEY,
    byte_size    INTEGER NOT NULL,
    content_type TEXT,
    stored_path  TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

-- ── 文章（实体）───────────────────────────────────────────
CREATE TABLE IF NOT EXISTS articles (
    article_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id         TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    canonical_url     TEXT,
    title             TEXT NOT NULL,
    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL,
    first_published_at TEXT,
    current_version_id INTEGER,
    current_hash      TEXT NOT NULL,
    UNIQUE (source_id, canonical_url)
);
CREATE INDEX IF NOT EXISTS idx_articles_source ON articles(source_id);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(first_published_at);

-- ── 文章身份别名（外部 ID / URL 别名）─────────────────────
-- 同一文章在同一信源下可能有多个身份键；唯一约束保证不会为同一键建两篇文章。
CREATE TABLE IF NOT EXISTS article_identities (
    article_id     INTEGER NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    source_id      TEXT    NOT NULL,
    identity_type  TEXT    NOT NULL CHECK (identity_type IN ('external_id', 'url')),
    identity_value TEXT    NOT NULL,
    created_at     TEXT    NOT NULL,
    PRIMARY KEY (source_id, identity_type, identity_value)
);
CREATE INDEX IF NOT EXISTS idx_identities_article ON article_identities(article_id);

-- ── 文章版本（内容变化才新增）─────────────────────────────
CREATE TABLE IF NOT EXISTS article_versions (
    version_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id     INTEGER NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    content_hash   TEXT    NOT NULL,
    title          TEXT    NOT NULL,
    summary        TEXT,
    url            TEXT,
    author         TEXT,
    published_at   TEXT,
    updated_at     TEXT,
    fetched_at     TEXT    NOT NULL,
    raw_object_hash TEXT REFERENCES raw_objects(content_hash) ON DELETE SET NULL,
    UNIQUE (article_id, version_number),
    UNIQUE (article_id, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_versions_article ON article_versions(article_id);

-- ── 观察记录（每次运行看到该文章一次）────────────────────
CREATE TABLE IF NOT EXISTS article_observations (
    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id     INTEGER NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    run_id         TEXT    NOT NULL REFERENCES crawl_runs(run_id) ON DELETE CASCADE,
    observed_at    TEXT    NOT NULL,
    seen_version_id INTEGER REFERENCES article_versions(version_id) ON DELETE SET NULL,
    UNIQUE (article_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_observations_run ON article_observations(run_id);
