# AGENT_HANDOFF

> 给"从零接手本仓库"的 Agent。读完这一份即可开始工作，无需历史对话。
> 只读一节的话：读 §2 与 §9。

---

## 1. 这是什么

`BlogFeeds-Ecosystem`：抓取 **92 个独立技术博客**的 RSS/Atom，
生成每源摘要与每日合并产物，并把文章**增量**写入 SQLite。

当前状态：**P0（工程基线）、P0.5（移除 ClashX）、P1（可靠采集引擎）、P2-A（仓库治理）、
P2-B.0（关键加固，Gate **G2-B0 PASS**）均已完成**；下一步是 P2-B（提取 Task 4/5/7 的前置门已通过）。

---

## 2. 五分钟上手

```bash
cd BlogFeeds-Ecosystem
uv sync --locked --extra dev        # 锁定依赖，含开发工具
.venv/bin/python feed.py doctor --json     # 自检（配置/DB/可写性）
.venv/bin/python -m pytest -q              # 全量 pytest（当前 431 passed，取自 docs/evidence/P2/critical-hardening-gate.md），全离线
.venv/bin/python feed.py sources validate --json   # 92 源，ok
.venv/bin/python feed.py fetch --limit 3           # 真实抓 3 个源（需要网络）
.venv/bin/python feed.py stats --json              # 数据库统计
```

常用命令
```bash
# 质量门禁
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q

# 采集
.venv/bin/python feed.py fetch                      # 全量（并发 8）
.venv/bin/python feed.py fetch --source simonwillison-net
.venv/bin/python feed.py fetch --retry-failed        # 只重试历史失败的源
.venv/bin/python feed.py fetch --no-raw              # 不保存原始响应

# 查询
.venv/bin/python feed.py runs list --json
.venv/bin/python feed.py runs show <RUN_ID> --json
.venv/bin/python feed.py articles list --new --run <RUN_ID> --json
.venv/bin/python feed.py sources health --json       # 每源状态/连续失败
.venv/bin/python feed.py export --format markdown

# 验收与证据
bash scripts/verify_p1.sh                 # 生成 docs/evidence/regression-results.md
.venv/bin/python scripts/reproduce_p0.py  # P0 缺陷探针，期望 10/10 ABSENT
.venv/bin/python scripts/mutation_check.py# 变异验证，期望 9/9
.venv/bin/python scripts/live_audit.py    # 真实 92 源审计（手动，需要网络）
.venv/bin/python scripts/benchmark.py     # 基准与故障注入
```

---

## 3. 代码地图

| 我要… | 改这里 |
|-------|--------|
| 改"什么算成功" | `src/blogfeeds/acquisition/feedparse.py`（**唯一**判定） |
| 改采集编排/并发/重试循环 | `src/blogfeeds/acquisition/service.py` |
| 改 HTTP 行为（重定向/超时/大小） | `src/blogfeeds/acquisition/async_http.py` |
| 改 SSRF 规则 | `src/blogfeeds/domain/url_policy.py` |
| 改退避策略 | `src/blogfeeds/acquisition/retry.py` |
| 改文章规范化（URL/时间） | `src/blogfeeds/acquisition/normalize.py` |
| 改"采集 + 入库"的编排 | `src/blogfeeds/application/fetch_service.py` |
| 改数据库结构 | `src/blogfeeds/storage/migrations/0001_*.sql`（**新增文件**，不要改已应用的） + `docs/DATA_MODEL.md` |
| 改文章身份/版本规则 | `src/blogfeeds/storage/repository.py` + ADR-003 |
| 改旧 Markdown 产物（combined/index） | `src/blogfeeds/legacy_pipeline/{combined,index}.py` |
| 加/改信源 | `config/sources.yaml`（唯一权威；用迁移脚本生成，见 §5） |
| 加配置项 | `src/blogfeeds/domain/config.py` + `.env.example`；采集参数改 `config/acquisition.yaml` |
| 加 CLI 子命令 | `src/blogfeeds/cli.py`（注册）+ `cli_fetch.py` / `cli_sources.py`（实现） |

依赖方向：`domain/{models,errors}` ← `domain/{config,sources,url_policy}` / `runtime/logging` /
`storage/*` ← `acquisition/*` ← `application/*` / `legacy_pipeline/*` ← `cli*.py`。
**禁止反向依赖**；`domain/models` 与 `domain/errors` 不得导入项目内其他模块。
包结构与依赖表见 `docs/ARCHITECTURE.md` §1–§2。

---

## 4. 不可违反的约定

1. `feed.py` 必须保持为可用入口（`python3 feed.py ...`）。
2. 不得删除、修改 `legacy/` 下的历史资产（`sources/<folder>/index.md`、`Daily/*.md`、
   `feeds.opml`、`index.json`、`combined_raw_*.md`）；`legacy/MANIFEST.json` 的 sha256
   比对由 `tests/test_legacy_assets.py` 守住。
   92 个 `crawler.py` **已在 P2-A 删除**（重复实现、0 引用），不得加回来
   （守卫：`tests/test_legacy_assets.py`、`docs/evidence/P2/crawler-removal.json`）。
3. 判定"成功/失败"只能通过 `FetchStatus`，禁止再引入 `len(content) > N` 之类启发式。
4. 所有出站请求必须经过 `UrlPolicy`，**重定向每一跳都要重新校验**。
5. `run_date` / `discovered_at` 必须显式传递；禁止模块级"导入时求值的时间常量"。
6. 写库必须走 `Repository`（单写者、单事务）；禁止在并发路径里直接 `conn.execute` 写入。
7. 收到非法 Feed **不得**写入新 ETag（见 gotchas G25）。
8. 内容指纹不得包含 `discovered_at`（G27）。
9. 凭据类配置一律不引入；系统当前不需要任何凭据。
10. 改 schema 必须新增迁移文件（不要改历史迁移）+ 更新 `docs/DATA_MODEL.md`。
11. 改采集行为必须先改 `docs/ACQUISITION_SPEC.md`。

---

## 5. 加 / 改信源

```bash
# 1) 直接改唯一权威配置（也可用迁移脚本从历史资产重新生成，幂等）
#    config/sources.yaml 的字段见 docs/DATA_MODEL.md §1
python3 feed.py sources list                     # 看现有条目与写法
# 2) 需要交换格式（OPML）时导出到任意路径（legacy/ 只读，不写）
python3 feed.py sources export-opml --out /tmp/feeds.opml
# 3) 由历史资产重新生成权威配置（幂等）
python3 scripts/migrate_sources.py --dry-run     # 先看报告（冲突会显式列出）
python3 scripts/migrate_sources.py --write
# 4) 校验
python3 feed.py sources validate --json
# 5) 若要改指纹断言，测试会提示
python3 -m pytest tests/test_sources.py -q
```

---

## 6. 验证是否真的完成（不要只看测试通过）

```bash
bash scripts/verify_p1.sh          # 逐条记录真实退出码
.venv/bin/python scripts/reproduce_p0.py    # 期望 "全部 P0 缺陷 ABSENT"
.venv/bin/python scripts/mutation_check.py  # 期望 "9/9"
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1   # 期望 exit 0
.venv/bin/python feed.py doctor --json      # 期望 ok=true
```

**没有实际运行就不能声称通过**；未运行的项写 **NOT RUN**。

> P2-B.0 的门是 `bash scripts/verify_p2b0.sh`（四个回归套件 + 上列全部检查 + “本阶段未新增迁移编号”自证），
> 机器输出写入 `docs/evidence/P2/critical-hardening-gate.md`，结论在
> `docs/evidence/P2/critical-hardening.md` §「Gate G2-B0」。
>
> **状态：`G2-B0 PASS`**（2026-12-14，实测 HEAD `a7c18ca`；提交范围 `106b44f`..`a7c18ca`
> ＝ 四个加固修复 + 机器门）。CI 项在该次采集里是 **NOT RUN**（无 Run ID，gotchas G43）——不要把它读成 CI 绿。
> 因此 **P2-B 的 HTML 正文提取（Task 4 / 5 / 7，`--extract`）现在可以开工**；反过来，若改动让
> “本阶段未新增迁移编号”或 `tests/test_p2b0_gate.py` 的任何一条自证失效（例如新增 `0002` 却没同步
> 期望集合），G2-B0 的结论也随之作废。

---

## 7. 当前已知限制

“归属”列写**计划文件 + 任务号**，不写阶段代号 —— `P2` 这种写法曾经让四项工作无人承接：

| 限制 | 影响 | 归属（计划 + 任务） |
|------|------|------|
| 真实覆盖率 76/92（DIRECT） | 16 个源不可达：6 timeout / 4 连接错误 / 3 DNS / 2 404 / 1 malformed | `2026-12-11-p2c-retrieval-reliability.md` **Task 9 Step 5**（`scripts/live_audit.py` 复测，只承诺如实记录，不承诺一定提高） |
| 无熔断 | 连续失败源每轮仍会尝试（可用 `--retry-failed` 聚焦） | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| raw 目录无保留策略 | 持续增长 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9**（`feed.py raw gc`，默认 dry-run） |
| 只存 Feed 摘要，不抓正文 | 无法做全文检索 | `2026-12-11-p2b-knowledge-foundation.md` **Task 5 / Task 7** |
| `connect_timeout_seconds` 未单独生效 | 由总超时覆盖 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| Retry-After 的 HTTP-date 形式未解析 | 按退避处理 | `2026-12-11-p2c-retrieval-reliability.md` **Task 9** |
| 只有标题、既无 GUID 也无链接的条目每轮重复入库（见 gotchas [G35](gotchas.md)） | 这些源的 `articles` 计数只增不减，去重率/新增数不可信 | `2026-12-11-p2b-knowledge-foundation.md` **Task 2**（`IncompleteIdentityError` 跳过并计数） |
| ~~DNS 校验与实际连接之间的 TOCTOU~~（见 gotchas [G36](gotchas.md)） | **FIXED_VERIFIED**（Gate G2-B0）：解析结果钉进 session 级 `PinnedResolver`，每跳重解析；残余风险只有“注入的外部 session 若 connector 不同源”与“代理侧解析” | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（已落地，`tests/test_dns_binding.py`） |
| ~~`Settings.http_proxy` 对入库路径完全无效~~（见 gotchas [G38](gotchas.md)） | **FIXED_VERIFIED**（Gate G2-B0）：入库路径 DIRECT only，`http_proxy` 非空即退出码 3 显式报错；**没有**“代理也能用”的实现 | `2026-12-11-p2b0-critical-hardening.md` **Task 2**（已落地，`tests/test_dns_binding.py::test_http_proxy_on_ingest_path_is_an_explicit_error`） |
| `per_host_concurrency` 只认配置里的主机（见 gotchas [G37](gotchas.md)） | 跳过 CDN 后该主机并发峰值可超配 | **尚无任务承接**：`2026-12-11-p2c-retrieval-reliability.md` Task 1–9 都不含它，要开工必须先修订该计划 |
| >5 MiB 的合法 Feed 被报成 `POLICY_BLOCKED` 且永不重试（见 gotchas [G39](gotchas.md)） | 大源静默永久失败，还会被统计成“策略拒绝”，带偏排障 | **尚无任务承接**：同上（Task 9 的四项不含“独立超限状态 + 每源上限”） |
| 整轮被预算取消时退出码是 4（见 gotchas [G40](gotchas.md)） | 调度脚本会把主动放弃当成源故障 | **尚无任务承接**：它要求“新增退出码或改写退出码契约”，属独立决定，不在 P2-C Task 9 |
| 没有任何东西报告“孤儿 raw 对象”（见 gotchas [G41](gotchas.md)） | 崩溃留下的文件占空间且无报告 | `2026-12-11-p2c-retrieval-reliability.md` **Task 6**（`db check` 加 `raw_orphans`） |
| CI 的 4 个 action 仍走 Node 20 弃用路径（`actions/checkout@v4`、`astral-sh/setup-uv@v5`、`gitleaks/gitleaks-action@v2`、`actions/upload-artifact@v4`） | 目前只有 `warning` 级注解，不影响结论；GitHub 停止强制升级后这些 job 会直接变红 | 无计划归属（维护动作：升级 action 版本，见 [`evidence/ci-run.md`](evidence/ci-run.md) §4） |
| 历史仍含旧凭据值 | 集成已下线；轮换待所有者确认 | 人工 |

**CI 已在 GitHub Actions 实跑并通过**（2026-12-14，run `49240886926`，分支 `p2a/repository-governance`，
HEAD `dda104f`，10/10 job `success`）——逐 job 结论、可复验命令与"这次运行证明了什么/没证明什么"
见 [`evidence/ci-run.md`](evidence/ci-run.md)。

完整清单见 `docs/gotchas.md`（条目以文件内 G 编号为准）与 `docs/phases/P1.md` §7。

---

## 8. 安全红线

* 不引入任何凭据类配置；系统当前**不需要**凭据。
* 不要放宽 `UrlPolicy` 默认值；测试放行只能用 `allowed_hosts`，或
  `--allow-private-networks` + `BLOG_FEEDS_ENV=test`（缺标记即退出码 2）。
* 不要把 `data/` 或 `*.db` 提交进仓库。
* 提交前跑 `gitleaks protect --staged --config .gitleaks.toml`。

---

## 9. 你现在应该做什么

**刚接手**：
1. `git log --oneline -8` 看清最近的提交；
2. `bash scripts/verify_p1.sh` 确认基线仍绿；
3. 读 `docs/ROADMAP.md` 的下一阶段（P2）。

**被要求做 P2（知识基础 / 检索可靠性）**：
1. 先读 `docs/superpowers/specs/2026-12-11-p2-p3-design.md` §4（决策 D-01..D-11）
   与 `docs/ACQUISITION_SPEC.md`、`ADR-002`；
2. 保持 `reproduce_p0.py` 与 `mutation_check.py` 全绿；
3. 真实网络改动必须在 `live_audit.py` 里留下前后对比数据。

**被要求修 bug**：
1. 先在测试里**复现**（红）；
2. 再改代码（绿）；
3. 在 `scripts/mutation_check.py` 加一条变异，证明测试能抓住它。

---

## 9b. 下一阶段（P2 / P3）的入口

| 文件 | 作用 |
|------|------|
| `docs/superpowers/specs/2026-12-11-p2-p3-design.md` | P2+P3 设计规格（11 条关键决策 D-01..D-11） |
| `docs/superpowers/plans/README.md` | 8 份实施计划索引 + 强制顺序 |
| `docs/superpowers/plans/2026-12-11-p2a-*.md` | 仓库治理与 legacy 安全迁移 |
| `docs/superpowers/plans/2026-12-11-p2b0-*.md` | **P2-B.0 关键加固**（门控阶段，Gate **G2-B0**）：迁移原子性+checksum、DNS 钉住、身份冲突、run 恢复 |
| `docs/superpowers/plans/2026-12-11-p2b-*.md` | 知识基础（身份/版本/正文提取/legacy 导入）——Task 4/5/7 受 G2-B0 门控 |
| `docs/rasks-p2-p3.prompt` | 需求原文（**未跟踪**，不要提交） |

**顺序是硬的**：`P2-A → P2-B.0 → P2-B → P2-C → G2`。P2-B.0 是一个**有自己计划文件的门控阶段**，
而不是“P2 里的一项工作”：G2-B0 未 PASS 前，P2-B 的 HTML 正文提取（Task 4/5/7）不开工。

**开始 P2 前必读**：spec §4（决策）与 §11（待确认问题 Q1–Q5）。

## 10. 关键文件速查

| 文件 | 作用 |
|------|------|
| `docs/DEVELOPMENT.md` | 安装/运行/测试/数据目录/故障排查（先读这份） |
| `docs/ACQUISITION_SPEC.md` | 采集行为规范（状态机/并发/重试/SSRF/规范化） |
| `docs/DATA_MODEL.md` | 文件 + SQLite 的全部数据契约 |
| `docs/ARCHITECTURE.md` | 包结构、依赖方向、设计决策 |
| `docs/SECURITY.md` | 资产、信任边界、威胁模型、凭据处置 |
| `docs/gotchas.md` | 陷阱清单（条目以文件内 G 编号为准，不在此处计数） |
| `docs/archive/` | 被取代的历史文档（带 banner，只作记录，不追改） |
| `docs/phases/P1.md` | P1 交付报告（Gate G1 逐条核对） |
| `docs/adr/ADR-001..003` | ClashX 移除 / HTTP 客户端 / SQLite 决策 |
| `docs/evidence/` | 真实命令、退出码、真实审计与基准 JSON |
| `scripts/verify_p1.sh` | 一键验收 |
