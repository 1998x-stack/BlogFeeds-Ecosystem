# SECURITY

> 状态：Phase 0 初版
> 适用范围：BlogFeeds-Ecosystem 全部源码、配置、文档与 Git 历史
> 最近审计基线：`811a86a5b405a0810f44086cf605667536e1c4d3`

本文档描述系统的资产、信任边界、威胁模型、凭据管理策略，以及**已发生泄露事件**的处置状态。
文档中**不得出现任何凭据原文**——只允许出现凭据所在位置、影响面与轮换步骤。

---

## 1. 资产清单

| 资产 | 位置 | 敏感级别 | 说明 |
|------|------|----------|------|
| ~~ClashX API secret / 控制器地址~~ | **已移除（P0.5）** | — | 见 `docs/adr/ADR-001-remove-clashx.md` |
| 出站代理地址 | 环境变量 `BLOG_FEEDS_HTTP_PROXY`（默认空=直连） | 低 | 不含凭据 |
| 信源清单（92 个 RSS URL） | `config/sources.yaml`（权威）；`legacy/feeds.opml`、`legacy/sources/*/index.md`（历史资产） | 公开 | 全部为公网可访问的博客 |
| 抓取数据（summary / combined_raw / index.json） | `legacy/`（历史产物）；`data/`（运行期，gitignored） | 公开 | 公开博客的标题与链接 |

## 2. 信任边界

```
┌──────────────────────────── 本机（可信） ────────────────────────────┐
│  feed.py / src  ──env──►  出站代理（可选，BLOG_FEEDS_HTTP_PROXY）      │
│         │                        │                                   │
│         │ curl / aiohttp         │ 转发 HTTPS                        │
└─────────┼────────────────────────┼───────────────────────────────────┘
          ▼                        ▼
   ┌──────────────┐        ┌───────────────┐
   │ 公网 RSS 源  │        │ 本地代理       │
   └──────────────┘        └───────────────┘
```

* 系统当前**不需要任何凭据**（P0.5 起 ClashX 集成整体移除）；代理地址若含认证信息，
  只来自环境变量，**不允许写入磁盘文件**。
* 抓取到的 RSS 内容一律视为**不可信输入**：必须按 Feed 契约校验（`docs/DATA_MODEL.md`），
  不得直接拼进 shell 命令或路径（目录名来自 `index.md`/OPML，非来自远端内容）。

## 3. 威胁模型（Phase 0 关注的项）

| 威胁 | 现状 | 处置 |
|------|------|------|
| 凭据进入版本库 | **已发生**（见 §4） | 工作树已移除；**集成本身已整体下线**（P0.5）；历史重写待人工决定 |
| 凭据进入日志 | 已消除 | 仅以 `Secret` 类型传递，`repr/str` 恒为 `***`；CI 有 gitleaks |
| 恶意/畸形 Feed 导致异常成功 | 存在（P0 缺陷 D5） | 严格 Feed 校验 + 明确状态模型 |
| 本地 HTTP server 被其它进程劫持 | 低 | 仅测试使用，绑定 `127.0.0.1`，随机端口 |
| 供应链（依赖被投毒） | 中 | `uv.lock` 锁定版本；CI 使用 `uv sync --locked` |
| SSRF（恶意/被入侵的 Feed 重定向到内网） | 中 | URL 策略 + 逐跳校验（见 §4b） |
| 原始响应落盘被泄露 | 低 | 只写 `data/`（gitignored），内容为公开博客正文 |
| 目录穿越写入 | 低 | 写入路径由 `base_dir` + 本地目录名派生，不来自远端内容 |

**非目标（Phase 0 不处理）**：多用户鉴权、Web UI 访问控制、数据库加密、密钥托管服务（Vault/KMS）。

## 4. 已泄露凭据处置状态

| 项 | 内容 |
|----|------|
| 凭据类型 | ClashX external-controller API secret（Bearer token） |
| 泄露位置（工作树，已在 `p0/security` 修复） | `src/fetchers/node_rotate.py`（硬编码常量）；`docs/archive/开发记录_2026-06-19.md`（正文与示例命令，已归档） |
| 泄露位置（Git 历史） | **含该值的提交 2 个**：`f9ca789`（在 `src/fetchers/node_rotate.py` 硬编码）、`811a86a`（在 `开发记录_2026-06-19.md` 正文里再次写入）；若把“删除该硬编码”的 `659ba3f` 也算上，`git log` 命中 **3 个**。两种口径的差别与可复现命令见本表下方“提交计数口径” |
| 暴露面 | 仓库为 **public**（GitHub API `private=false`），凭据已公开可见 |
| 影响面 | ClashX external-controller 默认仅监听 `127.0.0.1`，**无法被远程直接利用**；但本机任意进程/本地用户可借此读取并切换全部代理配置，属于本地权限提升与流量劫持前置条件 |
| 风险评级 | **Medium**（本地范围 + 公开泄露） |
| 当前状态 | 工作树无凭据；**ClashX 集成已整体移除**（P0.5，代码与配置均不存在）；Git 历史仍含旧值；**是否已轮换需仓库所有者确认** |

**提交计数口径**（2026-12-14 实测，与 `docs/phases/P0.5.md` §6 同一口径）：旧值取自
`f9ca789:src/fetchers/node_rotate.py`，下文用 `<旧值>` 代指、不再复述：

```bash
$ git log -S'<旧值>' --oneline      # 3 条：f9ca789 / 811a86a / 659ba3f
$ git log -G'<旧值>' --oneline      # 3 条（同上）
```

* **3 个提交命中**（`-S` 与 `-G` 结果相同）：`f9ca789` 引入硬编码 + `811a86a` 在文档里再写一次
  + `659ba3f` 删除硬编码（`-S` 统计的是“出现次数变化”，删除也会命中）。
* **含该值的提交 2 个**（`f9ca789`、`811a86a`）；`659ba3f` 是移除它的那个提交。

### 4.1 必须由人工执行的操作（自动化脚本不代做）

> 以下三步涉及真实凭据轮换与强推，属于不可自动化的高影响操作，由仓库所有者执行。
> 执行前请确认没有其他协作者正在基于旧历史工作。

**步骤 1：轮换凭据（优先级最高，与历史重写解耦）**

```bash
# 任选其一
#  a) 在 ClashX 图形界面中重新生成 external-controller secret
#  b) 或编辑 Clash 配置的 secret 字段后重启 ClashX
# 随后把新值只写入本地 .env（已被 .gitignore 忽略）：
#   BLOG_FEEDS_CLASH_API_SECRET=<new-secret>
```

轮换后旧值立即失效，公开历史中的泄露值随之失去利用价值——**这一步比重写历史更紧急**。

**步骤 2（可选）：重写 Git 历史**

```bash
# 依赖 git-filter-repo（pip install git-filter-repo）
git clone --mirror git@github.com:1998x-stack/BlogFeeds-Ecosystem.git bf-mirror.git
cd bf-mirror.git
# 把 <LEAKED_SECRET> 替换为历史中的真实值（不要写进任何提交过的文件）
printf '%s==>***REMOVED***\n' '<LEAKED_SECRET>' > replace.txt
git filter-repo --replace-text replace.txt --force
git push --force --all && git push --force --tags
```

**步骤 3：事后收尾**

* 通知所有协作者重新 `git clone`（旧历史克隆仍含泄露值）。
* 若仓库曾是公开状态，假定凭据已被抓取/索引，**轮换是唯一有效补救**。
* GitHub 侧可另行开启 Secret Scanning Push Protection（Settings → Code security）。

### 4.2 长期防复发

* 所有配置项走环境变量，`.env.example` 只放占位符。
* `.gitignore` 忽略 `.env` 与密钥文件。
* CI 强制执行 `gitleaks detect`（见 `.github/workflows/ci.yml`），失败即阻断合并。
* 本地可选启用 pre-commit：`gitleaks protect --staged`。

## 4b. P1 新增：出站请求安全（SSRF）

采集引擎对所有出站 URL 执行统一策略（`src/blogfeeds/domain/url_policy.py`），
适用点：Feed URL、**每一跳重定向**、OPML/配置导入、导出后的文章 URL。

| 拒绝类别 | 例子 |
|----------|------|
| 非 http/https | `file:`, `ftp:`, `data:`, `javascript:` |
| URL 内嵌凭据 | `https://user:pw@host/` |
| 私有/回环/链路本地/保留/多播 | `10/8`, `192.168/16`, `127.0.0.1`, `::1`, `169.254.169.254` |
| IPv4-mapped 私有 | `::ffff:10.0.0.1` |
| 云元数据主机名 | `metadata.google.internal` |
| 超长 URL | > 2048 字符 |

补充规则：

* **DNS 多地址任一私有即拒绝**（防 rebinding），并把**通过校验的地址钉进连接**：
  `UrlPolicy.resolve_and_validate()` 的结果经 `PinnedResolver` 交给连接器，连接器不再自行解析
  主机名（G36，见 `docs/evidence/P2/critical-hardening.md`）。
* **每一跳重定向重新校验**（鲜跳 SSRF 是最常见的绕过手法）。
* 响应体上限 5 MiB（**解压后**），流式截断。
* `trust_env=False`：不隐式读取环境代理。入库路径（`feed.py fetch`）**不支持代理**：
  `BLOG_FEEDS_HTTP_PROXY` 非空即 `ProxyNotSupportedError`（退出码 3），因为远端代理自己解析目标，
  会把地址钉住作废；该变量只影响 legacy `--chain proxy_curl`（手工排障用）。
* `DummyCookieJar`：不跨请求保存 Cookie（减少跨域信息泄漏与状态污染）。
* 测试放行只有两个显式入口：`UrlPolicy(allowed_hosts=...)`（精确主机）与 CLI
  `--allow-private-networks`。CLI 那个是**双重开关**：必须同时满足
  1. 命令行显式传入 `--allow-private-networks`，**并且**
  2. 环境变量 `BLOG_FEEDS_ENV=test`；
  两条缺一，命令在抓取开始之前就以退出码 2 失败（`--allow-private-networks 是仅测试开关…`）。
  真正生效时还会往 stderr 打一条"已放行私有地址"的警告，便于事后发现有人用了它。
  这样生产环境既不会被误配置削弱 SSRF 防护，也不会被"攻击者可控的调用参数"单独打开。
  已移除的生产开关形态：单独的 `--allow-private-networks`（P1 复审缺陷 I6）。

## 5. 运行环境安全要求

* Python ≥ 3.9，依赖由 `uv.lock` 锁定（`uv sync --locked`）。
* 抓取进程只需出站网络；不需要入站端口。
* 源码中不存在任何读取凭据的路径；未配置的 fetcher 经 `is_available()` 返回 `False`
  被链路跳过，不会以默认值发起请求（防止"配置缺失但仍带默认值运行"）。
  `tests/test_clashx_removed.py` 守住这一状态。

## P3/P4 预定边界（未实现）

P2 无凭据。P3-A 用户显式配置 BLOG_FEEDS_LLM_BASE_URL / BLOG_FEEDS_LLM_API_KEY，环境变量或 ignored .env；模板空，不覆盖现有 .env。模型 endpoint 与不可信外部网络分离，禁止凭据重定向/跨域泄露；key 不入日志/API/bundle/Prompt/证据/cache/提交。文章、README、搜索结果、源码片段均为不可信数据，LLM 无任意工具执行权限。P4 受控应用任务逐跳 UrlPolicy/DNS pinning、大小/超时/频率/预算/许可/授权；不执行第三方代码。UI 默认 loopback 同源，保留旧 D-10 非 loopback 显式配置及认证要求。见 [产品规格](OPPORTUNITY_ENGINE_SPEC.md)。
