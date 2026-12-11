# SECURITY_MODEL

> 状态：Phase 0 初版
> 适用范围：BlogFeeds-Ecosystem 全部源码、配置、文档与 Git 历史
> 最近审计基线：`811a86a5b405a0810f44086cf605667536e1c4d3`

本文档描述系统的资产、信任边界、威胁模型、凭据管理策略，以及**已发生泄露事件**的处置状态。
文档中**不得出现任何凭据原文**——只允许出现凭据所在位置、影响面与轮换步骤。

---

## 1. 资产清单

| 资产 | 位置 | 敏感级别 | 说明 |
|------|------|----------|------|
| ClashX external-controller API secret | 环境变量 `BLOG_FEEDS_CLASH_API_SECRET` | **高** | 可切换本机代理节点、读取全部节点配置 |
| ClashX external-controller 地址/端口 | `BLOG_FEEDS_CLASH_API_URL` | 中 | 仅本机回环，泄露后便于定向攻击 |
| 出站代理地址 | `BLOG_FEEDS_HTTP_PROXY` | 低 | 基础设施信息 |
| 信源清单（92 个 RSS URL） | `feeds.opml`、`{blog}/index.md` | 公开 | 全部为公网可访问的博客 |
| 抓取数据（summary / combined_raw / index.json） | 仓库根与 `{blog}/Daily/` | 公开 | 公开博客的标题与链接 |

## 2. 信任边界

```
┌──────────────────────────── 本机（可信） ────────────────────────────┐
│  feed.py / src  ──env──►  ClashX external-controller (127.0.0.1)     │
│         │                        │                                   │
│         │ curl / aiohttp         │ 切换节点                          │
└─────────┼────────────────────────┼───────────────────────────────────┘
          ▼                        ▼
   ┌──────────────┐        ┌───────────────┐
   │ 公网 RSS 源  │        │ 本地代理       │
   └──────────────┘        └───────────────┘
```

* 凭据只跨越"进程环境 → 本机回环"这一条边界，**不允许写入磁盘文件**。
* 抓取到的 RSS 内容一律视为**不可信输入**：必须按 Feed 契约校验（`docs/DATA_MODEL.md`），
  不得直接拼进 shell 命令或路径（目录名来自 `index.md`/OPML，非来自远端内容）。

## 3. 威胁模型（Phase 0 关注的项）

| 威胁 | 现状 | 处置 |
|------|------|------|
| 凭据进入版本库 | **已发生**（见 §4） | 已从工作树移除、改为环境变量；历史重写待人工执行 |
| 凭据进入日志 | 已消除 | 仅以 `Secret` 类型传递，`repr/str` 恒为 `***`；CI 有 gitleaks |
| 恶意/畸形 Feed 导致异常成功 | 存在（P0 缺陷 D5） | 严格 Feed 校验 + 明确状态模型 |
| 本地 HTTP server 被其它进程劫持 | 低 | 仅测试使用，绑定 `127.0.0.1`，随机端口 |
| 供应链（依赖被投毒） | 中 | `uv.lock` 锁定版本；CI 使用锁定环境 |
| 目录穿越写入 | 低 | 写入路径由 `base_dir` + 本地目录名派生，不来自远端内容 |

**非目标（Phase 0 不处理）**：多用户鉴权、Web UI 访问控制、数据库加密、密钥托管服务（Vault/KMS）。

## 4. 已泄露凭据处置状态

| 项 | 内容 |
|----|------|
| 凭据类型 | ClashX external-controller API secret（Bearer token） |
| 泄露位置（工作树，已在 `p0/security` 修复） | `src/fetchers/node_rotate.py`（硬编码常量）；`开发记录_2026-06-19.md`（正文与示例命令） |
| 泄露位置（Git 历史） | `f9ca789` 与 `811a86a` 两个提交均包含该凭据；`git log -S` 可定位 |
| 暴露面 | 仓库为 **public**（GitHub API `private=false`），凭据已公开可见 |
| 影响面 | ClashX external-controller 默认仅监听 `127.0.0.1`，**无法被远程直接利用**；但本机任意进程/本地用户可借此读取并切换全部代理配置，属于本地权限提升与流量劫持前置条件 |
| 风险评级 | **Medium**（本地范围 + 公开泄露） |
| 当前状态 | 工作树已脱敏；**真实凭据尚未轮换**；Git 历史尚未重写 |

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

## 5. 运行环境安全要求

* Python ≥ 3.9，依赖由 `uv.lock` 锁定。
* 抓取进程只需出站网络；不需要入站端口。
* `node_rotate` fetcher 在缺少 `BLOG_FEEDS_CLASH_*` 配置时**自动禁用**，
  不会以默认凭据发起任何请求（防止"配置文件缺失但仍带默认值运行"）。
