# P2-A 仓库治理前后对照证据

本文件回答一个问题：**治理前后到底变了什么，凭什么相信数字**。每一行都给出 Before / After
与产出该数字的**原样命令**；所有计数来自两份 inventory JSON 的具体键，而不是散文或记忆。

| 项 | 值 |
|---|---|
| 采集时间（UTC） | 2026-12-14T04:32Z |
| 分支 | `p2a/repository-governance` |
| Before 基线 | 提交 `b8988dd`（= `9928198~1`，迁移前最后一次提交）；`inventory-before.json` 由它的工作树产出 |
| After 采集 | 提交 `e95b770`（inventory-after 由它的工作树产出） |
| 最后一次测量 | 提交 `4b37eff`（第二轮终审修复）：§2 的 `Tests passed` 与 §6 的 `pytest -q` 块取自这里 |
| 工具 | `scripts/audit_repository.py`（只读；退出码 1 = 存在 `UNKNOWN`） |
| 证据文件 | `docs/evidence/P2/{inventory-before,inventory-after}.{json,csv}`、`docs/evidence/P2/crawler-removal.json`、`legacy/MANIFEST.json` |

## 0. 结论

- **历史资产零丢失**：迁移前 209 个历史资产（`by_category.LEGACY_DATA=205` + `by_category.RUNTIME=4`）
  逐个按 `sha256` 核对 —— **117 个原样进入 `legacy/`**，**92 个 `crawler.py` 是有意删除**（另立删除证据），
  内容被改写的 0 个、下落不明的 0 个（见 §3）。`legacy/` 下受跟踪的文件数是 **118**，比这 117 多 1 个：
  多出的是 `legacy/MANIFEST.json` **清单自身**（它是迁移产物，不在自己的清单里）。
- 仓库根目录从 **117** 个条目降到 **14** 个（干净检出）；92 个信源目录与 4 个运行期产物全部移出。
- 重复 `crawler.py` **92 → 0**；`src/blogfeeds` 顶层从 **25 个扁平模块 + 2 个子包** 收敛为
  **5 个模块 + 6 个子包**。
- 测试 **301 → 334**（不减），9 道门禁全绿（见 §6）。口径见 §2.1：本行的 After 值取自
  修复提交 `4b37eff`（最后一次测量），不是更早的 322/323/332。
- `UNKNOWN` **21 → 25**，**不为 0 是设计选择**，不是遗漏（见 §5）：审计脚本禁止自动判定/删除。
  因此 `audit_repository.py` 的退出码 1 **不**进门禁 —— 它是证据采集器，不是 pass/fail 门（见 §6 末）。

## 1. 口径：数字来自哪里

### 1.1 三种数字，别混用

| 称呼 | 含义 | 出处 |
|---|---|---|
| **tracked 文件数** | git 索引里的文件 | `git ls-tree -r --name-only <rev> \| wc -l` |
| **被审计文件数**（`totals.files`） | 审计脚本**实际盘到的**工作树文件 | `inventory-*.json` → `totals.files` |
| **记录派生计数** | 从逐文件记录里数出来的（`.py`、`.md`、`crawler.py`…） | `inventory-*.json` → `records[].path` / `records[].category` |

`totals.files` = 被审计文件数 ≠ tracked 文件数，因为：未跟踪文件会计入；被 `.gitignore` 排除的
本地产物（`.venv`、`data/`、`*.log`、`*.db`、缓存）不计入；脚本自己产出的 `inventory-*` 不计入。

### 1.2 三条**不可比性**（必须知道，否则会算错 1～4 个文件）

1. **未跟踪文件**：Before 基线盘的是**工作树**，因此含 1 个从未入库的文件
   `docs/rasks-p2-p3.prompt`（55 524 B，未跟踪）。本次 After 采集在同一工作树里做，**同样包含它**
   —— 两份 inventory 在这条上口径一致。但**全新 clone 里没有这个文件**，所以在 clone 里重跑
   会比本文件的 `totals.files` 少 1（255 → 254）；Before 侧另缺下面两个未提交文件，因此少 3
   （336 → 333）。两个数都是 §1.3 干净检出的实测值，不是推算。
   另外 Before 采集时 `scripts/audit_repository.py` 与 `tests/test_audit_repository.py` 尚未提交
   （Task 1 刚创建），它们也被计入 —— 这才是 tracked 333 与 `totals.files` 336 相差 3 的全部原因。
2. **审计排除自身产物**：`docs/evidence/**/inventory-*` 不参与盘点（否则报告正文里出现的每个路径
   都会把文件"引用"成 `ACTIVE`，基线失真且不可重跑），而是列在 `excluded_generated`。
   所以 `totals.files` **永远不含这 4 个文件**（before 2 个 + after 2 个）。
   **本文件不匹配该模式**，会被计入，而且本文件正文里写出的完整相对路径会被算作"引用"。
   实测（本文件已在工作树、但未提交时重跑 `audit_repository.py`）：

   ```
   files=256  by_status={ACTIVE:118, LEGACY:118, UNKNOWN:20}  referenced_files=123
   UNKNOWN→ACTIVE 翻转的 5 个：docs/evidence/baseline.md、src/blogfeeds/__main__.py、
                              src/blogfeeds/application/__init__.py、
                              tests/test_config.py、tests/test_storage.py
   ```

   即：在**本证据提交之后**重跑，正确的期望值是 `files=256`、`UNKNOWN=20`。
   本文件表格里的 255 / 25 是 `e95b770`（这些证据文件尚不存在）的值——两者差的就是本文件自己。
3. **`duplicates` 刻意跳过 0 字节文件**：`build_report()` 只有 `size_bytes > 0` 才参与 sha256 分组，
   空文件另列在 `empty_files`（否则所有空文件会合成一个巨大的"重复组"）。本项目两份 inventory 的
   `empty_files` 都是 0，所以这条差异本次没有实际影响，但读 `duplicate_files` 时必须知道。

**幂等性**（同一工作树连跑三次，`totals`/`by_category`/`records`）：

```
run1 (inventory-after 尚不存在) : files=255 by_status={ACTIVE:112, LEGACY:118, UNKNOWN:25}
run2                            : files=255 by_status={ACTIVE:112, LEGACY:118, UNKNOWN:25}
run3                            : files=255 by_status={ACTIVE:112, LEGACY:118, UNKNOWN:25}
run1 vs run2 : 仅 excluded_generated 多出 2 行（第一次运行时 after 产物还没被创建，见 1.2 第 2 条）
run2 vs run3 : diff 为空（JSON 与 CSV 均逐字节一致）
```

即：文件内容与计数完全可重现；唯一会变的是"这次审计排除了哪些自己产的报告"。

### 1.3 干净检出交叉核对

`git archive` 导出两个提交（无工作树污染），用**同一个**脚本再盘一次：

```bash
git archive b8988dd | tar -x -C /tmp/p2a-before-clean
git archive e95b770 | tar -x -C /tmp/p2a-after-clean
python3 scripts/audit_repository.py --json /tmp/x.json      # 在导出目录内执行
```

| | 干净检出 Before (`b8988dd`) | 干净检出 After (`e95b770`) |
|---|---|---|
| `totals.files` | 333 | 254 |
| `totals.by_status` | `{ACTIVE:107, LEGACY:205, UNKNOWN:21}` | `{ACTIVE:111, LEGACY:118, UNKNOWN:25}` |

与 §1.2 第 1 条完全对得上（333+3=336、254+1=255；LEGACY 与 UNKNOWN 不受未跟踪文件影响）。

### 1.4 复算全部记录派生计数

下面的脚本重算本表里所有"记录派生"行（**不需要重跑审计**）：

```bash
.venv/bin/python - <<'EOF'
import json
for tag, f in [("before", "docs/evidence/P2/inventory-before.json"),
               ("after",  "docs/evidence/P2/inventory-after.json")]:
    d = json.load(open(f)); r = d["records"]
    n = lambda pred: sum(1 for x in r if pred(x))
    print(f"== {tag}")
    print("  totals.files            ", d["totals"]["files"])
    print("  by_status               ", d["totals"]["by_status"])
    print("  by_category             ", d["by_category"])
    print("  .py / .md / crawler.py  ", n(lambda x: x["path"].endswith(".py")),
          n(lambda x: x["path"].endswith(".md")), n(lambda x: x["path"].endswith("/crawler.py")))
    print("  under legacy/           ", n(lambda x: x["path"].startswith("legacy/")))
    print("  duplicate_groups        ", d["totals"]["duplicate_groups"])
    print("  duplicate_files         ", d["totals"]["duplicate_files"])
    print("  empty_files             ", d["totals"]["empty_files"])
    print("  excluded_generated      ", d["excluded_generated"])
    print("  unknown                 ", len(d["unknown"]))
EOF
```

实际输出（未截断）：

```text
== before
  totals.files             336
  by_status                {'ACTIVE': 110, 'LEGACY': 205, 'UNKNOWN': 21}
  by_category              {'CI': 1, 'CONFIG': 7, 'DEPLOY': 1, 'DOC': 41, 'EVALUATION': 10, 'LEGACY_DATA': 205, 'ROOT_FILE': 2, 'RUNTIME': 4, 'SCRIPT': 8, 'SOURCE': 36, 'TEST': 21}
  .py / .md / crawler.py   155 162 92
  under legacy/            0
  duplicate_groups         0
  duplicate_files          0
  empty_files              0
  excluded_generated       ['docs/evidence/P2/inventory-before.csv', 'docs/evidence/P2/inventory-before.json']
  unknown                  21
== after
  totals.files             255
  by_status                {'ACTIVE': 112, 'LEGACY': 118, 'UNKNOWN': 25}
  by_category              {'CI': 1, 'CONFIG': 6, 'DOC': 42, 'EVALUATION': 11, 'LEGACY_DATA': 118, 'ROOT_FILE': 2, 'SCRIPT': 10, 'SOURCE': 41, 'TEST': 24}
  .py / .md / crawler.py   72 163 0
  under legacy/            118
  duplicate_groups         0
  duplicate_files          0
  empty_files              0
  excluded_generated       ['docs/evidence/P2/inventory-after.csv', 'docs/evidence/P2/inventory-after.json', 'docs/evidence/P2/inventory-before.csv', 'docs/evidence/P2/inventory-before.json']
  unknown                  25
```

第 4–9 行的计数与第 10 行的 `by_category.RUNTIME` 都直接来自上面这两段：`before` 是
`336 / ACTIVE 110·LEGACY 205·UNKNOWN 21`，`after` 是 `255 / ACTIVE 112·LEGACY 118·UNKNOWN 25`。
（`before` 的 `ACTIVE 110` 比 §1.3 干净检出的 `107` 多 3，就是 §1.2 第 1 条那三个未提交文件。）

## 2. 前后对照表

| # | 度量 | Before | After | 证据命令 | 口径 / JSON 键 |
|---|---|---|---|---|---|
| 1 | Tracked files | **333** | **256** | `git ls-tree -r --name-only b8988dd \| wc -l` / `… e95b770 \| wc -l` | tracked 口径；与本证据提交无关（本提交 +3 → 259） |
| 2 | Root entries (non-hidden) | **113** | **10** | 干净检出后 `ls \| wc -l`（§1.3 的两个目录） | 不含 `.git` 与本地缓存 |
| 3 | Root entries (all) | **117** | **14** | 干净检出后 `ls -A \| wc -l` | 同上，含隐藏配置 `.env.example`、`.github`、`.gitignore`、`.gitleaks.toml`；本机工作树实测 22（见 §7.1） |
| 4 | Python files | **155** | **72** | §1.4 | `records[].path` 以 `.py` 结尾 |
| 5 | Markdown docs | **162** | **163** | §1.4 | `records[].path` 以 `.md` 结尾（92 个 `index.md` 仍在，只是换了父目录） |
| 6 | Legacy crawler.py | **92** | **0** | §1.4 | `records[].path` 以 `/crawler.py` 结尾；**有意删除**，见 §4 |
| 7 | Legacy data files under `legacy/` | **0** | **118** | §1.4 | `records[].path` 以 `legacy/` 开头（= `by_category.LEGACY_DATA` = 118）。**这 118 ≠ §3 的 117**：117 个是迁移进来的历史文件，第 118 个是 `legacy/MANIFEST.json` 自身（清单不列自己） |
| 8 | Duplicate files | **0** | **0** | §1.4 | `totals.duplicate_files`（组数 `totals.duplicate_groups` 亦为 0/0；不含 0 字节文件，见 1.2 第 3 条） |
| 9 | Empty files | **0** | **0** | §1.4 | `totals.empty_files` |
| 10 | Tracked runtime artifacts | **4** | **0** | §1.4 | `by_category.RUNTIME`：`index.json`、`index.json.bak-2026-06-19`、`combined_raw_2026-06-19.md`、`feeds.opml`（现位于 `legacy/`，判为 `LEGACY_DATA`） |
| 11 | Broken markdown internal links | **0**（无守卫） | **0**（有守卫） | `.venv/bin/python -m pytest -q -k test_no_broken_internal_markdown_links` | 由 `tests/test_docs_governance.py::test_no_broken_internal_markdown_links` 强制；Before 值是用同一段检查逻辑对 `b8988dd` 干净检出实测（12 篇现行文档、0 死链），当时**没有**任何测试守着它 |
| 12 | Unused dependencies | **未测量** | **0** | 见 §2.2 | 无 JSON 键，逐条 `grep` |
| 13 | Tests passed | **301** | **334** | 见 §2.1 | `pytest -q` 末行（在 `4b37eff` 上实测） |
| 14 | Modules at `src/blogfeeds` top level | **27 个条目**（25 个 `.py` + 子包 `db/`、`fetchers/`） | **11 个条目**（5 个 `.py` + 6 个子包） | `git ls-tree --name-only b8988dd:src/blogfeeds \| wc -l` / `ls src/blogfeeds`（去掉本机的 `__pycache__`） | After 的 5 个模块：`__init__.py`、`__main__.py`、`cli.py`、`cli_fetch.py`、`cli_sources.py`；6 个子包：`domain/ acquisition/ storage/ runtime/ application/ legacy_pipeline/` |

### 2.1 `Tests passed` 的 Before 是怎么来的

Before 侧**没有留存**当时的 pytest 原始输出（`b8988dd:docs/evidence/gate-commands.md` 里最后一条
记录还是 P0 时代的 `118 passed`）。所以 Before 是**现在实测**的：

```bash
git archive b8988dd | tar -x -C /tmp/p2a-before-clean
cd /tmp/p2a-before-clean && PYTHONPATH=$PWD/src <repo>/.venv/bin/python -m pytest -q -p no:cacheprovider
# → 301 passed in 56.37s（定稿前重跑一次，结果同为 301，仅耗时有差）
```

一句限制：这个 301 只含 `b8988dd` **提交内**的测试；Task 1 新增的 5 个审计测试当时尚未提交
（§1.2 第 1 条），若把它们算进去 Before 应为 **306**。无论 301 还是 306，After 的 334 都满足
"测试数不减"。

After 侧的计数**变过三次**，这里统一成一个数（334）并说明来历，避免同一分支出现多个"当前值"：

| After 值 | 出处提交 | 变化原因 |
|---|---|---|
| 322 | `e95b770` | 本文件正文与 §6 最初采集时的值 |
| 323 | `c81eab9` / `6c310f5`（`docs/evidence/regression-results.md` 刷新时） | 终审加了一步 CI e2e 校验，随之新增 1 个测试 |
| 332 | `a79fa74`（终审修复波） | 新增 9 个守卫测试：`--build-raw` 干净检出回退 3 个、路径级旧模块守卫 2 个、默认基准目录哨兵 3 个、`legacy/` 清单差异 1 个（另把 1 个同义反复的旧测试改为数文件系统，不计数） |
| **334** | **`4b37eff`**（本文件现值） | 第二轮终审修复新增 2 个：同一棵树里连跑两次 `--build-raw` 的回归 1 个（`tests/test_cli_contract.py`）、扫描根判据的单测 1 个（`tests/test_config.py`） |

测得命令与输出见 §6 的 `pytest -q` 块（`334 passed`，HEAD `4b37eff`）。

### 2.2 `Unused dependencies`：查了什么、结果是什么

`pyproject.toml` 的依赖清单逐条按**导入名**在源码树里找（`yaml` 对应 `pyyaml`）：

```bash
for pkg in aiohttp feedparser yaml; do
  printf "%-12s " "$pkg"; grep -rln "^import $pkg\|^from $pkg" src/ | tr '\n' ' '; echo
done
```

实际输出（**顺序不敏感**：`grep -rln` 按文件系统遍历顺序列出同一行内的多个文件，
文件集合相同即一致，不要逐字节比对）：

```
aiohttp      src/blogfeeds/acquisition/fetchers/direct.py src/blogfeeds/acquisition/async_http.py src/blogfeeds/legacy_pipeline/core.py
feedparser   src/blogfeeds/acquisition/feedparse.py
yaml         src/blogfeeds/acquisition/service.py src/blogfeeds/domain/sources.py
```

`pyproject.toml` 里有**两个都叫 `dev` 的块**，两边的依赖都逐条查了：

- `[project.optional-dependencies].dev`：`pytest>=8.0`、`pytest-cov>=5.0`、`ruff>=0.6`、`mypy>=1.10`
  （安装入口：`uv sync --locked --extra dev`，与 `scripts/setup.sh` 完全一致）
- `[dependency-groups].dev`：`types-pyyaml>=6.0.12.20250915`
  （PEP 735 的默认 dev group，`uv sync` 会自动装）

逐个依赖的核对：

- `pytest`：16 个 `tests/*.py` 直接 `import pytest`；
- `pytest-cov`：`.github/workflows/ci.yml` 用 `pytest --cov --cov-report=term-missing`（4 处命中）；
- `ruff` / `mypy`：命令行工具，不由代码导入（`.venv/bin/ruff`、`.venv/bin/mypy` 存在）；
- `types-pyyaml`：`yaml` 的类型存根，供 mypy `strict` 用。

**结论：3 个运行期依赖 + 5 个 dev 依赖（两处 `dev` 块合计）全部有使用者，未使用依赖 = 0。**
Before 侧无此度量 —— 当时更实际的问题是 `requirements.txt` 与 `pyproject.toml` **两份依赖声明**
（Task 5 已删除 `requirements.txt`，本次 `by_category.CONFIG` 因此 7 → 6）。

### 2.3 分类迁移：`DEPLOY` 1 → 0（`setup.sh` → `scripts/setup.sh`）

`by_category` 里有一个类别整块消失（§1.4 输出里 Before 有 `'DEPLOY': 1`，After 没有这个键）。
这不是漏算：`setup.sh` 换了位置，**同时也换了内容**。

| | 路径 | `category` | `size_bytes` | `sha256` |
|---|---|---|---|---|
| Before | `setup.sh`（仓库根） | `DEPLOY` | 3028 | `3dc7b953…bf761739` |
| After | `scripts/setup.sh` | `SCRIPT` | 3130 | `e259a296…38e139` |

- **类别为什么变了**：`audit_repository.classify()` 先按目录前缀判定，`scripts/` 命中 `SCRIPT`
  就直接返回；`DEPLOY`（`_DEPLOY_NAMES = {"setup.sh"}`）只在文件名落在根目录时才生效。
  因此 `DEPLOY` 1 → 0，`SCRIPT` 8 → 10（+`scripts/setup.sh`、+`scripts/migrate_legacy_assets.py`）。
  `DEPLOY` 这个类别本身仍保留在脚本里（`deploy/` 前缀 + 根目录 `setup.sh` 名字规则），只是当前
  仓库里没有文件再落到它。
- **内容为什么也变了**（不是纯 `git mv`）：随迁移一并修了 dev extra ——
  `uv sync --quiet` → `uv sync --locked --extra dev --quiet`（不加 `--extra dev`，uv 会把
  ruff/mypy/pytest 从 `.venv` 里裁掉，开发者随后无法跑门禁），同时 `cd "$(dirname "$0")"` →
  `cd "$(dirname "$0")/.."`（脚本挪进 `scripts/` 后要先回仓库根）、删掉已不存在的
  `requirements.txt` 回退分支、以及 `all_sources` 的 import 路径
  （`blogfeeds.fetchers` → `blogfeeds.acquisition.registry`）。以上四处就是 3028 → 3130 B、
  sha256 变化的原因。

## 3. 历史资产零丢失核对

```bash
.venv/bin/python - <<'EOF'
import json
b = {r["path"]: r for r in json.load(open("docs/evidence/P2/inventory-before.json"))["records"]}
a = {r["path"]: r for r in json.load(open("docs/evidence/P2/inventory-after.json"))["records"]}
removal = json.load(open("docs/evidence/P2/crawler-removal.json"))
manifest = json.load(open("legacy/MANIFEST.json"))
del_hashes = {e["sha256"] for e in removal["sha256"]}
hist = {p: r for p, r in b.items() if r["category"] in ("LEGACY_DATA", "RUNTIME")}
moved = deleted = 0; bad = []
for p, r in hist.items():
    if p.endswith("/crawler.py"):
        deleted += 1 if r["sha256"] in del_hashes else 0; continue
    target = ("legacy/" + p) if r["category"] == "RUNTIME" else ("legacy/sources/" + p)
    if a.get(target, {}).get("sha256") == r["sha256"]:
        moved += 1
        assert manifest[target.removeprefix("legacy/")] == r["sha256"], target
    else:
        bad.append(p)
print(len(hist), moved, deleted, bad)
EOF
# → 209 117 92 []
```

解读（`209 = 117 + 92`，0 例外）：

| 去向 | 数量 | 证据 |
|---|---|---|
| 原样迁入 `legacy/sources/<folder>/`（`index.md` + `Daily/summary_*.md`） | 113 | 两份 inventory 同路径同 `sha256`；`legacy/MANIFEST.json` 逐条一致 |
| 原样迁入 `legacy/`（根目录 4 个运行期产物） | 4 | 同上 |
| **有意删除**的 `crawler.py` | 92 | `docs/evidence/P2/crawler-removal.json`（§4） |
| **内容被改写 / 丢失** | **0** | 上面的脚本输出 `[]` |

`legacy/MANIFEST.json` **209 条** = 现存 117 个文件 + 92 个已删除的 `crawler.py` 摘要（清单本身
按设计不改写，删除另立证据）。这三条守卫写在 `tests/test_legacy_assets.py`
（`test_all_legacy_summaries_preserved`、`test_legacy_files_are_tracked_and_unmodified`、
`test_deleted_crawlers_match_removal_report`），随 `pytest` 每次执行。

## 4. 92 个 `crawler.py`：有意删除，不是"数字自己掉了"

治理前每个信源目录下都有一份 `crawler.py`（92 份），是同一套逻辑的重复实现；信源注册表
（`config/sources.yaml` → `SourceRegistry`）已覆盖全部 92 个源，且这 92 个文件在代码里
**0 引用**。因此这是**决策 + 证据**，不是计数漂移：

```json
// docs/evidence/P2/crawler-removal.json（节选结构）
{"total": 92, "sources_covered_in_registry": 92, "referenced_by": [],
 "sha256": [{"folder": "antirez.com", "path": "legacy/sources/antirez.com/crawler.py", "sha256": "c7bc…"}]}
```

- `total = 92`：删了多少；
- `sources_covered_in_registry = 92`：删除的前提成立（注册表全覆盖）；
- `referenced_by = []`：没有代码引用它们（删除前实测）；
- `sha256[]`：92 条逐个摘要，供事后核对"删掉的确实是这 92 个文件"。

强制它的测试：`tests/test_legacy_assets.py::test_no_legacy_crawler_remains_and_all_sources_covered`
与 `::test_legacy_crawler_code_is_not_referenced`（后者用 `-i` + `grep` 返回码校验，避免空匹配真空通过）。
`pyproject.toml` 里"92 份 crawler.py 不参与 lint"的 `extend-exclude` 条目也一并删除。

## 5. `UNKNOWN` 21 → 25

审计脚本的判定顺序是 `LEGACY → ACTIVE → UNUSED → UNKNOWN`：一个文件既不在 `legacy/`、又没有
import/路径引用、又不是 0 字节，只会被判 `UNKNOWN`，**绝不**自动归为 `UNUSED` 或删除
（`recommended_action = manual_review`）。所以 `UNKNOWN` 非 0 是**设计结果**。

Before 的 21 个 `UNKNOWN` **一个都没被消解**（`docs/...` 与 `tests/...` 按治理规则不追改），
新增的 4 个都来自本轮移动/新建：

| 分组 | 数量 | 为什么仍是 `UNKNOWN` |
|---|---|---|
| `docs/pr/PR-*.md` | 7 | 历史 PR 记录，冻结不追改；没有别的文件写出它们的仓库相对路径 |
| `docs/superpowers/plans/*.md` | 7 | 计划快照，冻结不追改 |
| `docs/adr/ADR-002`、`ADR-003` | 2 | 决策记录，正文不互相引用；`test_docs_governance` 只校验内链，不写入路径文本 |
| `docs/evidence/baseline.md`、`live-source-audit.md` | 2 | 历史评测记录，冻结不追改 |
| `docs/archive/*` | 2 | **本轮新增**：6 份根目录历史文档迁入 `docs/archive/` 后其中 2 份无人引用（另 4 份被现行文档提到路径，判 `ACTIVE`）；归档正文冻结，只有 banner 指向现行文档 |
| `src/blogfeeds/__main__.py` | 1 | 由 `python -m blogfeeds` 的模块机制调用，代码里没有一条 `import` 指向它 |
| `tests/test_config.py`、`tests/test_storage.py` | 2 | pytest 按文件路径收集，没有被别的模块 import |
| `src/blogfeeds/application/__init__.py`、`runtime/__init__.py` | 2 | **本轮新增**：只有 docstring；引用统计只在 `from blogfeeds import application` 这类语句上命中父包名，子模块被 import 时不命中 `__init__.py`。这是引用计数口径的**已知假阴性**，不是死代码 |

这 25 个文件全部 `recommended_action = manual_review`：需要人工判定归属，本轮**没有**删任何一个。
本文件正文写出了其中 5 个的完整路径，因此在本证据提交后重跑审计，它们会被算作"被本文件引用"
而变成 `ACTIVE`，`UNKNOWN` 显示为 **20**（见 §1.2 第 2 条的实测）。这不是治理状态变化，
只是审计的文本引用口径把"证据文档提到它"也算成了引用。

## 6. 门禁关键输出（完整输出可按下列命令复跑）

这些块里**只有 gitleaks 一处是节选**（去掉它的 ASCII banner 与 ANSI 颜色码，保留两条结论行，
已在块内标注）；其余每块都是该命令的**完整**输出，没有截断。块内的时间戳/耗时/扫描字节数来自
本文件定稿前的最后一次重跑；与首次采集相比，通过项与计数未变，只有这些易变指标不同。

```bash
$ .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
All checks passed!
72 files already formatted
Success: no issues found in 41 source files
# exit 0

$ .venv/bin/python -m pytest -q
........................................................................ [ 21%]
........................................................................ [ 43%]
........................................................................ [ 64%]
........................................................................ [ 86%]
..............................................                           [100%]
334 passed in 59.74s
# exit 0

$ .venv/bin/python scripts/reproduce_p0.py
被测代码树: /Users/x/Desktop/codes/BlogFeeds-Ecosystem
Python: 3.11.18
包名: blogfeeds

D1    DirectFetcher 初始化参数不匹配   ABSENT   CHAIN_OK 2
D2    HTTP Session 生命周期错误      ABSENT   direct 抓取可用且 session 已释放
D3    指定日期未传递给保存函数             ABSENT   summary/combined 均为请求日期
D4    无效 CLI 参数未报错             ABSENT   4 类无效参数均被拒绝
D5    非法 Feed 被误判为成功           ABSENT   未写入 summary，已判失败
D6    HTTP 错误响应被误判为成功          ABSENT   FETCHER_OK=False STATUS=http_error
D7    合法空 Feed 被误判为失败          ABSENT   === Done: 0/1 feeds saved (empty: 1) ===
D8    统计数据与日期不一致               ABSENT   统计已绑定请求日期
D9    重复执行产生不一致结果              ABSENT   两次执行字节一致
S2    源码/文档中的硬编码凭据             ABSENT   未发现硬编码凭据

合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0

结论: 全部 P0 缺陷 ABSENT
# exit 0

$ .venv/bin/python scripts/mutation_check.py
#    变异（重新引入缺陷）                       期望                         实际
------------------------------------------------------------------------------------------------
D1   DirectFetcher 构造参数不匹配            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.57s
      恢复后: 1 passed in 0.57s
D2   Session 未被关闭                     FAIL -> PASS               mutated_rc=4 restored_rc=0  OK
      变异后: 1 error in 0.09s
      恢复后: 1 passed in 0.66s
D3   保存时忽略 run_date                   FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.56s
      恢复后: 1 passed in 0.57s
D4   不校验 fetcher 链名称                  FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed, 7 passed in 4.10s
      恢复后: 8 passed in 4.07s
D8   统计最新一份 summary 而非请求日期            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.07s
      恢复后: 1 passed in 0.06s
D9   确定性模式下仍用墙钟                       FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.57s
      恢复后: 1 passed in 0.58s
D5   损坏 Feed 仍算成功（忽略解析器告警）            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.03s
      恢复后: 1 passed in 0.02s
D6   HTTP 错误响应仍算成功（不看状态码）             FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.58s
      恢复后: 1 passed in 0.58s
D7   合法空 Feed 仍算失败                    FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.03s
      恢复后: 1 passed in 0.02s

变异验证通过：9 项缺陷全部能被对应回归测试捕获
# exit 0

$ gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
# 节选：省略 gitleaks 的 ASCII banner 与 ANSI 颜色码，保留两条结论行
12:44PM INF scanned ~3236013 bytes (3.24 MB) in 231ms
12:44PM INF no leaks found
# exit 0

$ bash scripts/verify_p0.sh 2>&1 | tail -4
[OK] 信源清单指纹校验（92 个）                 exit=0
[OK] 历史数据清点                                   exit=0
[OK] index.json 可复现（同日两次构建逐字节一致） exit=0
gate result: PASS
# exit 0

$ bash scripts/verify_p1.sh 2>&1 | tail -4
[OK] JSON stdout 必须是合法 JSON                         exit=0
[OK] gitleaks（工作树）                                  exit=0
[OK] 安全相关 pytest                                      exit=0
gate result: PASS
# exit 0
```

`verify_p0.sh` / `verify_p1.sh` 两条命令本身就带 `| tail -4`，所以上面 4 行就是该命令的完整输出。
完整 stdout 分别是 22 行 `[OK]` + 1 行 `gate result`（23 行）与 24 行 `[OK]` + 1 行 `gate result`（25 行），
`tail -4` 保留的是最后三条明细与结果行（去掉 `tail` 即可复跑全部）。

注意：`verify_p0.sh` / `verify_p1.sh` 会**重写** `docs/evidence/gate-commands.md` 与
`regression-results.md`（时间戳/HEAD/耗时字段）。本次采集保留了这两个文件的既有内容不动，
把门禁输出的尾部抄在上面，避免把"刷新证据文件"混进治理证据提交。

**`audit_repository.py` 不是门禁的一部分**（这是刻意设计）。CI 与依赖声明里没有任何引用：

```bash
$ grep -rn "audit_repository" .github/workflows/ pyproject.toml
# 无输出，退出码 1（grep 无命中）
```

`scripts/` 下**有**命中，但一条也不是接线；为了不让读者以为上面的 grep 是挑范围藏结果，把
那 4 条原样列出来：

```bash
$ grep -rn "audit_repository" scripts/ --exclude-dir=__pycache__
scripts/audit_repository.py:12:    python3 scripts/audit_repository.py --json docs/evidence/P2/inventory-before.json
scripts/audit_repository.py:13:    python3 scripts/audit_repository.py --json /tmp/inv.json --csv /tmp/inv.csv
scripts/migrate_legacy_assets.py:50:from audit_repository import find_references  # noqa: E402
scripts/migrate_legacy_assets.py:70:#: 根目录待归档的历史运行期产物范围（与 ``audit_repository._RUNTIME_PATTERNS`` 一致）。
# exit 0
```

- `scripts/audit_repository.py:12-13`：脚本自己的 usage 注释；
- `scripts/migrate_legacy_assets.py:50`：**唯一的真实代码依赖** —— 迁移脚本
  `from audit_repository import find_references`，复用审计脚本的引用扫描函数；
  `:70` 是同文件里与 `_RUNTIME_PATTERNS` 保持同步的注释；
- 两者都是被 `scripts/` 里的人工命令调用，**没有任何 workflow 或 `pyproject.toml` 钩子指向它**。

（`--exclude-dir=__pycache__` 只为去掉本机缓存噪声：不加它时 grep 会额外多打两行
`Binary file scripts/__pycache__/… .pyc matches`，与仓库内容无关。）

它在门禁里唯一的覆盖是 `tests/test_audit_repository.py` 的 5 个单测（`pytest` 的一部分）。
只要还有 `UNKNOWN`，`audit_repository.py` 就以 **exit 1** 结束；把它接成 pass/fail 门禁会让
"有人新写了一份没人引用的文档"直接卡住 CI，而正确反应是人工判定。所以：**门禁通过 ≠
`UNKNOWN` 为 0**，这两件事在本仓库被明确分开。

## 7. 未达标 / 已知偏差

### 7.1 根目录条目数：目标 ≤ 20，实测**按口径达标、按本机 `ls -A` 不达标**

| 口径 | 实测 | 是否 ≤ 20 |
|---|---|---|
| 干净检出（`git archive`）`ls -A` | **14** | 达标 |
| 全新 clone `ls -A`（多 `.git` 一个） | 15 | 达标 |
| 本机工作树 `ls -A` | **22** | **不达标（22 > 20）** |
| 本机工作树 `ls`（非隐藏） | 11 | 达标 |

本机的 22 里有 8 个是 `.gitignore` 排除的、与仓库内容无关的本地条目：
`.git`、`.venv`、`.coverage`、`.mypy_cache`、`.pytest_cache`、`.ruff_cache`、`.superpowers`、`data/`。
spec 该行的 Before 写的是 "100+/~230 tracked"，即 tracked 口径 —— 按同一口径的 After 是 14/15。
**如果评审要求"裸 `ls -A` ≤ 20"，这条未达标**，且不能靠删仓库内容解决（删掉的是别人的本地产物）。

### 7.2 `UNKNOWN` 不是 0（25 个，本证据提交后重跑显示 20）

见 §5。这是把"禁止自动删除未知归属文件"当硬约束的代价：21 个历史 `UNKNOWN` 未被消解，
本轮又新增 4 个（2 份归档文档 + 2 个只含 docstring 的子包 `__init__.py`，后者是引用计数口径
的假阴性）。**没有任何 `UNKNOWN` 被删除或擅自归类。** 读数从 25 变 20 的原因见 §1.2 第 2 条
（本文件正文引用了 5 个 `UNKNOWN` 文件的完整路径）。

### 7.3 `src/blogfeeds` 顶层仍有 5 个模块

不是"纯子包"：`__init__.py`、`__main__.py`、`cli.py`、`cli_fetch.py`、`cli_sources.py` 留在顶层
（入口点 `blogfeeds = "blogfeeds.cli:main"` 与 `python -m blogfeeds` 依赖它们）。
spec 要求的是"按职责分组"，未要求清空顶层。

### 7.4 `Duplicate files = 0/0` 不等于"没有重复实现"

审计只按**内容逐字节相同**判重复。`curl_transport` 与 `async_http` 是两份职责不同的 HTTP client，
内容不同，因此不会出现在 `duplicates` 里；spec 要求它们**保持 2 份**且职责在文档中可区分
（`docs/ARCHITECTURE.md`），本表不度量这一点。

### 7.5 无法测量 / 无法还原的项

1. **Before 侧的本机工作树**已被治理改写，`ls`/`ls -A` 无法复测；表中给的是 `git archive`
   干净检出的等价测量。Before 的本机工作树条目数只能推算（117 tracked + 上述 8 个本地条目 = 125），
   **本文件不把它当实测值使用**。
2. **Before 侧的门禁输出没有原始留存**：`b8988dd:docs/evidence/gate-commands.md` 最后记录的是
   P0 时代的 `118 passed`，与当时的真实规模不符。因此 `Tests passed` 的 Before 用当前 venv 重跑
   `b8988dd` 得到（301，见 §2.1），而不是引用旧记录。
3. **`Unused dependencies` 无 Before 度量**：当时没有这份检查，无法回溯出一个可信的旧值。
4. **需要网络/外部服务的门禁未跑**：`network` 标记的测试、P3 的 E2E 不在本轮范围，本文件不对其声称 PASS。
5. **`docs/superpowers/**`（含计划快照）按冻结策略未追改**，其中的路径描述反映当时布局，属有意保留。

## 8. 复核步骤（不用重跑全部门禁）

```bash
# 1) 计数（离线，秒级）
.venv/bin/python -c "import json;d=json.load(open('docs/evidence/P2/inventory-after.json'));print(d['totals'],d['by_category'])"

# 2) 重算本表所有记录派生行
#    → §1.4 的脚本

# 3) 重跑审计，确认计数可重现（期望 files=256、UNKNOWN=20，与表里的 255/25 差本文件自己，
#    见 1.2 第 2 条；退出码 1 属预期——有 UNKNOWN 就返回 1）
.venv/bin/python scripts/audit_repository.py --json /tmp/inv.json --csv /tmp/inv.csv; echo "exit=$?"

# 4) 历史资产零丢失
#    → §3 的脚本

# 5) 治理守卫
.venv/bin/python -m pytest -q tests/test_legacy_assets.py tests/test_docs_governance.py tests/test_package_layout.py tests/test_audit_repository.py
```
