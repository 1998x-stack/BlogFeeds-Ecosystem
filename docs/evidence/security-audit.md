# Security Audit — P1（ClashX 已移除 / SSRF 防线已建立）

| 项 | 值 |
|---|---|
| 基线 | `eaf22be9937f18480aeef16ff4fa193d51dcc69c` |
| 采集时间 (UTC) | 见下方命令输出 |

## 1. 工作树 secret 扫描

```bash
gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
```

结果：`0 leaks`（exit 0）。

## 2. 运行期代码中的 ClashX 引用

```bash
grep -rn "clash\|node_rotate" src/ --include="*.py" -i
```

只剩 2 处**弃用说明**（`fetchers/__init__.py`、`fetcher.py` 的迁移提示），
无任何配置项/环境变量/模块导入/控制器端点。见 `tests/test_clashx_removed.py`（8 例）。

## 3. Git 历史残留

旧提交仍含旧值（工作树已无读取路径，集成已下线）。
**是否已轮换/吊销需仓库所有者确认**，本报告不作推断；未执行任何历史重写或 force push。
处置步骤见 `docs/SECURITY_MODEL.md` §4。

## 4. 本轮新增的安全能力

| 能力 | 实现 | 测试 |
|------|------|------|
| scheme 白名单 | `url_policy.UrlPolicy.check_static` | `test_sources.py`（file/ftp 被拒） |
| 拒绝 URL 内嵌凭据 | 同上 | `test_credentials_in_url` |
| 私网/回环/IPv6 私网/元数据地址 | `is_public_ip` + 主机黑名单 | 参数化 11 个私有地址 |
| 逐跳重定向校验 | `async_http.get` 手动 follow | `test_redirect_to_private_address_is_blocked` |
| DNS 多地址任一私有即拒 | `check_host` | `test_policy_rejects_when_any_resolved_address_is_private` |
| 响应体大小上限（解压后） | `_read_body` 流式截断 | `test_oversized_response_is_blocked` / `test_compressed_...` |
| 不隐式使用环境代理 | `trust_env=False` | 代码审查 |
| 不保存跨请求 Cookie | `DummyCookieJar` | 代码审查 |
| 不执行 Feed 内 HTML/JS | 只做解析与文本提取 | `feedparse` |
| 原始响应不入库 | `data/` gitignored | `.gitignore` |

## 5. 依赖审计

| 依赖 | 状态 |
|------|------|
| `curl-cffi` / `aiohttp-socks` | **已删除**（0 调用点） |
| `pyyaml` | 新增（配置文件解析，`safe_load`） |
| `aiohttp` / `feedparser` | 保留 |
| `types-pyyaml` | 仅 dev |
