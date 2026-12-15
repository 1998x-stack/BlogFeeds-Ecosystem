# P3-D Web Intelligence Workspace（React / 设计系统 / Reader / E2E）— Implementation Plan

> **2026-12-15 修订：** 保留原 Web 任务；默认首页 Opportunities，新增 D2 页面/E2E；旧 Task9 Gate 在 D3 最后执行。 以 [新版实施计划](2026-12-15-p3-p5-opportunity-engine.md) 及 DATA_MODEL §8 为准；不取消原安全与测试义务。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付一个专业、克制、可长时间技术阅读的本地工作台：Dashboard / Daily Brief / Articles / Reader / Search / Sources / Jobs / Settings + Evidence Inspector，全部连接真实 API，并通过 18 项真实浏览器 E2E。

**Architecture:** React 19 + TS strict + Vite；TanStack Query 管服务端状态，URL 管筛选/分页/日期，localStorage 只管展示偏好；SSE 仅作通知，权威读走 `GET /api/v1/jobs/{id}`。样式用 CSS 变量 + 工具类，不引入多套 UI 框架。

**Tech Stack:** React、TypeScript（strict）、Vite、React Router、TanStack Query、Tailwind CSS、lucide-react、react-markdown + remark-gfm + rehype-katex + rehype-highlight、Vitest、Playwright

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（D-10、D-11、§4）

## Global Constraints

- 默认中文界面；保留英文标题、代码与技术术语原文。
- 禁止 `dangerouslySetInnerHTML`（除经 `react-markdown` 且关闭 raw HTML）；禁止执行文章内 JS。
- 禁止把 API Key 写入任何 `VITE_*`、bundle、localStorage、sessionStorage、日志或 URL。
- 禁止 `setInterval` 模拟进度；`total` 未知时渲染不确定态且**不得除零**。
- 所有页面必须有 loading / empty / error / retry 四态；错误文案不显示堆栈。
- 颜色对比度：正文文字 ≥ 4.5:1，次要文字 ≥ 4.5:1（用 `--text-secondary: #79828D` 时需实测）。
- 断点必须实测 1440 / 1280 / 768 / 390，无横向溢出。
- 不复制 Readwise/Feedly/NotebookLM/Linear 的品牌视觉。

## Review Focus

- 中文长标题（40+ 字）在 390px 下换行不截断、不横向溢出。
- 文章正文含 `<script>` 与 `<img>`：脚本不执行、图片默认不加载。
- 搜索输入含 `"`、`*`、`(`：前端不崩，后端 422 时展示可读错误。
- Brief 中点击 claim 证据：打开的是**该历史版本**，不是最新版本。
- 刷新页面时正在运行的任务仍能在 Jobs 页看到并显示真实进度。

---

## File Structure

```text
web/
├── package.json  package-lock.json  vite.config.ts  tsconfig.json  index.html
├── playwright.config.ts  vitest.config.ts
└── src/
    ├── app/{App.tsx,router.tsx,providers.tsx}
    ├── pages/{Dashboard,DailyBrief,Articles,ArticleReader,Search,Sources,Jobs,Settings}.tsx
    ├── features/{articles,briefings,evidence,sources,jobs}/   # hooks + 局部组件
    ├── components/layout/{AppShell,Sidebar,TopBar}.tsx
    ├── components/ui/{Button,Empty,ErrorState,Spinner,Pagination,Badge}.tsx
    ├── components/reader/{ArticleBody,CodeBlock,MathBlock}.tsx
    ├── hooks/{useTheme,useReaderPrefs,useJobEvents}.ts
    ├── services/{api.ts,events.ts}
    ├── styles/{tokens.css,globals.css}
    └── types/api.ts
e2e/                          # Playwright 规格
docs/evidence/P3/{frontend-acceptance.md,screenshots/}
```

---

### Task 1: 脚手架 + 设计令牌 + AppShell

**Files:**
- Create: `web/package.json`、`vite.config.ts`、`tsconfig.json`、`index.html`、`src/main.tsx`、
  `src/app/{App,router,providers}.tsx`、`src/styles/{tokens,globals}.css`、
  `src/components/layout/{AppShell,Sidebar,TopBar}.tsx`
- Create: `docs/UI_UX.md`（需求 §9 / §60 要求的权威文档；此前**无任何任务创建它**，
  Task 9 只“修改”它——没有创建它的任务就会出现修改不存在的文件）
- Test: `web/src/app/App.test.tsx`

**Interfaces:**
- Produces：`router.tsx` 导出 `routes`（`/`、`/brief`、`/brief/:date`、`/articles`、`/articles/:id`、
  `/search`、`/sources`、`/jobs`、`/settings`）；`useTheme()` 返回
  `{theme: "light"|"dark"|"system", setTheme}`；`AppShell` 提供 `sidebarCollapsed`、
  `toggleSidebar`、右侧 `inspector` 插槽。

- [ ] **Step 1: 写失败测试**

```tsx
it("renders the shell with navigation in Chinese", () => {
  render(<App />, { wrapper: TestProviders });
  expect(screen.getByRole("navigation")).toBeInTheDocument();
  for (const label of ["总览", "日报", "文章", "检索", "信源", "任务", "设置"]) {
    expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
  }
});

it("persists theme choice and supports system", () => {
  const { result } = renderHook(() => useTheme());
  act(() => result.current.setTheme("dark"));
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(localStorage.getItem("blogfeeds.theme")).toBe("dark");
});
```

- [ ] **Step 2: 运行确认失败** → `cd web && npm run test -- App` → FAIL

- [ ] **Step 3: 搭建**

```bash
cd web && npm init -y && npm i react react-dom react-router-dom @tanstack/react-query lucide-react
npm i -D vite @vitejs/plugin-react typescript @types/react @types/react-dom vitest @testing-library/react @testing-library/user-event jsdom tailwindcss postcss autoprefixer
```

`tokens.css` 必须含 spec 的颜色（`--background:#F8F9FB`、`--surface:#FFFFFF`、
`--text-primary:#20252B`、`--text-secondary:#79828D`、`--border:#E3E6EA`、`--accent:#276E68`）
**外加**暗色语义覆盖 `[data-theme="dark"]`。字体栈：
UI `Inter, system-ui, "Noto Sans SC", sans-serif`；阅读 `"Source Serif 4", "Noto Serif SC", Georgia, serif`；
代码 `"JetBrains Mono", ui-monospace, monospace`（**不依赖 CDN**）。

- [ ] **Step 4: 运行确认为绿** → `npm run test -- App` → PASS；`npm run typecheck` 无错误

- [ ] **Step 5: 写 `docs/UI_UX.md` 初版**（设计令牌 + 布局 + 路由表先落文档，后续页面任务只追加章节）

最少包含：设计令牌（颜色/字阶/间距/圆角/动效与 `prefers-reduced-motion`）、四断点、
八个页面与路由的对应、侧边栏/检查器/全屏阅读的交互、无障碍基线（焦点可见、键盘路径、对比度）、
以及“**进度不得假推进**”（D-11）与“**不在服务端拼 HTML 高亮**”（`highlights` 由前端渲染）两条硬约束。

- [ ] **Step 6: 提交** → `git commit -m "feat(p3d): web 脚手架 + 设计令牌 + AppShell（明暗主题）+ docs/UI_UX.md"`

---

### Task 2: API 客户端 + 类型 + 错误/加载基元

**Files:**
- Create: `src/services/api.ts`、`src/types/api.ts`、`src/components/ui/{Empty,ErrorState,Spinner,Pagination,Badge}.tsx`
- Test: `src/services/api.test.ts`

**Interfaces:**
- Produces：
  ```ts
  export const API_BASE = "/api/v1";
  export class ApiError extends Error { constructor(public code: string, public status: number, message: string) }
  export async function apiGet<T>(path: string, params?: Record<string, string | number | undefined>): Promise<T>
  export async function apiSend<T>(method: "POST" | "PATCH" | "DELETE", path: string, body?: unknown): Promise<T>
  ```
- `apiSend` 必须附带 `X-Requested-With: blogfeeds`（P3-C 的 CSRF 契约）。
- 类型 `Article`、`ArticleVersion`、`SearchHit`、`Source`、`Job`、`Briefing`、`Evidence`、
  `DashboardStats` 与后端 Pydantic schema 字段一一对应（用 `/openapi.json` 校对）。

- [ ] **Step 1: 写失败测试**

```ts
it("sends the csrf header on mutations", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ ok: true }));
  await apiSend("POST", "/jobs", { job_type: "FETCH_FEEDS" });
  const [, init] = fetchSpy.mock.calls[0];
  expect((init?.headers as Record<string, string>)["X-Requested-With"]).toBe("blogfeeds");
});

it("maps backend error envelope to ApiError", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    jsonResponse({ error_code: "article_not_found", message: "no such article", request_id: "r1" }, 404));
  await expect(apiGet("/articles/x")).rejects.toMatchObject({ code: "article_not_found", status: 404 });
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): API 客户端（CSRF 头、错误信封映射、类型化契约）"`

---

### Task 3: Dashboard（真实统计 + 触发动作为任务）

**Files:**
- Create: `src/pages/Dashboard.tsx`、`src/features/jobs/useCreateJob.ts`
- Test: `src/pages/Dashboard.test.tsx`

**Interfaces:**
- Consumes：`GET /api/v1/dashboard`、`POST /api/v1/jobs`
- Produces：`useCreateJob()` → `{create, isPending, jobId}`；按钮"立即采集 / 分析待处理 / 生成日报 / 运行全流程"各自入队对应 `job_type`，**入队后跳转 Jobs 页显示真实进度**。

> 口径提醒：下面 mock 里的 `new_articles_today: 741` 抄自 P1 审计，那个数是**截断下限**
> （每源只入库前 10 条，见 `docs/evidence/live-source-audit.md` 顶部警示）；它只是前端测试的假数据，
> 不代表真实文章量，P2-C Task 9 Step 6 重跑后也无需回来改这里的 mock。

- [ ] **Step 1: 写失败测试**

```tsx
it("shows real numbers from the API, not hardcoded values", async () => {
  server.use(http.get("/api/v1/dashboard", () => jsonResponse({
    configured_sources: 92, enabled_sources: 92, today: "2026-12-11",
    new_articles_today: 741, source_coverage: 0.826, failed_sources: 16,
    extracted_articles: 0, pending_analysis: 741, completed_analysis: 0,
    latest_briefing: null, token_usage: null, running_jobs: 0,
  })));
  render(<Dashboard />, { wrapper: TestProviders });
  expect(await screen.findByText("741")).toBeInTheDocument();
  expect(screen.getByText("76%")).toBeInTheDocument();
});

it("renders an empty state instead of fake zeros when there is no data", async () => {
  server.use(http.get("/api/v1/dashboard", () => jsonResponse({ ...emptyStats, new_articles_today: 0 })));
  render(<Dashboard />, { wrapper: TestProviders });
  expect(await screen.findByText(/还没有采集数据/)).toBeInTheDocument();
});

it("queues a fetch job and surfaces the job id", async () => {
  const { result } = renderHook(() => useCreateJob(), { wrapper: TestProviders });
  act(() => { result.current.create("FETCH_FEEDS", { limit: 1 }); });
  await waitFor(() => expect(result.current.jobId).toBeTruthy());
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): Dashboard（真实统计 + 动作入队 + 空态）"`

---

### Task 4: Daily Brief 页 + Claim → Evidence Inspector

**Files:**
- Create: `src/pages/DailyBrief.tsx`、`src/features/evidence/EvidenceInspector.tsx`、
  `src/features/briefings/useBriefing.ts`
- Test: `src/pages/DailyBrief.test.tsx`

**Interfaces:**
- Consumes：`GET /api/v1/briefings`、`/api/v1/briefings/{id}`、`/api/v1/briefings/{id}/revisions`、
  `GET /api/v1/evidence/{evidence_id}`
- Produces：`<EvidenceInspector evidenceId={string | null} onClose={() => void} />`；
  claim 渲染必须带类型标签：`SYSTEM_INFERENCE` → "系统推论"、`BUSINESS_HYPOTHESIS` → "商业假设"、
  `AUTHOR_OPINION` → "作者观点"、`PREDICTION` → "预测"、`OPEN_QUESTION` → "待验证问题"。

- [ ] **Step 1: 写失败测试**

```tsx
it("labels inference claims so they never read as verified fact", async () => {
  server.use(http.get("/api/v1/briefings/b1", () => jsonResponse(briefingFixture)));
  render(<DailyBrief />, { wrapper: TestProviders });
  expect(await screen.findByText("系统推论")).toBeInTheDocument();
  expect(screen.getByText("商业假设")).toBeInTheDocument();
});

it("opens the historical version referenced by the evidence", async () => {
  const opened: string[] = [];
  server.use(http.get("/api/v1/evidence/e1", () => jsonResponse(evidenceFixture({ version_id: "ver_001" }))));
  render(<DailyBrief />, { wrapper: TestProviders });
  await userEvent.click(await screen.findByRole("button", { name: /证据/ }));
  expect(await screen.findByText("ver_001")).toBeInTheDocument();
});

it("switches revision without losing the older one", async () => {
  render(<DailyBrief />, { wrapper: TestProviders });
  await userEvent.selectOptions(await screen.findByLabelText("版本"), "1");
  expect(await screen.findByText(/Revision 1/)).toBeInTheDocument();
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): Daily Brief（revision 切换、claim 类型标签、Evidence Inspector）"`

---

### Task 5: Articles + ArticleReader（Markdown/代码/公式、安全渲染）

**Files:**
- Create: `src/pages/{Articles,ArticleReader}.tsx`、`src/components/reader/{ArticleBody,CodeBlock,MathBlock}.tsx`、
  `src/features/articles/useArticles.ts`
- Test: `src/pages/ArticleReader.test.tsx`

**Interfaces:**
- Consumes：`GET /api/v1/articles`（筛选/分页）、`/articles/{id}`、`/articles/{id}/versions`、
  `/articles/{id}/analysis`
- Produces：`<ArticleBody markdown={string} />`：`react-markdown` + `remark-gfm` + `rehype-katex`
  + `rehype-highlight`，**不启用** `rehype-raw`（raw HTML 默认禁用）；外链加
  `rel="noopener noreferrer"` 且 `target="_blank"`；图片默认渲染为"点击加载图片"占位（用户主动点击才 `src`）。
- Reader 控件：字号 `14–22px`、行宽 `60–90ch`、全屏阅读、侧栏折叠、暗色。偏好存 localStorage。

- [ ] **Step 1: 写失败测试**

```tsx
it("never executes scripts embedded in article content", async () => {
  server.use(http.get("/api/v1/articles/a1", () =>
    jsonResponse(articleFixture({ content_text: '<script>window.__pwned=1</script>正文' }))));
  render(<ArticleReader />, { wrapper: TestProviders });
  await screen.findByText(/正文/);
  expect((window as any).__pwned).toBeUndefined();
  expect(document.querySelector("script[src]")).toBeNull();
});

it("does not load remote images until the user asks", async () => {
  server.use(http.get("/api/v1/articles/a1", () =>
    jsonResponse(articleFixture({ content_text: "![x](https://tracker.example/pixel.png)" }))));
  render(<ArticleReader />, { wrapper: TestProviders });
  await userEvent.click(await screen.findByRole("button", { name: /加载图片/ }));
  expect(await screen.findByRole("img")).toHaveAttribute("src", "https://tracker.example/pixel.png");
});

it("renders code with language and math with katex", async () => {
  server.use(http.get("/api/v1/articles/a1", () => jsonResponse(articleFixture({
    content_text: "```python\nprint(1)\n```\n\n$$E=mc^2$$" }))));
  render(<ArticleReader />, { wrapper: TestProviders });
  expect(await screen.findByText("print(1)")).toBeInTheDocument();
  expect(document.querySelector(".katex")).not.toBeNull();
});

it("switches to a historical version and shows its quality", async () => {
  render(<ArticleReader />, { wrapper: TestProviders });
  await userEvent.selectOptions(await screen.findByLabelText("版本"), "ver_001");
  expect(await screen.findByText(/L2_PARTIAL_CONTENT/)).toBeInTheDocument();
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): Article Reader（安全 Markdown/代码/公式、版本切换、图片按需加载）"`

---

### Task 6: Search / Sources / Jobs / Settings

**Files:**
- Create: `src/pages/{Search,Sources,Jobs,Settings}.tsx`、`src/hooks/useJobEvents.ts`
- Test: `src/pages/{Search,Jobs,Sources}.test.tsx`

**Interfaces:**
- Search：查询与筛选同步到 URL（`?q=&source=&from=&to=&quality=&page=`）；debounce 300ms；
  用 `AbortController` 取消过期请求；高亮用「切分纯文本 + `<mark>` 元素」渲染，**不用**
  `dangerouslySetInnerHTML`。
- Jobs：`useJobEvents(jobId)` 用 `EventSource` 订阅；`onerror` 后指数退避重连并回落到 2s 轮询；
  终态关闭连接。进度条 `total === null` → 不确定态。
- Settings：显示 model=`iagent/standard`、`api_key_configured` 状态、DB 状态、数据目录、时区、存储占用；
  危险操作（恢复）需二次确认。

- [ ] **Step 1: 写失败测试**

```tsx
it("keeps search state in the URL so it can be copied", async () => {
  render(<Search />, { wrapper: TestProviders });
  await userEvent.type(screen.getByRole("searchbox"), "SQLite");
  await waitFor(() => expect(window.location.search).toContain("q=SQLite"));
});

it("highlights without injecting html", async () => {
  server.use(http.get("/api/v1/search", () => jsonResponse({
    total: 1, limit: 20, offset: 0,
    items: [{ article_id: "a1", version_id: "v1", title: "SQLite 深入", source_name: "s",
              published_at: null, language: "zh", content_quality: "L3_FULL_CONTENT",
              score: 1.2, snippet: "关于 SQLite 的说明", highlights: ["SQLite"] }] })));
  render(<Search />, { wrapper: TestProviders });
  await userEvent.type(screen.getByRole("searchbox"), "SQLite");
  const mark = await screen.findByText("SQLite", { selector: "mark" });
  expect(mark).toBeInTheDocument();
});

it("shows indeterminate progress when total is unknown", async () => {
  render(<Jobs />, { wrapper: TestProviders });
  expect(await screen.findByRole("progressbar")).toHaveAttribute("aria-valuenow", "0");
  expect(screen.getByTestId("indeterminate")).toBeInTheDocument();
});

it("recovers job progress after a page reload", async () => {
  const { unmount } = render(<Jobs />, { wrapper: TestProviders });
  await screen.findByText(/analysis/);
  unmount();
  render(<Jobs />, { wrapper: TestProviders });      // 模拟刷新
  expect(await screen.findByText(/completed 3 \/ 10/)).toBeInTheDocument();
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): Search/Sources/Jobs/Settings（URL 状态、安全高亮、真实进度、脱敏配置）"`

---

### Task 7: 响应式 + 可访问性验收

**Files:**
- Modify: `src/styles/globals.css`、`components/layout/AppShell.tsx`
- Test: `src/__tests__/a11y.test.tsx`

**Interfaces:**
- 断点：`≥1280` 三栏（nav | main | inspector）；`768–1279` 两栏（inspector 变抽屉）；
  `<768` 单栏 + 底部导航；inspector 在移动端为全屏 drawer。

- [ ] **Step 1: 写失败测试**

```tsx
it.each([["1440"], ["1280"], ["768"], ["390"]])("has no horizontal overflow at %spx", (width) => {
  setViewportWidth(Number(width));
  render(<App />, { wrapper: TestProviders });
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(Number(width));
});

it("moves focus into the evidence drawer and restores it on close", async () => {
  render(<DailyBrief />, { wrapper: TestProviders });
  const trigger = await screen.findByRole("button", { name: /证据/ });
  trigger.focus();
  await userEvent.click(trigger);
  expect(document.activeElement).toBe(await screen.findByRole("dialog"));
  await userEvent.keyboard("{Escape}");
  expect(document.activeElement).toBe(trigger);
});
```

- [ ] **Step 2: 运行确认失败** → FAIL

- [ ] **Step 3: 实现**（`prefers-reduced-motion` 关闭过渡；焦点环可见；`aria-label` 齐全）

- [ ] **Step 4: 运行确认为绿** → PASS

- [ ] **Step 5: 提交** → `git commit -m "feat(p3d): 响应式四断点 + 焦点管理 + reduced-motion"`

---

### Task 8: Playwright 18 项 E2E（真实后端 + 真实浏览器）

**Files:**
- Create: `playwright.config.ts`、`e2e/*.spec.ts`、`scripts/run_web_e2e.sh`
- Create: `docs/evidence/P3/frontend-acceptance.md`、`docs/evidence/P3/screenshots/`

**Interfaces:**
- Consumes：`blogfeeds serve`（真实 FastAPI + 真实 SQLite，测试库路径由 `BLOGFEEDS_DATA_DIR` 指定）
- 前置 CLI（E2E 的“触发采集 / 分析”靠它们）：`feed.py fetch`、`feed.py extract --pending`（P2-B Task 7）、
  `feed.py analyze --pending`（P3-B Task 6）——**不要在 E2E 里自己插库或走私有端点**。

- [ ] **Step 1: 起服务并跑 18 项**

`scripts/run_web_e2e.sh`：建临时 `BLOGFEEDS_DATA_DIR` → 迁移 + 导入 fixtures → `npm run build` →
`feed.py serve --port 8129` → `npx playwright test` → 收截图 → 关进程。

18 项（与需求 §54 的 **18 个编号**逐条对应；**取消与重试是同一项**，不要拆成两项变成 19）：

1. 打开 Dashboard；2. 验证真实测试库统计；3. 查询文章；4. 打开 Article Reader；
5. 切换 ArticleVersion；6. 打开 Evidence Inspector；7. 触发采集任务；8. 查看真实任务进度；
9. 刷新页面并验证任务恢复展示；10. 取消**与**重试任务；11. 打开 Daily Brief；12. 点击 Claim 证据；
13. 导出 Markdown；14. 导出 JSON；15. 切换 Dark Mode；16. 折叠侧边栏；17. 进入全屏阅读；
18. 在移动端尺寸（390px）完成基本操作。

- [ ] **Step 2: 断言"无控制台错误、无失败请求"**

```ts
test.beforeEach(async ({ page }) => {
  page.on("console", (m) => { if (m.type() === "error") failures.push(m.text()); });
  page.on("requestfailed", (r) => failures.push(`${r.url()} ${r.failure()?.errorText}`));
});
test.afterEach(() => expect(failures).toEqual([]));
```

- [ ] **Step 3: 运行**

```bash
bash scripts/run_web_e2e.sh
```
Expected: 18 passed；截图落在 `docs/evidence/P3/screenshots/`

- [ ] **Step 4: 检查 bundle 无 secret**

```bash
grep -rE "sk-[A-Za-z0-9]{8,}|api_key=[^c]" web/dist/assets/*.js && exit 1 || echo "bundle clean"
```

- [ ] **Step 5: 写 `docs/evidence/P3/frontend-acceptance.md`**（18 项逐条：动作 / 预期 / 实际 / 截图文件名）

- [ ] **Step 6: 提交** → `git commit -m "test(p3d): 18 项 Playwright E2E + 验收截图 + bundle secret 检查"`

---

### Task 9: Gate G3 报告

**Files:**
- Create: `docs/evidence/P3/{real-e2e.md,gate-g3-report.md}`
- Modify: `docs/{AGENT_HANDOFF,gotchas,ROADMAP,UI_UX,INTELLIGENCE,DEVELOPMENT}.md`

- [ ] **Step 1: 真实链路演练**

```bash
.venv/bin/python feed.py doctor --json
.venv/bin/python feed.py llm doctor --json
.venv/bin/python feed.py fetch --limit 3
.venv/bin/python feed.py extract --pending --limit 3
.venv/bin/python feed.py analyze --pending --limit 1
.venv/bin/python feed.py brief daily --json
.venv/bin/python feed.py db check --json
.venv/bin/python feed.py serve
```
Step 1 的真实输出（含 `REAL_LLM_TEST_NOT_RUN` 时）写入 `docs/evidence/P3/real-e2e.md`。

- [ ] **Step 2: 逐条核对 G3**（需求 §58 五组），每项 `条件 | 状态 | 证据`

- [ ] **Step 3: 判定**

任何一项未满足（含真实模型未跑、浏览器 E2E 未跑、bundle 含疑似密钥）→
**`G3 NOT COMPLETE`**，并列出阻塞项与复现命令。

- [ ] **Step 4: 提交** → `git commit -m "docs(p3d): Gate G3 报告与最终交接文档"`
