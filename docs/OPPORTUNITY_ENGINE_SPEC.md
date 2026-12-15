# Indie Developer Intelligence — 产品与算法规格

> 2026-12-15，基线 6dc76a4。访谈需求已确认；算法、阈值、数据结构和阶段安排为待验证设计。非交付报告。
> 产品范围见 [PRD](PRD.md)，实施归属见 [计划索引](superpowers/plans/README.md)。本规格修订旧 P3 产品目标，保留 P2、证据、预算、安全和 API 基础契约。

## 1. 九轮访谈决定

| 问题 | 用户确认 |
|---|---|
| 核心价值 | 工程复用 > 创业洞察 > 技术情报/积累/学习 |
| 边界 | L2 知识理解和抽象，不分析用户仓库或实施代码 |
| 分析对象 | F 产品机会、E 开源资产、C 工程模式 |
| 研究方式 | D 分级研究 |
| 默认首页 | B Product Opportunity Database |
| 机会偏好 | F 单人开发可行 > B 商业验证 > E 垂直领域 |
| 市场 | A 已验证市场中的差异化机会 |
| 收入目标 | B Micro SaaS，人民币 5,000–30,000 元/月，非收入承诺 |
| 输出 | C 广度候选 + 少量深入研究 |

机会首页并不改变工程复用的第一使用价值。三个一等对象共享采集、证据、预算和模型；日报只是派生产物，不按天重复创建实体。系统不接管项目实施。

## 2. 共享流水线

P2 immutable snapshots → triage → structured candidates → evidence gate → entity resolution → opportunity / asset / pattern → rank/review → CLI/API/UI。P3 默认仅分析本地已采集资料；可以提取原文外链但标记未核验。P4 才启用受控引用追踪和主动搜索。LLM API 是 P3 唯一新增外部调用。外部资料均不可信；模型无任意工具、文件、数据库或 shell 权限。网络由应用层受控任务执行，逐跳 SSRF、DNS 绑定、大小、超时、限流、robots/许可及授权。凭据只发给明确配置的可信 API endpoint，不随外链转发。

共享 Article/ContentSnapshot/EvidenceSpan/Claim/ResearchRun/Feedback；分析记录模型、prompt/schema 版本、输入 hash、产生时间。Evidence 绑定 snapshot_id、chunk_id、Unicode 半开区间 [start,end)、quote、hash、来源。定位与语义支持分开；主张类型区分事实、作者意见、自述、推断、商业假设、未解决问题。记录冲突、来源独立性与核验日期；不能把 LLM 推断写成已证事实。

## 3. Product Opportunity Engine

### 3.1 领域对象与身份

稳定 opportunity_id，title、customer_segment、problem_statement、workflow、existing_solutions、differentiation、mvp_scope、development/operational_complexity、acquisition_hypotheses、risks、first_seen_at、last_verified_at、research_status。竞品、价格、商业证据、关联资产/模式可独立查询。状态 CANDIDATE → EVIDENCE_PENDING → RESEARCHED → REVIEWED；REJECTED/ARCHIVED 可重新审查。研究已完成不等于市场已验证。

商业证据等级 UNKNOWN / PRICING_OBSERVED / DEMAND_SUPPORTED / PAYMENT_SUPPORTED / REVENUE_REPORTED / REVENUE_VERIFIED；等级基于来源，不自动升档。标价仅证明标价，自述收入标明自述，禁止推算成真实收入。缺乏商业证据只保留候选。

规范化客户、任务、问题和已有方案；FTS 取近邻，确定性来源/候选指纹幂等；语义相似仅提议合并，明确等价规则或人工确认后合并，保留稳定 ID、alias、历史及撤销审计。不同客户/工作流不能仅凭标题合并。

### 3.2 初始排序与门槛

| 维度 | 权重 | 依据 |
|---|---:|---|
| 单人开发及运营可行性 | 30 | MVP/依赖/客服/合规负担 |
| 商业验证 | 25 | 竞品、需求/付费证据 |
| 垂直切入 | 20 | 明确付费客户与工作流 |
| 获客可行性 | 10 | 渠道与可验证假设 |
| 技术复用 | 10 | 资产、许可、集成成本 |
| 差异化 | 5 | 竞品缺口 |

维度为 [0,100] 或 UNKNOWN，记录理由、引用与打分版本。已知维度加权和/已知权重为 provisional score；coverage = 已知权重/100，独立 evidence confidence 表示来源质量、时效、独立性及语义支持。初始精选门：具体客户及问题、开发可行性已评估、至少一个可核验既有商业产品且有需求证据、无未解决重大合规风险、coverage≥80%。缺证据不放行，候选/精选可为零。

MRR 情景 = 订阅单价 × 客户数；目标客户数 = ceil(目标 MRR/单价)；简化结余 = MRR − 单客成本×客户数 − 固定成本。币种、周期、税费、退款、支付手续费、获客及人工假设明确；未知为 null；非订阅收入单列。价格不能证明客户规模，情景不是预测。

## 4. Technical Asset Discovery

稳定仓库身份（host/owner/repo；平台 ID 可空，保留改名 alias），fork/镜像不默认合并。字段 capabilities、reusable_components（模块路径或文档证据）、integration_method、stack、architecture、license/SPDX、license_evidence、commercial_constraints、maintenance_observed_at、integration_cost、deployment_requirements、limitations、evidence_refs。P3 提取本地原文中引用；P4 读取公开元数据、README、许可证，高价值才读取必要源码。禁止执行陌生代码。Stars 不是质量代理；未知许可不批准商业复用，不得编造源码路径。

初始权重：可复用性30、集成20、维护15、商业适配15、文档架构10、运行成本10；unknown 单列，许可为独立约束。按 capability 检索和关联机会，而非只按项目名称。

## 5. Engineering Pattern Library

pattern_id、name、category、problem、context、mechanism、solution、prerequisites、invariants、tradeoffs、applicability、anti_patterns、failure_modes、optional_pseudocode、evidence_refs、review_status。检索已有模式 → 新增/补充/矛盾/重复；保留不同适用条件、修订和冲突证据。示例、推断、经验证实践分别标示；不把通用 LLM 建议变成事实。关联资产、机会。

## 6. 分级研究与预算

建议初始上限：每轮 triage 100 篇、深度原文分析20篇、候选10个；P4 引用追踪最多5、主动研究最多3；不是强制数量或吞吐承诺。按 novelty、相关性、证据缺口、反馈排序。每次外部任务有 query、允许域/连接器、最大请求/跳转/耗时/文档/token 限额；未配置搜索明确 NOT CONFIGURED。先测92源有效线索率，再有依据补充官方定价、公开用户反馈、HN/Product Hunt 等来源，不盲目扩源。

每次模型调用（重试、修复、复审、综合）原子预留，结算实际用量；缺 usage 保守结算预留且标记 unknown，不能释放可能已计费额度。外部请求也计预算。远端成功本地崩溃可能重复计费，明确披露。缓存键覆盖任务、快照/检索输入 hash、provider/model/revision、prompt/schema/hash、参数、策略版本。业务写与 lease fencing / job 完成同事务。反馈收藏、无关、拒绝、已复用；点击不等于商业成功。

## 7. Web 与交付

默认 Opportunities 首页：候选、精选、研究、收藏；按分数/证据状态/客户/时间筛选。详情问题、客户、竞品、证据等级、MVP、资产/模式、收入情景与风险。Assets/Patterns 同级，按能力检索；Evidence Inspector 精确快照与核验时间；Reader、Daily Brief（新增/更新机会和知识，可空）、Jobs、Sources、Settings 支撑。真实空态/错误态/部分数据，禁止假评分、假进度和演示数据冒充产出。本地同源，CLI/API 同一应用服务。

## 8. 验收目标（待校准）

冻结100篇真实文章（含负样本、近重复、矛盾、证据不足）、50个真实开源资产、50个人工标注模式；记录 ID/hash、来源时间、许可、标注规约/分歧、固定分母；开发与盲测分离。P2 正文冻结集可复用不替代商业标注。缺真实样本或模型记 NOT COMPLETE。

| 指标 | 目标与口径 |
|---|---|
| 机会 precision | ≥85%，真阳性/输出候选 |
| 机会重复率 | ≤5%，重复实体/输出实体 |
| 精选商业证据覆盖 | 100%，满足精选门/精选机会，空集合单列 |
| 重要事实引用可定位 | 100%，hash/offset 可复核/发布重要事实引用 |
| 人工证据语义支持 | ≥95%，支持的 claims/抽检 claims |
| 许可分类准确率 | ≥95%，正确/人工标注资产，unknown 计入分母并报告覆盖 |
| 模式正确性 | ≥90%，机制及边界正确/抽检模式 |
| 严重无证据商业结论 | 0，出现即阻塞发布 |
| 缓存命中新增调用 | 0 |
| 耗尽预算后新发调用 | 0 |

同时报告 recall、样本数、失败分布、每有效候选 token/耗时、信源线索率。产品指标分别记录每周人工确认可复用资产/模式数、被收藏并推进验证的机会数；复用不等于商业成功。所有权重、门槛、规模是初始设计而非实测结果。
