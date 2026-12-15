-- Task 11: Feed version and extracted text have independent lifecycles.
ALTER TABLE article_versions ADD COLUMN feed_content TEXT;

CREATE TABLE content_snapshots (
    snapshot_id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES article_versions(version_id) ON DELETE RESTRICT,
    normalized_text TEXT NOT NULL,
    text_hash TEXT NOT NULL CHECK (length(text_hash) = 64),
    identity_hash TEXT NOT NULL CHECK (length(identity_hash) = 64),
    text_length INTEGER NOT NULL CHECK (text_length >= 0),
    block_count INTEGER NOT NULL CHECK (block_count >= 0),
    quality TEXT NOT NULL CHECK (quality IN (
        'L0_TITLE_ONLY', 'L1_FEED_SUMMARY', 'L2_PARTIAL_CONTENT', 'L3_FULL_CONTENT')),
    extraction_method TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN (
        'feed_summary', 'feed_content', 'web_page', 'title_only', 'legacy_unknown', 'unknown')),
    raw_sha256 TEXT CHECK (raw_sha256 IS NULL OR length(raw_sha256) = 64),
    raw_object_ref TEXT REFERENCES raw_objects(content_hash) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    UNIQUE (version_id, identity_hash),
    UNIQUE (version_id, snapshot_id),
    CHECK (raw_object_ref IS NULL OR
           (raw_sha256 IS NOT NULL AND raw_object_ref = raw_sha256))
);

CREATE TABLE content_blocks (
    snapshot_id INTEGER NOT NULL REFERENCES content_snapshots(snapshot_id) ON DELETE RESTRICT,
    block_id INTEGER NOT NULL CHECK (block_id >= 0),
    kind TEXT NOT NULL CHECK (kind IN (
        'plain', 'paragraph', 'heading', 'code', 'table', 'math', 'list', 'image')),
    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
    text_hash TEXT NOT NULL CHECK (length(text_hash) = 64),
    heading_level INTEGER CHECK (heading_level BETWEEN 1 AND 6),
    language TEXT,
    PRIMARY KEY (snapshot_id, block_id)
);

CREATE TABLE current_content_snapshots (
    version_id INTEGER PRIMARY KEY REFERENCES article_versions(version_id) ON DELETE RESTRICT,
    snapshot_id INTEGER NOT NULL,
    FOREIGN KEY (version_id, snapshot_id)
        REFERENCES content_snapshots(version_id, snapshot_id) ON DELETE RESTRICT
);

ALTER TABLE extraction_attempts ADD COLUMN snapshot_id INTEGER
    REFERENCES content_snapshots(snapshot_id) ON DELETE RESTRICT;

-- 禁止静默改写或删除证据；后续受控清理必须显式设计，不能级联抹掉历史。
CREATE TRIGGER content_snapshots_no_update BEFORE UPDATE ON content_snapshots
BEGIN
    SELECT RAISE(ABORT, 'immutable content snapshot');
END;
CREATE TRIGGER content_snapshots_no_delete BEFORE DELETE ON content_snapshots
BEGIN
    SELECT RAISE(ABORT, 'immutable content snapshot');
END;
CREATE TRIGGER content_blocks_no_update BEFORE UPDATE ON content_blocks
BEGIN
    SELECT RAISE(ABORT, 'immutable content block');
END;
CREATE TRIGGER content_blocks_no_delete BEFORE DELETE ON content_blocks
BEGIN
    SELECT RAISE(ABORT, 'immutable content block');
END;
CREATE TRIGGER content_blocks_bounds BEFORE INSERT ON content_blocks
WHEN NOT EXISTS (
    SELECT 1 FROM content_snapshots s WHERE s.snapshot_id = NEW.snapshot_id
    AND NEW.block_id < s.block_count AND NEW.end_offset <= s.text_length
)
BEGIN
    SELECT RAISE(ABORT, 'invalid content block bounds');
END;
CREATE TRIGGER extraction_attempt_snapshot_version BEFORE INSERT ON extraction_attempts
WHEN NEW.snapshot_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM content_snapshots s WHERE s.snapshot_id = NEW.snapshot_id
    AND s.version_id = NEW.version_id
)
BEGIN
    SELECT RAISE(ABORT, 'snapshot version mismatch');
END;
CREATE TRIGGER extraction_attempt_snapshot_update BEFORE UPDATE OF snapshot_id, version_id
ON extraction_attempts
WHEN NEW.snapshot_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM content_snapshots s WHERE s.snapshot_id = NEW.snapshot_id
    AND s.version_id = NEW.version_id
)
BEGIN
    SELECT RAISE(ABORT, 'snapshot version mismatch');
END;

-- REPLACE can bypass delete triggers when recursive_triggers is off; reject duplicates up front.
CREATE TRIGGER content_snapshots_no_replace BEFORE INSERT ON content_snapshots
WHEN EXISTS (
    SELECT 1 FROM content_snapshots s WHERE s.snapshot_id = NEW.snapshot_id
        OR (s.version_id = NEW.version_id AND s.identity_hash = NEW.identity_hash)
)
BEGIN
    SELECT RAISE(ABORT, 'immutable content snapshot');
END;
CREATE TRIGGER content_blocks_no_replace BEFORE INSERT ON content_blocks
WHEN EXISTS (
    SELECT 1 FROM content_blocks b
    WHERE b.snapshot_id = NEW.snapshot_id AND b.block_id = NEW.block_id
)
BEGIN
    SELECT RAISE(ABORT, 'immutable content block');
END;
