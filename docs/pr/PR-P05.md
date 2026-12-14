# PR-P05 — 彻底移除 ClashX 集成与全部凭据配置

| 项 | 值 |
|---|---|
| Branch | `p0.5/remove-clashx` |
| Commit | `2263a36` |
| Baseline SHA | `eaf22be9937f18480aeef16ff4fa193d51dcc69c` |
| 规模 | 28 files, +520 / −798 |
| 类型 | Security / Removal（破坏性） |

## Scope

删除 ClashX（Clash/ClashX external-controller + 节点轮换）集成，以及它带来的全部凭据配置。
**不做** env-var 迁移——集成整体下线，而不是换个地方读密钥。

## Design Decision

* 信源采集默认直连；需要代理时用通用 HTTP 代理（`BLOG_FEEDS_HTTP_PROXY`，默认空）或 `proxy_curl`。
* 已弃用的 `--chain node_rotate` 不当作"未知参数"，而是显式报"参数已废弃"+ 迁移提示（退出码 2）。
* 系统收敛为 **零凭据配置**：`Settings` 中不再有任何 secret 字段。

## Changed Files

```
删除   src/blogfeeds/fetchers/node_rotate.py
修改   src/blogfeeds/{config,fetcher,core,fetchers/__init__}.py   移除 4 配置项/4 env/注册项
修改   setup.sh                                                    去掉 defaults read
修改   .env.example                                                删除凭据块
删除   pyproject: curl-cffi, aiohttp-socks                         （0 调用点）
新增   tests/test_clashx_removed.py                                8 例防回归
新增   docs/adr/ADR-001-remove-clashx.md, docs/phases/P0.5.md
修改   docs/{SECURITY_MODEL,ARCHITECTURE,gotchas,AGENT_HANDOFF}.md, README, USER-GUIDE
```

## Migration Impact

| 旧用法 | 新行为 |
|---|---|
| `--chain node_rotate` | 退出码 2 + 迁移提示 |
| `BLOG_FEEDS_CLASH_API_SECRET` 等 4 个 env | 忽略且不读取 |
| `curl-cffi` / `aiohttp-socks` | 不再是依赖（`uv.lock` −366 行） |

数据与信源无变化：92 源、历史 Markdown、`index.json` 全部保留。

## Before / After Evidence

| 检查 | Before | After |
|---|---|---|
| `grep -rn 'clash\|node_rotate' src/` | 运行期读取 + 控制器端点 | 仅 2 处弃用提示 |
| 配置中的 secret 字段 | 1 | **0** |
| 依赖 | 7 运行时 | 5 运行时 |
| 测试数 | 109 | **118** |
| `gitleaks dir .` | 0（工作树） | 0 |
| `reproduce_p0.py` | 10/10 ABSENT | 10/10 ABSENT |
| `mutation_check.py` | 9/9 | 9/9 |
| `verify_p0.sh` | 27/27 | 22/22（旧 ClashX 项已删除） |

## Actual Test Results

```
uv run pytest -q                → 118 passed
uv run ruff check .             → All checks passed!
uv run mypy                     → Success: no issues found in 26 source files
scripts/reproduce_p0.py         → 10 PRESENT=0, 全部 ABSENT, exit 0
scripts/mutation_check.py       → 9/9, exit 0
```

## Security Impact

* 移除 1 个真实凭据的全部**运行期读取路径**（工作树已无入口）。
* **历史提交仍含旧值**；是否轮换需仓库所有者确认，见 `docs/SECURITY_MODEL.md` §4。
* 本轮未执行任何历史重写 / force push。

## Known Limitations

* 节点轮换能力不可用（原实现是 ClashX 专属，无法通用化）。
* 若站点仅能通过特定代理节点访问，需要用户自行配置通用 HTTP 代理。

## Rollback Plan

```bash
git revert 2263a36
```
会恢复 ClashX 集成与凭据配置读取；**风险**：恢复后重新引入凭据依赖，
需要同步回滚 `.gitignore`/`.env.example` 的凭据块并自行保管密钥。
