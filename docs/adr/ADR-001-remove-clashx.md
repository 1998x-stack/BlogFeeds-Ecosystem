# ADR-001: 移除 ClashX 集成与全部凭据

* 状态：**Accepted**（P0.5 实施）
* 日期：P0.5
* 基线：`eaf22be9937f18480aeef16ff4fa193d51dcc69c`
* 取代：P0 的 `docs/pr/PR-1-security.md` 中"迁移到环境变量"的做法

## 背景

P0 阶段发现仓库存在硬编码的 ClashX external-controller API secret，当时的处置是
**把它迁移到环境变量**（`BLOG_FEEDS_CLASH_API_SECRET` 等），并保留
`node_rotate` fetcher 的节点轮换能力。

这个处置解决了"凭据入库"，但没有解决更根本的问题：

1. **需求消失**：用户已不再需要 ClashX / 自动节点轮换。
2. **复杂度不划算**：为绕开"按节点 IP 封锁"，系统引入了
   控制器协议、节点清单、分组名、Bearer 认证、子进程 curl、macOS `defaults read`
   依赖——只在单机 macOS + 特定代理客户端下可用。
3. **安全面**：任何"控制器 + 凭据"模型都要求进程持有可修改本机代理配置的能力，
   与"抓 92 个公开 RSS"这一目标严重不成比例。
4. **P0 遗留**：`node_rotate` 覆盖率仅 42%，无法在 CI 或 Linux 上验证。

## 决策

**彻底移除** ClashX 集成，而不是继续以环境变量方式保留：

| 移除项 | 位置（移除前） |
|--------|----------------|
| `node_rotate` fetcher（节点轮换） | `src/blogfeeds/fetchers/node_rotate.py`（整文件删除）。路径是 P2-A 子包化**之前**的布局，当时的 `fetchers/` 现已并入 `acquisition/fetchers/` |
| 4 个配置项 | `Settings.clash_api_url/api_secret/group/nodes`、`clash_configured` |
| 4 个环境变量 | `BLOG_FEEDS_CLASH_API_URL/API_SECRET/GROUP/NODES` |
| 注册与链路顺序 | `fetchers/__init__.py` |
| macOS `defaults read` 依赖 | `setup.sh`、`USER-GUIDE.md`、`README.md` |
| 无调用的依赖 | `curl-cffi`、`aiohttp-socks`（确认 0 调用点） |

**保留**：通用 HTTP 代理（`BLOG_FEEDS_HTTP_PROXY`，默认关闭、直连、无凭据、不切换节点、
不改系统网络状态）。

## 迁移路径

```
旧: python3 feed.py --chain node_rotate
新: 默认直连即可；如确需代理，设置 BLOG_FEEDS_HTTP_PROXY=http://host:port
    并使用 --chain proxy_curl
```

废弃参数会得到明确错误（不是"未知参数"）：

```
$ python3 feed.py --chain node_rotate
blogfeeds: 用法错误: 参数已废弃 —— node_rotate: node_rotate 已在 P0.5 移除
（ClashX 集成整体下线）。默认使用直接连接；如需代理请设置 BLOG_FEEDS_HTTP_PROXY
并用 proxy_curl（当前可用: direct, proxy_curl, rsshub, html_parse）
```

## 影响

| 方面 | 影响 |
|------|------|
| 可移植性 | ✅ Linux / macOS 无 ClashX 均可运行（不再依赖 macOS 专有工具） |
| 安全 | ✅ 系统不再持有任何凭据；`gitleaks` 规则保留用于历史扫描 |
| 依赖 | ✅ 少 2 个未使用的可选依赖（`curl-cffi`、`aiohttp-socks`） |
| 网络能力 | ⚠️ 受封锁站点的成功率可能下降。这是**已知且接受**的取舍：可靠性将在 P1 由通用异步引擎 + 重试 + 条件请求改善，而不是靠节点轮换 |
| 数据 | ✅ 无影响（未改动任何信源与历史数据） |

## 历史凭据残留

* 工作树：已无任何凭据（`gitleaks dir` = 0）。
* **Git 历史**：旧提交仍含该 secret。是否已轮换**不由本仓库推断**——需要仓库所有者确认。
  详见 `docs/SECURITY.md` §4 与 `docs/evidence/security-audit.md`。
* 未执行、也不得自动执行：`git filter-repo` 历史重写、`git push --force`。

## 验证

`tests/test_clashx_removed.py`（8 个用例）锁定本决策：

1. 运行期代码不得出现配置项/环境变量/模块导入/控制器端点/`defaults read`
2. `node_rotate.py` 已删除
3. 未注册 `node_rotate`
4. 废弃参数给出迁移提示
5. 无本地控制器端点
6. `setup.sh` 无 ClashX 依赖
7. `.env.example` 无凭据变量
8. `pyproject.toml` 不再声明未使用依赖

## 备选方案（未采用）

| 方案 | 不采用的原因 |
|------|--------------|
| 保留但默认禁用（P0 做法） | 代码与凭据模型仍在，覆盖率无法提升，安全面不变 |
| 保留为可选插件包 | 只有一个使用者、需要外部专有客户端；YAGNI，且仍要维护协议 |
| 用通用代理池替代节点轮换 | 需要额外服务与凭据管理，超出"抓公开 RSS"的需要 |
