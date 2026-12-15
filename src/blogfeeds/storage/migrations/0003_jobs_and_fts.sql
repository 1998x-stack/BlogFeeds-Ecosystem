-- P2-C Task 1：持久任务队列；FTS 在后续独立迁移 0005。
-- 所有时间戳由应用层统一写入 UTC；JSON 由应用层校验，不依赖 JSON1。
CREATE TABLE jobs (
    job_id          TEXT PRIMARY KEY NOT NULL CHECK (length(trim(job_id)) > 0),
    job_type        TEXT NOT NULL CHECK (length(trim(job_type)) > 0),
    payload_json    TEXT NOT NULL,
    idempotency_key TEXT,
    state           TEXT NOT NULL CHECK (state IN (
                        'PENDING', 'RUNNING', 'RETRY_WAIT', 'SUCCEEDED',
                        'FAILED', 'CANCELLED', 'DEAD_LETTER')),
    priority        INTEGER NOT NULL DEFAULT 0 CHECK (typeof(priority) = 'integer'),
    attempt_count   INTEGER NOT NULL DEFAULT 0 CHECK (
                        typeof(attempt_count) = 'integer' AND attempt_count >= 0),
    max_attempts    INTEGER NOT NULL DEFAULT 3 CHECK (
                        typeof(max_attempts) = 'integer' AND max_attempts >= 1),
    available_at    TEXT NOT NULL,
    lease_owner     TEXT,
    lease_until     TEXT,
    lease_token     TEXT,
    last_error      TEXT,
    progress_json   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    completed_at    TEXT,
    UNIQUE (job_type, idempotency_key),
    CHECK (attempt_count <= max_attempts),
    CHECK (idempotency_key IS NULL OR length(trim(idempotency_key)) > 0),
    CHECK (
        (state = 'RUNNING' AND attempt_count > 0
            AND lease_owner IS NOT NULL AND length(trim(lease_owner)) > 0
            AND lease_until IS NOT NULL
            AND lease_token IS NOT NULL AND length(trim(lease_token)) > 0)
        OR (state <> 'RUNNING' AND lease_owner IS NULL
            AND lease_until IS NULL AND lease_token IS NULL)
    ),
    CHECK (
        (state IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'DEAD_LETTER')
            AND completed_at IS NOT NULL)
        OR (state IN ('PENDING', 'RUNNING', 'RETRY_WAIT') AND completed_at IS NULL)
    )
);
CREATE INDEX idx_jobs_claim ON jobs(state, available_at, priority);
CREATE INDEX idx_jobs_expired ON jobs(state, lease_until);
CREATE UNIQUE INDEX idx_jobs_lease_token ON jobs(lease_token) WHERE lease_token IS NOT NULL;
