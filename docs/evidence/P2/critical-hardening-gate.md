# P2-B.0 Gate G2-B0 执行记录

> 由 `scripts/verify_p2b0.sh` 生成；未执行项标注 NOT RUN，不做推断。
> 本文件是**机器输出**，结论与解释在 `docs/evidence/P2/critical-hardening.md` §「Gate G2-B0」。

| 项 | 值 |
|---|---|
| 采集时间 (UTC) | 2026-12-14T11:50:56Z |
| 分支 | p2b/knowledge-foundation |
| HEAD | `11a9aaeecdc70d4bda599d371a51483a441d153d` |
| P2-B.0 基线 | `b0ba036e39501f81f66b45ba93aeac9345536d80`（四个加固修复的最后一个提交） |
| 工作树 | dirty |
| 迁移目录 | `0001_initial.sql,0002_article_content.sql` |
| OS | Darwin 27.3.0 arm64 |
| Python | Python 3.11.18 |

> 门禁规则：**G2-B0 未 PASS → P2-B 不启用 HTML 正文提取**（P2-B Task 4 / 5 / 7 不得开始，
> `fetch` 不得接入 `--extract`）。

## 1. 四个加固缺陷的回归套件（必须真正执行，不是只收集）

### pytest BF-DB-001 迁移原子性（期望 exit=0 且 passed ≥ 14）

```bash
$ ./.venv/bin/python -m pytest tests/test_migration_atomicity.py -q
```

```text
..............                                                           [100%]
14 passed in 0.12s
```

**exit code: 0，passed: 14（下限 14）**

### pytest G36/G38 DNS 绑定与代理裁定（期望 exit=0 且 passed ≥ 30）

```bash
$ ./.venv/bin/python -m pytest tests/test_dns_binding.py -q
```

```text
..............................                                           [100%]
30 passed in 9.29s
```

**exit code: 0，passed: 30（下限 30）**

### pytest BF-ID-001 身份冲突（期望 exit=0 且 passed ≥ 13）

```bash
$ ./.venv/bin/python -m pytest tests/test_identity_conflict.py -q
```

```text
.............                                                            [100%]
13 passed in 0.76s
```

**exit code: 0，passed: 13（下限 13）**

### pytest BF-RUN-001 入库恢复（期望 exit=0 且 passed ≥ 14）

```bash
$ ./.venv/bin/python -m pytest tests/test_run_recovery.py -q
```

```text
..............                                                           [100%]
14 passed in 7.55s
```

**exit code: 0，passed: 14（下限 14）**

## 2. 全量测试与静态检查

### pytest 全量（基线 421 + 本阶段新增）

```bash
$ ./.venv/bin/python -m pytest -q
```

```text
........................................................................ [ 15%]
........................................................................ [ 30%]
........................................................................ [ 46%]
........................................................................ [ 61%]
........................................................................ [ 77%]
........................................................................ [ 92%]
.................................                                        [100%]
465 passed in 87.52s (0:01:27)
```

**exit code: 0**

### pytest Gate 结构断言（tests/test_p2b0_gate.py）（期望 exit=0 且 passed ≥ 10）

```bash
$ ./.venv/bin/python -m pytest tests/test_p2b0_gate.py -q
```

```text
..........                                                               [100%]
10 passed in 0.12s
```

**exit code: 0，passed: 10（下限 10）**

### ruff check

```bash
$ ./.venv/bin/ruff check .
```

```text
All checks passed!
```

**exit code: 0**

### ruff format --check

```bash
$ ./.venv/bin/ruff format --check .
```

```text
84 files already formatted
```

**exit code: 0**

### mypy (strict)

```bash
$ ./.venv/bin/mypy
```

```text
Success: no issues found in 45 source files
```

**exit code: 0**

## 3. P0 缺陷探针与变异验证

### P0 缺陷探针（10/10 ABSENT）（输出必须含 `PRESENT=0  ABSENT=10`）

```bash
$ ./.venv/bin/python scripts/reproduce_p0.py
```

```text
D9    重复执行产生不一致结果              ABSENT   两次执行字节一致
S2    源码/文档中的硬编码凭据             ABSENT   未发现硬编码凭据

合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0

结论: 全部 P0 缺陷 ABSENT
```

**exit code: 0**

### P0 变异验证（9/9）（输出必须含 `变异验证通过：9 项`）

```bash
$ ./.venv/bin/python scripts/mutation_check.py
```

```text
      恢复后: 1 passed in 0.58s
D7   合法空 Feed 仍算失败                    FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.03s
      恢复后: 1 passed in 0.02s

变异验证通过：9 项缺陷全部能被对应回归测试捕获
```

**exit code: 0**

## 4. 迁移编号 = 0001 + 0002（断言变更，故意为之）

> **为什么断言变了**：P2-B.0 阶段断言的是"本阶段未新增迁移编号"（目录只有 `0001_initial.sql`）。

> P2-B Task 3 合法拥有 `0002_article_content.sql`（正文/质量/提取审计 + 冲突表 + legacy 账本），

> 所以现在的正确断言是"0001 + 0002"。0001 的字节仍由下面的 sha256 锁住，阶段边界没有被放宽：

> P2-B.0 依然没有改 0001，也没有在 P2-B.0 里新增任何迁移。

### 迁移目录为 0001_initial.sql + 0002_article_content.sql

```bash
$ bash -c 
  files=$(cd 'src/blogfeeds/storage/migrations' && ls [0-9][0-9][0-9][0-9]_*.sql)
  echo "$files"
  expected=$(printf '0001_initial.sql\n0002_article_content.sql')
  test "$files" = "$expected"

```

```text
0001_initial.sql
0002_article_content.sql
```

**exit code: 0**

### 0001_initial.sql 字节未改（sha256）

```bash
$ bash -c 
  actual=$(shasum -a 256 'src/blogfeeds/storage/migrations/0001_initial.sql' | cut -d' ' -f1)
  echo "actual   = $actual"
  echo "expected = c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5"
  test "$actual" = 'c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5'

```

```text
actual   = c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5
expected = c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5
```

**exit code: 0**

### 全新库 applied_versions()==[1, 2] 且 schema_migrations 只有 version/applied_at/checksum 三列

```bash
$ bash -c 
  ./.venv/bin/python - <<"PY"
import tempfile
from pathlib import Path

from blogfeeds.storage import Database

db = Database(Path(tempfile.mkdtemp()) / "gate.db")
print("migrate() ->", db.migrate())
print("applied_versions() ->", db.applied_versions())
columns = [row[1] for row in db.conn.execute("PRAGMA table_info(schema_migrations)")]
print("schema_migrations ->", columns)
print("verify_applied_migrations() ->", db.verify_applied_migrations())
assert db.applied_versions() == [1, 2], db.applied_versions()
assert columns == ["version", "applied_at", "checksum"], columns
assert db.verify_applied_migrations() == [1, 2]
db.close()
PY

```

```text
migrate() -> [1, 2]
applied_versions() -> [1, 2]
schema_migrations -> ['version', 'applied_at', 'checksum']
verify_applied_migrations() -> [1, 2]
```

**exit code: 0**

### 全新库 integrity_check()==ok 且 foreign_key_check()==[]

```bash
$ bash -c 
  ./.venv/bin/python - <<"PY"
import tempfile
from pathlib import Path

from blogfeeds.storage import Database

db = Database(Path(tempfile.mkdtemp()) / "gate.db")
db.migrate()
print("integrity_check() ->", db.integrity_check())
print("foreign_key_check() ->", db.foreign_key_check())
assert db.integrity_check() == "ok"
assert db.foreign_key_check() == []
db.close()
PY

```

```text
integrity_check() -> ok
foreign_key_check() -> []
```

**exit code: 0**

## 5. 安全

### gitleaks（工作树）

```bash
$ gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
```

```text
[90m7:53PM[0m [32mINF[0m [1mscanned ~2377457 bytes (2.38 MB) in 242ms[0m
[90m7:53PM[0m [32mINF[0m [1mno leaks found[0m
```

**exit code: 0**

## 6. CI

> NOT RUN：未提供 `GH_RUN_ID`。本地门禁与 CI 是两个独立事实（gotchas G43），

> 本地全绿不能推导 CI 绿；CI 结论见 `docs/evidence/ci-run.md`，没有 Run ID 就写 NOT RUN。

## 7. 逐项结果

| 结果 | 项 | 退出码 |
|---|---|---|
| OK | pytest BF-DB-001 迁移原子性 | 0 |
| OK | pytest G36/G38 DNS 绑定与代理裁定 | 0 |
| OK | pytest BF-ID-001 身份冲突 | 0 |
| OK | pytest BF-RUN-001 入库恢复 | 0 |
| OK | pytest 全量（基线 421 + 本阶段新增） | 0 |
| OK | pytest Gate 结构断言（tests/test_p2b0_gate.py） | 0 |
| OK | ruff check | 0 |
| OK | ruff format --check | 0 |
| OK | mypy (strict) | 0 |
| OK | P0 缺陷探针（10/10 ABSENT） | 0 |
| OK | P0 变异验证（9/9） | 0 |
| OK | 迁移目录为 0001_initial.sql + 0002_article_content.sql | 0 |
| OK | 0001_initial.sql 字节未改（sha256） | 0 |
| OK | 全新库 applied_versions()==[1, 2] 且 schema_migrations 只有 version/applied_at/checksum 三列 | 0 |
| OK | 全新库 integrity_check()==ok 且 foreign_key_check()==[] | 0 |
| OK | gitleaks（工作树） | 0 |
| NOT-RUN | CI（gh run view，未提供 GH_RUN_ID） | - |


**结论：全部已执行项 PASS（CI 项按上表 NOT RUN 计）。**
