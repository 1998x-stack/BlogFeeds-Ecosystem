# PRD — BlogFeeds-Ecosystem

> 文档状态：2026-12-15 访谈后产品需求基线；P2-C 待实现，P3–P5 仅规划。
> 基线提交：`811a86a5b405a0810f44086cf605667536e1c4d3`
> 阶段与现状见 [`ROADMAP.md`](ROADMAP.md)；数据契约见 [`DATA_MODEL.md`](DATA_MODEL.md)。

## 0. 现行产品需求

**面向独立开发者的技术资产与 Micro SaaS 商业机会发现引擎。** 工程复用优先，其次创业洞察，再技术情报、知识积累与学习。边界 L2，不扫描用户仓库或自动实施代码。默认首页 Product Opportunity Database，Opportunity、TechnicalAsset、EngineeringPattern 三类一等实体。成熟市场差异化机会，单人开发可行 > 商业验证 > 垂直切入，目标月收入人民币 5,000–30,000 元（非预测）。广泛候选、少量深入研究；P3 默认原文分析，P4 引用追踪/主动搜索；允许零精选。

| ID | 新需求（未实现） | 归属 |
|---|---|---|
| FR-6 | 结构化分析、证据门、预算与缓存 | P3-A / P3-B 共享任务 |
| FR-7 | 机会提取、去重、证据分级、排名、MRR 情景 | P3-B B1–B3 |
| FR-8 | 开源资产与许可、工程模式和适用边界 | P3-C C1–C3 |
| FR-9 | Opportunity-first 本地 Web 工作台 | P3-D D1–D3 |
| FR-10 | 分级外部研究、证据更新、反馈 | P4 R1–R3 |

产品与验收细节见 [产品规格](OPPORTUNITY_ENGINE_SPEC.md)，归属见 [实施计划](superpowers/plans/README.md)。非目标：多用户平台、自动代码开发、无界 Agent、无证据营收预测。旧 P0/P1 需求与验收保留如下。

## 1. 问题与目标（历史工程基线）

### 1.1 背景
个人长期跟踪 **92 个独立技术博客**（工程/安全/硬件/设计/写作）。手工逐站浏览成本高、
容易漏读。系统存在的价值是：**每天用一条命令，把 92 个源聚合成一份可读的原始摘要**，
供后续（人工或 LLM）提炼。

### 1.2 目标（Phase 0 范围内）
| 编号 | 目标 | 验收方式 |
|------|------|----------|
| G1 | 默认 CLI 在**本地确定性环境**可完整跑通 | `python feed.py --date D` 退出码 0 |
| G2 | 每个已确认的 P0 缺陷都有**通过**的回归测试 | `pytest` + 变异验证 |
| G3 | 92 个信源元数据与全部历史数据零丢失 | 清单指纹测试 |
| G4 | 无硬编码凭据，凭据只走环境变量 | `gitleaks` + pytest |
| G5 | 日期/统计/退出码语义一致且可重复 | 幂等测试 + `--deterministic` |
| G6 | 另一个 Agent 能从零接手 | `docs/AGENT_HANDOFF.md` |

### 1.3 非目标（Phase 0 当时明确不做）
* 多用户、鉴权、权限模型。（至今仍不做）
* Web UI / API 服务。（仍未开始，归属 P3-D）
* LLM 摘要管线。（仍未开始，归属 P3-A / P3-B）
* 数据库化存储：**已在 P1 交付**（SQLite：`data/blogfeeds.db`，契约见 `DATA_MODEL.md` §6b）；
  Markdown 产物降为 legacy 路径，历史产物归档在 `legacy/`。
* 并发抓取：**已在 P1 交付**（有界并发 + 退避，见 `ACQUISITION_SPEC.md`）；
  Phase 0 为保证确定性刻意串行，那条串行路径现由 `legacy_pipeline/` 承担。

## 2. 用户与场景

| 用户 | 场景 | 关心什么 |
|------|------|----------|
| 仓库所有者（主用户） | 每天早上跑一次 `feed.py fetch`，看新文章/导出 | 结果可信、失败可解释、能补跑历史 |
| 定时任务（cron） | 无人值守执行 | 退出码可靠、日志可机器解析、不破坏历史数据 |
| 后续 Agent / 开发者 | 改代码、加 fetcher、加信源 | 契约清晰、测试能抓住回归 |

## 3. 功能需求

### FR-1 抓取
* 支持可插拔 fetcher 链，按优先级自动降级。
* 每个 fetcher 必须回报**显式状态**（`ok/empty/malformed/not_a_feed/http_error/timeout/network_error/disabled`）。
* 失败必须可解释：日志与运行/尝试记录（`crawl_runs` / `fetch_attempts`）要能说清"为什么失败"。

### FR-2 摘要与聚合
* 采集结果入库（`articles` / `article_versions`），这是 P1 起的主路径。
* legacy 路径：每个信源每天最多 10 条（可配置）写入
  `data/exports/<folder>/Daily/summary_{date}.md`，再汇总为 `data/exports/combined_raw_{date}.md`。
  产物落在 gitignored 的 `data/` 下，**不再往仓库根写文件**。
* 合法空 Feed 视为**成功**，并记录"当天已检查"。

### FR-3 索引
* `data/exports/index.json` 必须如实反映**请求日期**的统计，而不是"最新一份"的统计。
* 统计字段必须可复现：同一输入 → 同一字节（`--deterministic`）。

### FR-4 命令行
* 保留 `python3 feed.py` 兼容入口。
* 无效参数必须在**任何写入之前**报错退出。
* 退出码稳定且有文档（0/2/3/4/5/6）。

### FR-5 安全
* 凭据只来自环境变量；日志/异常/报告不得输出凭据。
* 提交前与 CI 都需要 secret 扫描。

## 4. 非功能需求

| 类别 | 要求 | 现状 |
|------|------|------|
| 可重复性 | 同一输入 → 同一输出 | ✅ `--deterministic` + 幂等测试 |
| 可测试性 | 全部测试离线可跑 | ✅ 本地 HTTP server |
| 可观测性 | 结构化日志（text/json）+ 稳定退出码 | ✅ |
| 兼容性 | Python ≥ 3.9 | ✅ 3.9.6 / 3.11 实测 |
| 质量门禁 | ruff / mypy strict / pytest / gitleaks | ✅ CI |
| 数据安全 | 原子写；空数据不覆盖历史 | ✅ |

## 5. 验收标准

见 `docs/phases/P0.md` 的 Definition of Done 与 `docs/evidence/gate-commands.md`
中逐条记录的真实命令与退出码。**未实际执行的项一律标注 NOT RUN。**
