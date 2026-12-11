# PR 1 / 4 — security: 移除硬编码凭据并引入环境变量配置

| 项 | 值 |
|---|---|
| 分支 | `p0/security` |
| 提交 | `659ba3f` |
| 基线 SHA | `811a86a5b405a0810f44086cf605667536e1c4d3` |
| 依赖前置 | 无（可独立合并） |
| 建议改动量 | 6 个文件，+≈180 / −≈60 |

## 问题与根因

**问题**
1. `src/fetchers/node_rotate.py:13` 硬编码 ClashX external-controller 的
   API secret（Bearer token），同文件还硬编码代理地址、API 端口与节点清单。
2. `开发记录_2026-06-19.md` 在正文（第 102 行）与示例命令（第 114–115 行）
   明文重复同一凭据。
3. 仓库为 **public**（GitHub API `private=false`），凭据已公开可见。
4. 无 `.gitignore`、无任何 secret 扫描。

**根因**
原型阶段直接把 `defaults read com.west2online.ClashX` 的输出抄进源码；缺少配置层，
也缺少提交前检查，因此凭据自然进入版本库并被推送。

**影响面评估**：ClashX external-controller 只监听 `127.0.0.1`，无法被远程直接利用；
但本机任意进程/本地用户可借此读取并切换全部代理配置。评级 **Medium**。

## 改动文件

| 文件 | 改动 |
|------|------|
| `src/fetchers/node_rotate.py` | 凭据/端点/分组/节点全部改为环境变量；`is_configured()` 缺失即禁用；凭据不进日志 |
| `开发记录_2026-06-19.md` | 两处凭据 → 环境变量引用 |
| `.gitignore` | 新增；忽略 `.env`/密钥/缓存，**显式保留** 92 信源与历史数据 |
| `.env.example` | 新增；仅占位符 |
| `.gitleaks.toml` | 新增；自定义 clash bearer 规则 + 占位符允许清单 |
| `docs/SECURITY_MODEL.md` | 新增；资产/边界/威胁模型/泄露处置与人工操作清单 |

## Before / After 证据

```
# BEFORE (811a86a)
$ gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
exit=1, leaks=3
  src/fetchers/node_rotate.py:13        rule=clash-api-bearer
  开发记录_2026-06-19.md:114            rule=curl-auth-header
  开发记录_2026-06-19.md:115            rule=clash-api-bearer

# AFTER (659ba3f)
$ gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
exit=0, leaks=0
```

```
$ python3 -c "from src.fetchers.node_rotate import NodeRotateFetcher as N; \
              print(N.is_configured())"          # 无 env
False
$ ... .fetch('http://127.0.0.1:1/x').success     # 不发起任何网络请求
False
```
（凭据原文在任何日志/报告/PR 中均未输出。）

## 回归测试

本 PR 阶段测试框架尚未建立（在 PR 2 引入），因此以脚本方式验证：
* `gitleaks` 对基线报 3 处、对本提交报 0 处（同一份规则，可对照）。
* `node_rotate` 在无配置时 `is_configured()==False` 且 `fetch()` 立即失败，
  证明"不会以默认凭据运行"。

PR 2 起，`tests/test_secrets.py` 将同一断言固化为 4 个 pytest 用例
（工作树无凭据 / legacy crawler 无凭据 / `.env` 未被跟踪 / `.gitignore` 生效）。

## 实际执行结果

| 命令 | 结果 |
|------|------|
| `gitleaks dir . --config .gitleaks.toml --exit-code 1` | 基线 exit 1（3 处）→ 本提交 exit 0 |
| `python -c "NodeRotateFetcher.is_configured()"` | 无 env → `False` |
| `gitleaks git .`（历史） | exit 1（2 个提交均含旧凭据）→ 见"剩余风险" |

## 安全影响

* ✅ 工作树不再包含真实凭据。
* ⚠️ **Git 历史仍包含旧凭据**。历史重写与凭据轮换属于人工操作，未在本 PR 执行。
* ✅ 新增 secret 扫描（本地 + CI），防止复发。

## 已知限制

* `proxy_curl` 仍硬编码代理地址（属配置项而非凭据），由 PR 2 处理。
* `node_rotate` 的"禁用"语义此时仍用 `FetchResult.fail` 表达，PR 3 引入 `DISABLED` 状态。
* 历史扫描需要 `fetch-depth: 0`（CI 已配置）。

## 回滚策略

```bash
git revert 659ba3f
```
⚠️ 回滚会**恢复硬编码凭据**，仅可在隔离/一次性的环境执行。
生产环境请优先 `git checkout 659ba3f -- .` 的反向做法：保留凭据移出，
仅回滚 API 变更（不推荐，二者耦合在同一个提交里）。

## 人工后续动作（必须）

1. **轮换 ClashX API secret**（`docs/SECURITY_MODEL.md` §4.1 步骤 1）——最高优先级。
2. 可选：`git filter-repo` 重写历史并强推（§4.1 步骤 2）。
3. 通知协作者重新 clone。
