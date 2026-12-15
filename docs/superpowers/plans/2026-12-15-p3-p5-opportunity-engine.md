# P3–P5 — Opportunity-first implementation plan

> 2026-12-15；未开始；G2 PASS 前禁止实施 P3。
> [PRD](../../PRD.md) / [产品规格](../../OPPORTUNITY_ENGINE_SPEC.md) / [DATA_MODEL](../../DATA_MODEL.md) / [计划索引](README.md)。
> 本文为新增产品任务与阶段归属权威。旧 P3-A/B/C/D 计划保留技术步骤，冲突以本计划为准；不取消既有安全、测试或门禁义务。每项先红测、实现、绿测、全量检查、独立 PR。未运行写 NOT RUN。

## 0. 顺序与依赖

P2-C Task1（0003 jobs）→ Task11（0004 snapshots）→ Task2/3/4（0005 FTS）/5/6 → Task9/10（Task10 在 Task9 Step6 前）→ Task9 Step6/6b → Task7 → Task8 G2。0001/0002 不改；迁移与回滚按 DATA_MODEL §8，P2 不提前新增产品表/LLM 依赖。
P3-A → P3-B → P3-C → P3-D → G3 → P4 → G4 → P5 → G5。
P3-A 沿用旧5项；P3-B 沿用旧 Task1–7 共享情报和日报，Task8 评测及文档义务纳入 B3/D3。P3-C 新资产/模式，旧 API 6项全部移至 P3-D；旧 Web 9项仍在 P3-D，Task9 Gate 最后执行。裸环境变量统一 BLOG_FEEDS_ 前缀，证据绑定 snapshot_id；共享 intelligence 迁移0006。

## P3-A — Shared Intelligence Foundation（原 Task1–5）

- [ ] 按旧 LLM 基础计划实现用户配置、Provider、Pydantic schema、Prompt Registry、注入隔离、错误分类、真实 smoke。默认 BLOG_FEEDS_LLM_MODEL=iagent/standard，base URL/key 模板留空；无凭据不影响 P2，无真实模型标记 REAL_LLM_TEST_NOT_RUN；不虚构模型能力/价格，不自动 fallback。
- [ ] 增加三类候选输出 schema、unknown、证据缺口；校验后才持久化；缓存版本化。原 Task5 记录 docs/evidence/P3/model-capability.md，fixture 与真实运行分开。

## P3-B — Product Opportunity Engine（原 B Task1–7 + B1–B3）

### B1 — Domain & persistence
- [ ] 旧 Task1 实现0006_intelligence.sql 并将证据绑定不可变 snapshot_id，旧 Task2–5 共享候选/缓存/预算/分块/证据；旧 Task6/7 共享服务/简报。
- [ ] 新增0007_opportunities.sql 及 down/恢复；domain/opportunity.py、storage/opportunities.py、application/opportunity_service.py。实现 stable ID、修订、竞品、商业主张、证据、反馈、候选匹配/合并记录。接口 extract_candidates(snapshot_id) → typed candidates，resolve_candidate(candidate) → match proposal，持久化 guarded commit；CLI opportunities list/show/review。
- [ ] 测试重放、不同客户不误合并、人工合并/撤销、矛盾证据、旧快照、迁移/恢复、迟到 worker 拒绝写入；JSON 明示未核验状态。

### B2 — Ranking & original-source analysis
- [ ] intelligence/triage.py、intelligence/opportunity.py、prompts/ 实现三类相关性、版本化评分/coverage/evidence confidence、精选门、MRR 情景。复用旧 B Task3–6 的原子预算/分块/evidence gate/编排；P3 无外部研究请求。
- [ ] 测试 unknown 与0、低 coverage、标价≠付费/收入、自述≠独立证据、重大风险拒绝、空精选、币种/周期、非正价格拒绝、缓存与并发预算。所有维度记录理由、引用、版本。
- [ ] 旧 Task7 Daily Brief 改为机会/资产/模式新增更新派生输出，保留 Markdown/JSON/引用/修订/CLI；未实现类型显式未实现，不能伪造统计。

### B3 — Opportunity evaluation
- [ ] evaluation/opportunities.jsonl：100篇真实文章，冻结 ID/hash、标注规范、分歧、负样本、近重复、矛盾；开发/盲测分离。P2 冻结集复用但不替代商业标注。
- [ ] 真实 iagent/standard 与离线 fixture 分开，报告 precision/recall、重复率、精选覆盖、语义支持、分母、成本、失败。目标见产品规格 §8；无真实模型或数据不足记 NOT COMPLETE。证据 docs/evidence/P3/opportunity-evaluation.md；同步 docs/INTELLIGENCE.md（旧 Task8 文档义务）。

## P3-C — Technical Asset & Pattern Engine（C1–C3）

### C1 — Asset identification
- [ ] 0008_assets_patterns.sql（C1/C2 先共同完成 schema 后一次应用）及 down/恢复；domain/asset.py、storage/assets.py、intelligence/asset.py、application/asset_service.py。规范化 repo URL/ID/alias/fork、能力/组件、许可与证据。P3 只分析本地快照引用；不主动访问 GitHub。
- [ ] 测试 URL 变体/非法 URL、fork 不误并、未知许可不批准商业使用、核验时间、不编造 Stars/路径、幂等/fencing；CLI assets list/show；关联机会由应用事务写入。

### C2 — Engineering patterns
- [ ] domain/pattern.py、storage/patterns.py、intelligence/pattern.py、application/pattern_service.py；四类匹配（新增/补充/矛盾/重复），适用条件/反模式/机制证据；FTS 近邻仅用于提议；CLI patterns list/show。
- [ ] 测试同模式不同来源补充、不同条件保留、冲突历史不覆盖、quote/offset、unknown 机制、任务恢复、与资产/机会多对多。

### C3 — Asset/pattern evaluation
- [ ] 冻结50个真实资产、50个人工标注模式，来源许可允许；人工采样公开资料用于评测不等于开自动联网。报告许可准确率/覆盖、模式正确性、证据支持、分母；真实模型未跑不得宣称通过。
- [ ] docs/evidence/P3/asset-pattern-evaluation.md；更新 DATA_MODEL、INTELLIGENCE、ROADMAP、HANDOFF。

## P3-D — Intelligence Workspace（原 API Task1–6 + Web Task1–9 + D1–D3）

### D1 — API
- [ ] 旧 API Task1–6 的 AppContext、只读 API、Jobs/SSE、serve、安全及测试全部实施；扩展 GET /api/v1/{opportunities,assets,patterns}、GET /api/v1/{opportunities,assets,patterns}/{id}、GET /api/v1/opportunities/{id}/revisions、POST /api/v1/opportunities/{id}/feedback。稳定分页排序/过滤/证据/unknown/错误码，CLI/API 共用服务；P4 前禁用外部研究 job。
- [ ] 测试空库、分页、关联证据、CSRF/Origin/Host/路径、SSE 重连、无 key 泄露；旧 API Task6 契约证据保留。

### D2 — Product-centered UI
- [ ] 原 Web Task1–8 的设计系统、Reader/Brief/Jobs/Search/Sources/Settings、可访问性/E2E 保留；Task3 默认 Dashboard 改 Opportunities（原统计保留支撑页）。新增 Opportunity list/detail、Assets、Patterns、证据 inspector；候选/精选/unknown/风险/收藏筛选、收入情景假设展示。数据来自真实后端。
- [ ] 原18项 E2E 不删；新增空首页、真实筛选和详情、未知商业证据、精确快照、未知许可、模式适用边界、反馈持久化、收入情景边界、移动端证据面板。fixture 与真实模型区分，无假进度。

### D3 — G3
- [ ] 旧 Web Task9 最后执行；真实 iagent/standard、B3/C3、旧 Task8 共享情报评测、全部原18项及新增浏览器 E2E、预算缓存、无泄漏、G2 回归、CLI/API 一致性。npm ci/lint/typecheck/test/build/Playwright 和 Python 全套。
- [ ] docs/evidence/P3/gate.md：SHA、环境、实际命令、分母、失败、回滚；任何必要 NOT RUN/FAIL → G3 NOT COMPLETE；真实模型缺失标 REAL_LLM_TEST_NOT_RUN。不可将 P3 原文分析冒充 P4 联网研究。

## P4 — Progressive Research（R1–R3，G3 后）

### R1 — Bounded reference tracking
- [ ] research job type、外部不可变文档快照、引用/预算记录（schema 从0009按需递增，先更新编号）；读取授权公开链接，逐跳 SSRF/DNS pinning、robots/许可、限流/timeout/size/cancel；GitHub 公共 API/README/许可证，密钥仅可信 API host。禁止执行代码。
- [ ] fixture 验证重定向、注入、超限、重复引用、失败、resume/fencing；真实引用测试与脱敏，权限/限额不足明确状态。

### R2 — Selective search & market verification
- [ ] 插拔 search provider，无虚构 API、无默认付费调用；按证据缺口选择查询，初始最多5引用追踪/3主动研究；核验来源独立性、官方定价/公开需求证据/矛盾/陈旧数据。无法核验为 unknown；用户可触发取消，禁止无限循环。
- [ ] 比较92源有效线索率，必要时增商业信源；登记许可/条款/来源。人工审核样本，测每有效机会成本及排名收益；CLI/API 同一任务入口及 UI 真实研究状态。

### R3 — Feedback & G4
- [ ] 收藏/拒绝/已复用与证据修订历史；反馈排序版本化，对比时间线/固定权重 baseline，报告 nDCG@10 或实际偏好及分母；不将点击当收入。
- [ ] G4：真实引用/搜索、预算封顶、来源/证据可追溯、人工验证、失败/限流/取消恢复、无未经授权网络、G3 回归；缺 provider 或真实数据写 NOT COMPLETE；docs/evidence/P4/gate.md。

## P5 — Production hardening（H1–H2，G4 后）

### H1 — Operational reliability
- [ ] 本地长期运行/定时任务、磁盘配额、备份保留/恢复演练、日志轮换、模型/搜索费用、安全扫描、升级回滚。故障注入进程中断、断网、磁盘满、恢复、泄露防护，保持单用户 local-first。

### H2 — G5 release
- [ ] 实地连续运行（建议7天，报告真实有效线索、人工复用、失效率、耗时/成本/限制），全部门禁回归、用户手册、部署故障排查、release notes；docs/evidence/P5/gate.md。G5 未过不宣布 v1.0。

## 每个 PR 共同验收
基线、范围、实际变更、迁移/备份/回滚、RED→GREEN、锁定依赖、ruff/format/mypy/pytest、P0 probes、mutation、gitleaks；Web npm ci/lint/typecheck/test/build/Playwright。分离 fixture/真实模型网络；更新 gotchas/handoff。禁止删测试/跳检查/假成功/空模块。未跑写 NOT RUN。
