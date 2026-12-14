# CI 实跑记录（GitHub Actions）

> 本文件记录 CI 在 **GitHub Actions 上的真实运行结果**——它是"CI 能跑"这件事的唯一权威证据。
> 每个数字、SHA、时间戳都由下文给出的命令取回，读者可原地重跑核对；文件里出现的值一律来自
> 命令输出，不做推断。运行时间为 **2026-12-14**。

## 1. 运行标识

| 项 | 值 |
|---|---|
| 仓库 | `1998x-stack/BlogFeeds-Ecosystem` |
| Workflow | `CI`（`.github/workflows/ci.yml`，`workflow_id` 453173374） |
| Run ID | `49240886926` |
| Run URL | https://github.com/1998x-stack/BlogFeeds-Ecosystem/actions/runs/49240886926 |
| head 分支 | `p2a/repository-governance` |
| head SHA | `dda104f73fb9b55e87cc668a27bbbc28de68b95d` |
| 事件 | `push` |
| `run_attempt` | 1 |
| 开始时间（UTC） | 2026-12-14T08:05:39Z |
| 最后更新时间（UTC） | 2026-12-14T08:07:06Z |
| `status` / `conclusion` | `completed` / `success` |
| 触发者 | `1998x-stack` |
| Runner 标签 | `ubuntu-latest` |
| 实际镜像 | `ubuntu-26.04`（Ubuntu 26.04.1 LTS，runner 2.338.2，镜像版本 20261129.15.1，区域 westus3） |

产生上表的命令：

```bash
gh api repos/1998x-stack/BlogFeeds-Ecosystem/actions/runs/49240886926 \
  --jq '{id,name,event,status,conclusion,head_branch,head_sha,run_attempt,run_started_at,updated_at,path,html_url,actor:.actor.login}'
gh run view 49240886926 --json url --jq .url          # 取 Run URL
git rev-parse HEAD                                    # 本地 HEAD，应与 head_sha 逐字符一致
```

Runner 镜像版本取自任意 job 的 `Set up job` 日志段：

```bash
gh run view 49240886926 --log --job 151486849339 \
  | sed 's/\x1b\[[0-9;]*m//g' \
  | grep -E "Current runner version|26\.04|LTS|Image: ubuntu"
```

**这是本仓库历史上第一次、也是迄今唯一一次 workflow 运行**：

```bash
$ gh api "repos/1998x-stack/BlogFeeds-Ecosystem/actions/runs?per_page=100" --jq .total_count
1
```

## 2. 10 个 job：逐个结论

| # | job 名 | conclusion | 开始（UTC） | 结束（UTC） | job id |
|---|---|---|---|---|---|
| 1 | `secret-scan (gitleaks)` | `success` | 08:05:42 | 08:05:51 | 151486849339 |
| 2 | `ruff (py3.9)` | `success` | 08:05:43 | 08:05:56 | 151486849783 |
| 3 | `ruff (py3.11)` | `success` | 08:05:42 | 08:05:51 | 151486849891 |
| 4 | `mypy` | `success` | 08:05:42 | 08:05:52 | 151486849732 |
| 5 | `pytest (py3.9)` | `success` | 08:05:42 | 08:07:05 | 151486849700 |
| 6 | `pytest (py3.11)` | `success` | 08:05:42 | 08:07:05 | 151486849742 |
| 7 | `pytest (py3.12)` | `success` | 08:05:42 | 08:07:04 | 151486849671 |
| 8 | `CLI 契约（退出码/帮助/无效参数）` | `success` | 08:05:42 | 08:06:00 | 151486849683 |
| 9 | `端到端（本地确定性 Feed）` | `success` | 08:05:42 | 08:06:15 | 151486849749 |
| 10 | `P1 契约（注册表/数据库/CLI/SSRF）` | `success` | 08:05:42 | 08:06:22 | 151486849964 |

**10/10 `success`，没有 `failure` / `cancelled` / `skipped` 的 job。**（上表按职责排序；API 返回顺序不同，
时间戳与 id 逐条取自 API。）

产生上表的命令：

```bash
gh run view 49240886926 --json jobs \
  --jq '.jobs[] | "\(.conclusion)\t\(.name)\t\(.startedAt)\t\(.completedAt)"'
gh api repos/1998x-stack/BlogFeeds-Ecosystem/actions/runs/49240886926/jobs \
  --jq '.jobs[] | "\(.name)\t\(.id)"'
```

## 3. 每个 job 里值得单独记下的输出

单条日志的取法（job id 见 §2 表；`sed` 用于剥掉 Actions 的 ANSI 颜色码）：

```bash
gh run view 49240886926 --log --job <job_id> \
  | sed 's/\x1b\[[0-9;]*m//g' | grep -E '<下面的关键词>'
```

| job | 关键输出（原文） | 取法关键词 |
|---|---|---|
| `secret-scan` | `20 commits scanned.` / `scanned ~383725 bytes (383.73 KB) in 101ms` / `no leaks found` / `✅ No leaks detected` | `commits scanned\|no leaks found\|leaks detected` |
| `ruff (py3.9)`、`ruff (py3.11)` | `All checks passed!` + `72 files already formatted` | `All checks passed\|already formatted` |
| `mypy` | `Success: no issues found in 41 source files` | `no issues found` |
| `pytest (py3.9)` | `350 passed in 74.22s` | `passed in` |
| `pytest (py3.11)` | `collected 350 items` → `350 passed in 72.88s` | `passed in` |
| `pytest (py3.12)` | `350 passed in 70.26s` | `passed in` |
| `CLI 契约` | `blogfeeds 0.3.0`（`--version` 输出）、`blogfeeds: 用法错误: unrecognized arguments: --definitely-not-a-flag`、`非法日期 'not-a-date'`、`未知 fetcher: nosuch（可用: direct, html_parse, proxy_curl, rsshub）`；三个"期望退出码 2"的断言均未触发失败 | `blogfeeds 0.3.0\|用法错误` |
| `端到端` | `合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0`（P0 探针）；`变异验证通过：9 项缺陷全部能被对应回归测试捕获`；两次构建均打印 `combined_raw_2026-06-19.md generated (21 sources)` 与 `index.json updated: 92 blogs, 208 entries on 2026-06-19`（随后 `cmp` 逐字节比较通过）；`10 passed in 0.05s`（历史信源清单）；"工作树保持干净"步骤未输出失败信息 | `ABSENT\|变异验证通过\|generated\|passed in` |
| `P1 契约` | `sources validate`：`"ok": true` / `"count": 92` / `"enabled": 92`；`sources migrate --dry-run`：`"ok": true` / `"source_count": 92`（`opml_count`/`index_md_count`/`merged_count` 同为 92）；`doctor`：`"ok": true`；`sqlite integrity + foreign keys ok`；`75 passed in 27.42s`（采集/入库/DB 集成）+ `8 passed in 0.12s`（ClashX 移除防回归） | `"ok"\|integrity\|passed in` |

`pytest (py3.11)` 的 `upload coverage` 步骤结论为 `success`，`pytest (py3.9)` / `pytest (py3.12)` 的同一
步骤为 `skipped`——这是 `if: matrix.python == '3.11'` 的设计行为，不是跳过测试：

```bash
gh run view 49240886926 --json jobs \
  --jq '.jobs[] | select(.name=="pytest (py3.11)") | .steps[] | "\(.number)\t\(.conclusion)\t\(.name)"'
```

## 4. 注解（annotations）：只有 Node.js 20 弃用告警

10 个 job 全部带 **1 条 `warning` 级注解**，内容是同一类：GitHub 把只支持 Node 20 的 action
强制跑在 Node 24 上。

```bash
# 逐 job 取注解（job id 见 §2）
gh api repos/1998x-stack/BlogFeeds-Ecosystem/check-runs/<job_id>/annotations \
  --jq '.[] | "\(.annotation_level)\t\(.message)"'
```

实际出现的三种措辞（其余 job 与第二种完全相同）：

| 涉及 job | 注解里点名的 action |
|---|---|
| `secret-scan (gitleaks)` | `actions/checkout@v4`、`gitleaks/gitleaks-action@v2` |
| `ruff`、`mypy`、`pytest`、`CLI 契约`、`端到端`、`P1 契约` | `actions/checkout@v4`、`astral-sh/setup-uv@v5` |
| `pytest (py3.11)`（唯一带上传步骤的 job） | `actions/checkout@v4`、`actions/upload-artifact@v4`、`astral-sh/setup-uv@v5` |

原文（例）：

> Node.js 20 is deprecated. The following actions target Node.js 20 but are being forced to run on
> Node.js 24: actions/checkout@v4, astral-sh/setup-uv@v5. For more information see:
> https://github.blog/changelog/2025-09-19-deprecation-of-node-20-on-github-actions-runners/

**没有来自本项目自身代码的告警**：`pytest` 配置把 warning 变成 error（见 `../gotchas.md` G21），
所以测试期的任何告警都会直接让 job 变红；三个 pytest job 都是 `350 passed`，即运行期零告警。

### 已知维护项

* **4 个 action 的 Node 20 弃用路径**：`actions/checkout@v4`、`astral-sh/setup-uv@v5`、
  `gitleaks/gitleaks-action@v2`、`actions/upload-artifact@v4`。目前只是 `warning`，不影响结论；
  一旦 GitHub 停止强制升级，这些 job 会直接失败。升级 action 版本属于维护动作，**本次运行未改 YAML**。
* **`setup-uv` 缓存写入竞争**：`P1 契约` job 日志里有一行
  `Failed to save: Unable to reserve cache with key setup-uv-1-...，another job may be creating this cache.`
  这是 10 个并发 job 抢同一个缓存键的良性竞争，job 结论仍是 `success`，只影响该次缓存命中率。
* **`punycode` DeprecationWarning**：出现在 `astral-sh/setup-uv@v5` 的 step 日志里
  （`(node:PID) [DEP0040] DeprecationWarning: The punycode module is deprecated`），来源是 action 自身的
  Node 运行时，不是本项目代码。

## 5. 这次运行**证明了**什么

1. **`.github/workflows/ci.yml` 能被 GitHub Actions 解析**。在 run 49240886926 之前，这个 YAML 从未
   被 Actions 解析过——它只是仓库里的一段文本，job 的正确性全靠人工审阅。
2. **10 个 job 在干净检出上全部通过**：GitHub 托管的 Ubuntu 26.04、`actions/checkout` 的全新工作树、
   `uv sync --locked --extra dev` 按 `uv.lock` 装出的锁定环境。本地门禁是在 dirty 工作树上跑的，
   CI 证明的是"从零 clone 也能过"。
3. **具体门禁在 CI 环境下成立**：P0 探针 10/10 `ABSENT`、变异验证 9/9 捕获、
   `index.json` / `combined_raw` 与 `legacy/` 归档逐字节一致、构建后 `git status --porcelain` 为空、
   `sources validate` 92 源 `ok`、SQLite 完整性与外键 `ok`、CLI 三类非法参数退出码为 2。
4. **gitleaks 在完整历史上跑过**（`fetch-depth: 0`）：`20 commits scanned`，`no leaks found`，
   SARIF 结果已作为 artifact 上传。这条是本地 `gitleaks dir` 做不到的（本地只扫当前文件树）。
5. **350 个测试在 3.9 / 3.11 / 3.12 三个解释器上都通过**，与本地 `350 passed` 一致。

## 6. 这次运行**没有**证明什么

1. **没有证明其他操作系统**。10 个 job 全在 `ubuntu-latest`（本次为 Ubuntu 26.04）上跑；macOS /
   Windows 从未跑过。本地开发机是 Darwin 27.3.0 arm64（见 `gate-commands.md` 表头），两者不能互相替代。
2. **没有证明真实网络抓取**。`scripts/live_audit.py` 刻意**不**进 CI（第三方站点不可控，会把不确定
   结果变成红灯）。因此 92 源的真实覆盖率（76/92，DIRECT）、GFW 影响、重定向、`node_rotate`
   实盘行为**仍未在 CI 验证**；它们的手工证据见 `live-source-audit.md` / `live-source-audit.json`。
3. **没有证明运行期性能**。`scripts/benchmark.py` 不在 CI 里，本次运行不产生任何吞吐/延迟数字；
   性能数字的唯一来源仍是 `benchmark-results.json`（本地实测，口径见该文件）。
4. **没有证明"CI 通过才能合并"**。本次是 `push` 事件的一次运行，而且仓库**根本没有开启合并门禁**：
   `main` 未受保护（`Branch not protected`），也没有任何 ruleset。绿灯不影响合并：

   ```bash
   gh api repos/1998x-stack/BlogFeeds-Ecosystem/branches/main/protection   # 404 Branch not protected
   gh api repos/1998x-stack/BlogFeeds-Ecosystem/rulesets                   # []
   ```
5. **没有证明未来**。action 版本会漂移、`ubuntu-latest` 镜像会滚动更新（本次已不是 24.04）。
   本文件记录的是 `dda104f` 在这一天、这个镜像上的事实，改动代码或 CI 后需要重跑并新建记录。

## 7. 复验清单（拿到新 commit 后照做）

```bash
git rev-parse HEAD                                    # 1) 记下 head SHA
gh run list --limit 5 --json databaseId,headBranch,headSha,event,conclusion,createdAt
gh run view <run_id> --json url,status,conclusion,head_sha,event --jq .
gh run view <run_id> --json jobs \
  --jq '.jobs[] | "\(.conclusion)\t\(.name)"'         # 2) 逐 job 结论
gh api repos/1998x-stack/BlogFeeds-Ecosystem/check-runs/<job_id>/annotations \
  --jq '.[] | "\(.annotation_level)\t\(.message)"'    # 3) 注解
gh run view <run_id> --log --job <job_id> | sed 's/\x1b\[[0-9;]*m//g' | grep -E '<关键词>'
```

**规则**：任何"CI 绿了"的陈述都必须能指回一个 Run ID；没有 Run ID 就写 `NOT RUN`。
本地门禁全绿**不等于** CI 绿——为什么，见 `../gotchas.md` G43。
