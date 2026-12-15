# P3-C 应用 API（FastAPI / Jobs / SSE / 安全）— Implementation Plan

> **2026-12-15 修订：** 本 API 技术计划全部归 P3-D（旧 Task1–6），不再代表 P3-C；新增领域端点见 D1。 以 [新版实施计划](2026-12-15-p3-p5-opportunity-engine.md) 及 DATA_MODEL §8 为准；不取消原安全与测试义务。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 FastAPI 暴露与 CLI **完全相同**的业务服务；任务进度来自真实 worker，SSE 可重连，默认仅本地监听且不泄漏任何凭据。

**Architecture:** `api/app.py` 装配依赖（`AppContext` 持有 `Database`/`Repository`/`JobQueue`/服务实例），路由层只做 Pydantic 入参出参与错误映射；`application/*_service.py` 是唯一业务实现（CLI 已在使用）。SPA 由同源静态挂载，`/api/*` 的 404 必须返回 JSON 而不是 index.html。

**Tech Stack:** FastAPI、uvicorn、pydantic v2、现有 SQLite 服务、`sse-starlette` 或手写 `StreamingResponse`

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（D-10、D-11、§4）

## Global Constraints

- 默认 `BLOG_FEEDS_WEB_HOST=127.0.0.1`；绑定非 loopback 必须 `BLOG_FEEDS_WEB_ALLOW_REMOTE=1` **且**配置 `BLOG_FEEDS_WEB_TOKEN`，否则拒绝启动。
- 变更类请求（POST/PATCH/DELETE）必须通过 Origin 同源校验 + `X-Requested-With: blogfeeds`。
- `GET /api/v1/system/config` 不得返回任何 secret，只返回 `api_key_configured: bool`。
- `POST /api/v1/jobs` 只接受白名单 `job_type`，禁止任意 handler 名/任意函数；白名单常量为
  `blogfeeds.application.jobs_service.JOB_TYPES`（P2-C Task 3，9 个含 `TEST_SOURCE`）。
- 任务进度**只能**由持有租约的 worker 写（P2-C 契约：`state='RUNNING'` 且 `lease_token` 匹配）；
  API 与 UI 只读 `jobs.progress_json`，**不得**自己推一个递增进度。
- 耗时操作返回 `202 Accepted` + `job_id`。
- 错误统一 `{"error_code": str, "message": str, "request_id": str}`；不得回显堆栈或路径。
- `/api/*` 未命中返回 JSON 404，**不得**被 SPA fallback 变成 HTML 200。

## Review Focus

- 浏览器带 `Origin: https://evil.example` 的 PATCH：必须 403。
- `GET /api/v1/system/config` 响应里出现任何形如 `sk-…` 的字符串：测试失败。
- SSE 客户端断开后任务继续运行；重连（带 `Last-Event-ID`）不重复整个事件流。
- 任务总数未知时 `progress` 为 `{"completed": n, "total": null}`，前端不得除零。
- 非法分页参数（`limit=0`、`limit=10000`、`offset=-1`）：必须 422，不是 500。

---

## File Structure

```text
src/blogfeeds/api/__init__.py
src/blogfeeds/api/app.py           # create_app() + AppContext + 中间件注册
src/blogfeeds/api/schemas.py       # 全部 Pydantic 请求/响应模型
src/blogfeeds/api/errors.py        # 异常 → HTTP + error_code 映射
src/blogfeeds/api/routes/{dashboard,articles,search,sources,runs,briefings,evidence,jobs,system}.py
src/blogfeeds/api/sse.py           # 事件流 + Last-Event-ID 重放
src/blogfeeds/api/static.py        # SPA 挂载 + API 404 保护
tests/api/                         # httpx TestClient 测试
```

---

### Task 1: `AppContext` + 依赖装配 + 错误映射

**Files:**
- Create: `src/blogfeeds/api/{__init__,app,errors,schemas}.py`
- Test: `tests/api/test_app_boot.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass
  class AppContext:
      settings: Settings
      db: Database
      repo: Repository
      queue: JobQueue
      services: Services      # fetch / knowledge / intelligence / system

  def create_app(context: AppContext | None = None) -> FastAPI
  def get_context(request: Request) -> AppContext        # FastAPI dependency
  ```
- `create_app(None)` 时按 `Settings.from_env()` 构建（供 `blogfeeds serve` 使用）；
  测试注入自己的 context（指向 tmp DB）。

- [ ] **Step 1: 写失败测试**

```python
def test_health_endpoints(tmp_app) -> None:
    client = TestClient(tmp_app)
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200


def test_unknown_api_route_returns_json_404(tmp_app) -> None:
    r = TestClient(tmp_app).get("/api/v1/nope")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["error_code"] == "not_found"


def test_error_envelope_has_request_id(tmp_app) -> None:
    r = TestClient(tmp_app).get("/api/v1/articles?limit=0")
    assert r.status_code == 422
    body = r.json()
    assert set(body) >= {"error_code", "message", "request_id"}
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

```bash
uv add "fastapi>=0.115" "uvicorn[standard]>=0.30" && uv lock
```

- [ ] **Step 4: 运行确认为绿** → `pytest tests/api/test_app_boot.py -v` → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3c): FastAPI 装配（AppContext、统一错误信封、API 404 保护）"`

---

### Task 2: 只读路由（dashboard / articles / search / sources / briefings / evidence）

**Files:**
- Create: `src/blogfeeds/api/routes/*.py`、`src/blogfeeds/api/schemas.py`（补全）
- Test: `tests/api/test_read_routes.py`

**Interfaces:**
- Produces 端点（全部 `GET`，复用 `application/*_service`）：
  `/api/v1/dashboard`、`/api/v1/articles`、`/api/v1/articles/{article_id}`、
  `/api/v1/articles/{article_id}/versions`、`/api/v1/articles/{article_id}/analysis`、
  `/api/v1/search`、`/api/v1/sources`、`/api/v1/sources/{source_id}`、
  `/api/v1/sources/{source_id}/health`、`/api/v1/briefings`、`/api/v1/briefings/{briefing_id}`、
  `/api/v1/briefings/{briefing_id}/revisions`、`/api/v1/evidence/{evidence_id}`、
  `/api/v1/crawl-runs`、`/api/v1/crawl-runs/{run_id}`（`crawl_runs` + `fetch_attempts` 自 P1 就在库里，
  只是没暴露；读它们不需要新业务逻辑）、
  `/api/v1/system/status`（DB 大小、各表计数、队列各状态数量、最后一次 crawl run）、
  `/api/v1/system/usage`（`llm_budget_usage` 的日/累计用量；未配置或未跑过 → `null`，**不写 0**）。
  **不实现 `POST /api/v1/crawl-runs`**：等价能力是 `POST /api/v1/jobs {job_type: FETCH_FEEDS}`，
  两套入口会变成两条状态机（需求 §34 要求耗时操作 202 + job_id，job 已经满足）。此取舍写在
  spec §3.3 的权威清单里，不在两处各说一套。
- 分页契约：`limit` 默认 20，`1..100`；`offset >= 0`；响应含
  `{"items": [...], "total": int, "limit": int, "offset": int}`。
- 时间：响应一律 ISO-8601 带时区；`published_at` 可为 `null`。
- `/api/v1/search` 的每个 item 必须带 `snippet` 与 **`highlights: list[str]`**（直接透传 P2-C
  `SearchHit.highlights`）；**不**在服务端拼 `<mark>` HTML（前端渲染，避免 XSS 面）。

- [ ] **Step 1: 写失败测试**

```python
@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=abc"])
def test_pagination_validation(tmp_app_with_data, query) -> None:
    assert TestClient(tmp_app_with_data).get(f"/api/v1/articles?{query}").status_code == 422


def test_article_detail_matches_service_output(tmp_app_with_data, repo) -> None:
    article_id = repo.scalar("SELECT article_id FROM articles LIMIT 1")
    body = TestClient(tmp_app_with_data).get(f"/api/v1/articles/{article_id}").json()
    assert body["article_id"] == article_id
    assert "versions" in body


def test_dashboard_numbers_come_from_database(tmp_app_with_data, repo) -> None:
    body = TestClient(tmp_app_with_data).get("/api/v1/dashboard").json()
    assert body["configured_sources"] == repo.scalar("SELECT COUNT(*) FROM sources")
    assert body["new_articles_today"] == repo.scalar(
        "SELECT COUNT(*) FROM articles WHERE first_seen_at LIKE ? || '%'", (body["today"],))


def test_search_returns_highlights_and_total(tmp_app_with_data) -> None:
    body = TestClient(tmp_app_with_data).get("/api/v1/search?q=SQLite").json()
    assert body["total"] >= 1 and body["items"][0]["snippet"]
    assert isinstance(body["items"][0]["highlights"], list)   # 透传 P2-C SearchHit.highlights


def test_missing_article_returns_structured_404(tmp_app_with_data) -> None:
    r = TestClient(tmp_app_with_data).get("/api/v1/articles/does-not-exist")
    assert r.status_code == 404 and r.json()["error_code"] == "article_not_found"
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（路由函数体保持 ≤10 行：调用 service + 序列化）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3c): 只读 API（dashboard/articles/search/sources/briefings/evidence）"`

---

### Task 3: Jobs API + 白名单 + 202 语义

**Files:**
- Create: `src/blogfeeds/api/routes/jobs.py`
- Test: `tests/api/test_jobs_api.py`

**Interfaces:**
- Produces：
  `POST /api/v1/jobs`（body `{"job_type": str, "payload": object, "idempotency_key": str | None}`）
  → `202` + `{"job_id", "state"}`；`GET /api/v1/jobs`；`GET /api/v1/jobs/{job_id}`；
  `POST /api/v1/jobs/{job_id}/cancel`；`POST /api/v1/jobs/{job_id}/retry`；
  `PATCH /api/v1/sources/{source_id}`（只改 `enabled`/`name`，同步写 `config/sources.yaml` 与 DB）；
  `POST /api/v1/sources/{source_id}/test`（入队 `TEST_SOURCE`，202 + `job_id`）；
  `POST /api/v1/system/llm/test`（同步调 P3-A provider 的最小 chat 请求；未配置 → `503 llm_not_configured`；
  不落库、不建 job——它只需即时反馈，引入新 job 类型会让白名单与 P2-C 分叉）。
- 白名单**就是** P2-C 的常量，不在 API 层重抄一份：
  ```python
  from blogfeeds.application.jobs_service import JOB_TYPES   # 9 个，含 TEST_SOURCE
  if job_type not in JOB_TYPES: raise UnknownJobType(job_type)   # → 400 unknown_job_type
  ```
  其他 → `400 unknown_job_type`。白名单与 handler 必须同步：`TEST_SOURCE` 的 handler 在 P2-C Task 3 注册。

- [ ] **Step 1: 写失败测试**

```python
def test_whitelisted_job_returns_202_with_id(tmp_app) -> None:
    r = TestClient(tmp_app).post("/api/v1/jobs", json={"job_type": "FETCH_FEEDS", "payload": {"limit": 1}})
    assert r.status_code == 202 and r.json()["job_id"]


@pytest.mark.parametrize("bad", ["DROP_TABLES", "os.system", "__import__"])
def test_arbitrary_job_type_is_rejected(tmp_app, bad) -> None:
    r = TestClient(tmp_app).post("/api/v1/jobs", json={"job_type": bad, "payload": {}})
    assert r.status_code == 400 and r.json()["error_code"] == "unknown_job_type"


def test_cancel_and_retry_roundtrip(tmp_app, queue) -> None:
    job_id = TestClient(tmp_app).post("/api/v1/jobs", json={"job_type": "FETCH_FEEDS", "payload": {}}).json()["job_id"]
    assert TestClient(tmp_app).post(f"/api/v1/jobs/{job_id}/cancel").status_code == 200
    assert TestClient(tmp_app).get(f"/api/v1/jobs/{job_id}").json()["state"] == "CANCELLED"


def test_progress_total_may_be_null(tmp_app, queue) -> None:
    """进度只能由**持有租约的 worker** 写：先 claim 拿到真 token，再 set_progress。

    P2-C 的契约：`set_progress` 的 WHERE 条件是 `state='RUNNING' AND lease_token=?`，
    PENDING 任务上用占位 token 写一定返回 False。所以这里先领取。
    """
    queue.enqueue("FETCH_FEEDS", {})
    claimed = queue.claim(owner="w")
    assert claimed is not None
    assert queue.set_progress(claimed.job_id, claimed.lease_token,
                             {"stage": "fetching", "completed": 3, "total": None}) is True
    body = TestClient(tmp_app).get(f"/api/v1/jobs/{claimed.job_id}").json()
    assert body["progress"]["total"] is None
    assert body["state"] == "RUNNING"
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3c): Jobs API（白名单、202+job_id、取消/重试、进度可为未知总量）"`

---

### Task 4: SSE 事件流（可重连、心跳、终止事件）

**Files:**
- Create: `src/blogfeeds/api/sse.py`、`src/blogfeeds/api/routes/jobs.py`（追加 `/events`）
- Test: `tests/api/test_sse.py`

**Interfaces:**
- Produces：`GET /api/v1/jobs/{job_id}/events`（`text/event-stream`）。
  事件格式：
  ```
  id: <monotonic_seq>
  event: progress | terminal | heartbeat
  data: {"job_id": "...", "state": "...", "progress": {...}, "updated_at": "..."}
  ```
  支持 `Last-Event-ID` 请求头：只发送 `seq > last_id` 的变更；无 header 时**先发一次当前状态快照**。
  终态（`SUCCEEDED|FAILED|CANCELLED|DEAD_LETTER`）后发送 `terminal` 并结束流。
  空闲每 15s 发 `heartbeat`。客户端断开不取消任务。

- [ ] **Step 1: 写失败测试**

```python
def test_first_connection_gets_snapshot_then_heartbeat(tmp_app, queue) -> None:
    job_id = queue.enqueue("FETCH_FEEDS", {})
    with TestClient(tmp_app).stream("GET", f"/api/v1/jobs/{job_id}/events") as r:
        first = next(r.iter_lines())
    assert first.startswith("event: progress")


def test_reconnect_with_last_event_id_skips_old_events(tmp_app, queue) -> None:
    queue.enqueue("FETCH_FEEDS", {})
    claimed = queue.claim(owner="w")
    assert claimed is not None
    queue.set_progress(claimed.job_id, claimed.lease_token,
                       {"stage": "a", "completed": 1, "total": 2})
    seq = 1
    with TestClient(tmp_app).stream("GET", f"/api/v1/jobs/{claimed.job_id}/events",
                                    headers={"Last-Event-ID": str(seq)}) as r:
        lines = [l for l in r.iter_lines() if l.startswith("data:")]
    assert all(json.loads(l[6:])["progress"]["completed"] >= 1 for l in lines)


def test_terminal_event_closes_stream(tmp_app, queue) -> None:
    job = queue.enqueue("FETCH_FEEDS", {})
    claimed = queue.claim(owner="w")
    queue.complete(job.job_id, claimed.lease_token)
    with TestClient(tmp_app).stream("GET", f"/api/v1/jobs/{job.job_id}/events") as r:
        events = [l for l in r.iter_lines() if l.startswith("event:")]
    assert "event: terminal" in events


def test_disconnect_does_not_cancel_job(tmp_app, queue) -> None:
    job_id = queue.enqueue("FETCH_FEEDS", {})
    with TestClient(tmp_app).stream("GET", f"/api/v1/jobs/{job_id}/events") as r:
        next(r.iter_lines())
    assert queue.get(job_id).state is JobState.PENDING
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（用 `StreamingResponse` + `asyncio.sleep`；测试里可注入 `poll_interval=0.01`）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3c): SSE 任务事件（快照/重连/心跳/终止，断开不影响任务）"`

---

### Task 5: 安全中间件 + `serve` 命令 + SPA 挂载

**Files:**
- Create: `src/blogfeeds/api/static.py`、`src/blogfeeds/cli_serve.py`
- Modify: `src/blogfeeds/api/app.py`（中间件）、`src/blogfeeds/cli.py`（`serve`）
- Test: `tests/api/test_api_security.py`、`tests/test_cli_serve.py`

**Interfaces:**
- Produces：`blogfeeds serve [--host 127.0.0.1] [--port 8000] [--no-web]`。
- 中间件：
  1. `HostGuard`：非 loopback 且无 `BLOG_FEEDS_WEB_ALLOW_REMOTE=1`+`BLOG_FEEDS_WEB_TOKEN` → 启动失败（退出码 3）；
  2. `OriginGuard`：变更方法校验 `Origin`/`Referer` 属于 `BLOG_FEEDS_WEB_ALLOWED_ORIGINS`；
  3. `CsrfHeader`：变更方法要求 `X-Requested-With: blogfeeds`；
  4. `RequestSizeLimit`（默认 1 MiB）；
  5. `RequestId` + 结构化访问日志（不记录 body / header 中的 secret）。
- 静态：挂载 `web/dist`；`/api/*` 不在静态处理范围内 → JSON 404；其余路径 fallback `index.html`。

- [ ] **Step 1: 写失败测试**

```python
def test_cross_origin_mutation_is_forbidden(tmp_app) -> None:
    r = TestClient(tmp_app).patch("/api/v1/sources/s1", json={"enabled": False},
                                  headers={"Origin": "https://evil.example", "X-Requested-With": "blogfeeds"})
    assert r.status_code == 403


def test_missing_csrf_header_is_rejected(tmp_app) -> None:
    r = TestClient(tmp_app).patch("/api/v1/sources/s1", json={"enabled": False},
                                  headers={"Origin": "http://testserver"})
    assert r.status_code == 403 and r.json()["error_code"] == "csrf_header_missing"


def test_system_config_never_leaks_secret(tmp_app) -> None:
    body = TestClient(tmp_app).get("/api/v1/system/config").text
    assert "sk-" not in body
    assert json.loads(body)["llm"]["api_key_configured"] in (True, False)


def test_remote_bind_without_token_refuses_to_start(monkeypatch) -> None:
    r = subprocess.run([sys.executable, "feed.py", "serve", "--host", "0.0.0.0", "--no-web"],
                       capture_output=True, text=True,
                       env={**os.environ, "BLOG_FEEDS_WEB_ALLOW_REMOTE": "", "BLOG_FEEDS_WEB_TOKEN": ""})
    assert r.returncode == 3 and "BLOG_FEEDS_WEB_ALLOW_REMOTE" in r.stderr


def test_api_404_is_not_spa_fallback(tmp_app_with_spa) -> None:
    r = TestClient(tmp_app_with_spa).get("/api/v1/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → `pytest tests/api/test_api_security.py -v` → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3c): API 安全中间件 + serve 命令 + SPA 挂载（API 不当 HTML fallback）"`

---

### Task 6: API 契约与安全证据

**Files:**
- Create: `docs/evidence/P3/api-contract.md`、`docs/evidence/P3/security-audit.md`
- Test: `tests/api/test_openapi_contract.py`

- [ ] **Step 1: 导出 OpenAPI 并断言关键契约**

```python
def test_openapi_has_required_paths(tmp_app) -> None:
    paths = set(TestClient(tmp_app).get("/openapi.json").json()["paths"])
    for p in ("/api/v1/dashboard", "/api/v1/articles", "/api/v1/search", "/api/v1/jobs",
              "/api/v1/jobs/{job_id}", "/api/v1/jobs/{job_id}/events",
              "/api/v1/crawl-runs", "/api/v1/crawl-runs/{run_id}",
              "/api/v1/system/status", "/api/v1/system/usage", "/api/v1/system/config",
              "/api/v1/system/llm/test", "/healthz", "/readyz"):
        assert p in paths, p
```

- [ ] **Step 2: 写证据文档**（端点表、错误码表、安全策略逐条 + 对应测试名）

- [ ] **Step 3: 全量门禁**

```bash
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/python -m pytest -q
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
grep -rn "sk-\|api_key" web/dist/assets/*.js | grep -v "api_key_configured" || echo "bundle clean"
```

- [ ] **Step 4: 提交** → `git commit -m "docs(p3c): API 契约与安全证据"`
