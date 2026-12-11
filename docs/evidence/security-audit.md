# Security Audit — P0.5（ClashX 移除）

| 项 | 值 |
|---|---|
| 基线 | `eaf22be9937f18480aeef16ff4fa193d51dcc69c` |
| 采集时间 (UTC) | 2026-12-11T10:03:47Z |

## 1. 工作树扫描（gitleaks，规则未削弱）

```text
[90m6:03PM[0m [32mINF[0m [1mscanned ~1368226 bytes (1.37 MB) in 138ms[0m
[90m6:03PM[0m [32mINF[0m [1mno leaks found[0m
exit=0
```

## 2. 运行期代码中的 ClashX 引用（应为 2 处：仅弃用说明）

```bash
$ grep -rn "clash\|node_rotate" src/ --include="*.py" -i
```
```text
src/blogfeeds/fetchers/__init__.py:5:注意：历史上曾有 ``node_rotate`` 节点轮换 fetcher，已在 P0.5 整体移除
src/blogfeeds/fetchers/__init__.py:6:（见 docs/adr/ADR-001-remove-clashx.md）。
src/blogfeeds/fetcher.py:37:    "node_rotate": (
src/blogfeeds/fetcher.py:38:        "node_rotate 已在 P0.5 移除（ClashX 集成整体下线）。"
```

## 3. Git 历史残留（只统计数量与位置，不输出任何凭据值）

```bash
# 从历史版本提取旧值仅用于统计命中，值本身不写入任何输出
$ SECRET=$(git show 811a86a:src/fetchers/node_rotate.py | grep -oE 'API_SECRET = "[^"]+"' | sed -E 's/.*"(.*)"/\1/')
$ git log --all --oneline -S"$SECRET" | wc -l
$ git grep -l "$SECRET" 811a86a
```

```text
包含该值的提交数：3
基线提交中命中的文件（路径）：
  - src/fetchers/node_rotate.py
  - "\345\274\200\345\217\221\350\256\260\345\275\225_2026-06-19.md"
```

> 结论：工作树已无凭据；**历史不可变且仍含旧值**。是否已轮换/吊销**需仓库所有者确认**，
> 本报告不作推断，也未执行任何历史重写或 force push。

> 说明：历史中仍存在旧值（详见 docs/SECURITY_MODEL.md §4）。是否已轮换/吊销**需仓库所有者确认**，本报告不作推断。
