# P2-A 仓库治理与历史资产安全迁移 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把根目录 98 个博客目录 + 16 个混杂文件收敛为清晰结构，历史数据零丢失，代码按职责子包化，并留下可复核的前后对照证据。

**Architecture:** 用只读审计脚本先产出 inventory（含 sha256），再用 `git mv` 分批迁移：历史数据 → `legacy/`（受版本控制），源码 → `src/blogfeeds/` 子包，文档 → `docs/`（冲突文档进 `docs/archive/`）。每一步后跑全量测试与哈希比对。

**Tech Stack:** Python 3.9+、stdlib `hashlib`/`ast`/`pathlib`、git、pytest、ruff、mypy

**Spec:** `docs/superpowers/specs/2026-12-11-p2-p3-design.md`（决策 D-01、D-02、§7）

---

## 实施记录 / As-built（2026-12-14 回填，**先读这一节再执行任何 Task**）

本计划的正文是**迁移前**写下的意图；P2-A 已交付，实际实现与正文有 6 处有意分歧。
下面逐条给“计划写的 / 实际交付的 / 为什么分歧”，**下文正文已按交付现状改正**（Task 正文的
步骤描述保持原样，只改路径、清单与计数）：

| # | 计划原文 | 实际交付 | 为什么分歧 |
|---|---|---|---|
| 1 | `Interfaces` 承诺 `blogfeeds.acquisition.http` / `acquisition.policy` | `blogfeeds.acquisition.async_http` / `blogfeeds.domain.url_policy` | 命名在迁移时统一：HTTP 客户端文件叫 `async_http.py`（与 `curl_transport.py` 成对）；`UrlPolicy` 属领域规则，放 `domain/` 而不是采集层 |
| 2 | `File Structure` / Task 4 建 `config.py`（包顶层）、`processing/`、`retrieval/`、`exporters/`、`storage/{jobs,backup}.py`、`domain/{identity,quality}.py` | 都**没有**建 | 这些属于 P2-B / P2-C 的范围（`domain/identity.py`、`domain/quality.py`、`processing/` 在 P2-B；`retrieval/`、`storage/jobs.py`、`storage/backup.py`、`exporters/` 在 P2-C）。需求 §1 明列“禁止为目录形式创建大量空文件”、§10 要求“无无意义占位模块”（spec §7 度量表同样是“空/占位模块 = 0”），因此 P2-A 只建**当场有文件**的包；`config.py` 落在 `domain/config.py` |
| 3 | Task 4 `OLD_MODULE_PATTERN` 把 `storage` 当旧模块名禁掉 | 交付版**不**禁 `storage`（它已是新 SQLite 包名），另加 `config` / `errors` 带成员后缀、`db` 可选后缀、路径级守卫 | 文本正则禁 `storage` 会误伤 `blogfeeds.storage.database` 与新包自身；旧平铺 `storage.py` 另由 `test_old_module_paths_do_not_exist_on_disk` 拦住 |
| 4 | Task 5 根目录白名单 = 19 项 | 交付版 = 22 项（含 `config`、`.gitleaks.toml`；另排除 `.coverage`/`htmlcov`/`coverage.xml`/`junit.xml`） | `config/` 是现行唯一权威配置目录；`.gitleaks.toml` 是 CI 密钥扫描配置；四项覆盖率产物已被 gitignore |
| 5 | Global Constraints“迁移前 `300 passed`” | `b8988dd` 提交内实测 **301**；算上 Task 1 新增的 5 个审计测试为 **306** | 300 是写计划时的估值，未实测；两个真实值见 `docs/evidence/P2/repository-governance.md` §1.2 / §2.1 |
| 6 | 全部步骤为 `- [ ]` | 全部 32 个 Step 已 `- [x]` | 6 个 Task 均已交付 |

**交付真相在哪里**（本计划只做导航，数字一律以这些文件为准）：

| 事实 | 权威位置 |
|---|---|
| 交付的子包布局 | `src/blogfeeds/{domain,acquisition,storage,application,runtime,legacy_pipeline}/` + 顶层 `cli.py`/`cli_fetch.py`/`cli_sources.py`/`__main__.py` |
| 布局守卫（旧路径禁词、路径级守卫、入口点） | `tests/test_package_layout.py` |
| 根目录白名单、归档 banner、内链检查 | `tests/test_docs_governance.py` |
| `legacy/` 零丢失与 92 个 crawler 删除证据 | `tests/test_legacy_assets.py`、`docs/evidence/P2/crawler-removal.json` |
| 前后对照的全部计数（Before/After + 口径） | `docs/evidence/P2/repository-governance.md` |
| 真实命令与退出码 | `docs/evidence/gate-commands.md`、`docs/evidence/regression-results.md` |

> **未来执行者的红线**：不要按本计划重建 `processing/`、`retrieval/`、`exporters/`、
> `storage/jobs.py`、`storage/backup.py`、`domain/{identity,quality}.py` 或包顶层 `config.py`。
> 它们是 P2-B / P2-C 的任务产物（见 `docs/superpowers/plans/README.md` 的强制顺序），
> 在本阶段建空包会直接让 `tests/test_package_layout.py` 与 spec §7 的“空/占位模块 = 0”判失败。

---

## Global Constraints

- Python `>=3.9`；目标目录 `py39`；行宽 100；Google Style / PEP 8 / PEP 257。
- 禁止 `git reset --hard`、`git clean -fd`、`git push --force`、删除用户分支。
- 禁止删除：`legacy/` 中任何 `index.md`、`Daily/summary_*.md`、`combined_raw_*.md`、`feeds.opml`。
- `feed.py` 必须继续可执行：`python3 feed.py <args>` 与 `python3 -m blogfeeds <args>` 等价。
- 入口点保持 `blogfeeds = "blogfeeds.cli:main"`。
- 测试数量不得减少：迁移前实测 `301 passed`（`b8988dd` 提交内；若算上 Task 1 新增的 5 个
  审计测试则为 `306`）。两个值都实测于 `docs/evidence/P2/repository-governance.md` §1.2 / §2.1，
  **不要**再写“300”。
- 92 源指纹不得变化：`count=92`，`sha256=c88f7e18ae6570858c709290f1d25ad4b34d64e62c612e1f426b630f60d89e9d`。
- UNKNOWN 类文件不得自动删除。

## Review Focus

- 从任意工作目录运行 `blogfeeds doctor --json`（安装后 `cd /tmp` 也要能跑）——打包遗漏 `config/*.yaml` 会静默失败。
- `legacy/` 中每个被移动文件的 sha256 与迁移前一致（`git mv` 不改内容，但不得误用编辑器改写）。
- 移动后 `grep -rn "from blogfeeds.models\|import blogfeeds.models"` 必须为 0 命中（旧路径无残留）。
- `Daily_Brief/`（若存在）不被误判为普通摘要重复导入。
- `requirements.txt` 与 `pyproject.toml` 冲突时以 pyproject 为权威，不得留下两份依赖声明。

---

## File Structure

```text
legacy/                                  # 新增（tracked）：历史数据，只读
├── MANIFEST.json                        #   迁移前 sha256 清单（209 条 = 现存 117 + 已删 92 个 crawler）
├── feeds.opml                           #   从根目录移入（仍是导出格式样本）
├── index.json
├── index.json.bak-2026-06-19
├── combined_raw_2026-06-19.md
└── sources/<folder>/index.md            #   92 份
    └── sources/<folder>/Daily/summary_*.md

docs/archive/                            # 新增：被取代的历史文档（带 banner）
docs/DEVELOPMENT.md                      # 新增：安装/测试/构建/部署（吸收 USER-GUIDE）
docs/PRD.md ARCHITECTURE.md DATA_MODEL.md SECURITY.md ROADMAP.md AGENT_HANDOFF.md gotchas.md

scripts/audit_repository.py              # 新增：只读 inventory（JSON/CSV）
scripts/setup.sh                         # 从根目录移入

src/blogfeeds/                           # ← 交付态（本阶段只建“当场有文件”的包）
├── __init__.py __main__.py cli.py cli_fetch.py cli_sources.py
├── domain/{__init__,config,models,errors,sources,url_policy}.py
├── acquisition/{__init__,async_http,curl_transport,feedparse,fetcher,normalize,registry,retry,service,state}.py
│   └── fetchers/{__init__,direct,proxy_curl,rsshub,html_parse}.py
├── storage/{__init__,database,repository,raw_store,sqlite_state}.py
│   └── migrations/0001_initial.sql
├── application/{__init__,fetch_service}.py
├── runtime/{__init__,logging}.py
└── legacy_pipeline/{__init__,storage,combined,index,core}.py
```

P2-B / P2-C 才新增的路径（**本阶段不建**，建空包会让 spec §7 “空/占位模块 = 0” 判失败）：
`domain/{identity,quality}.py`、`processing/`、`retrieval/`、`exporters/`、`storage/{jobs,backup}.py`、
`storage/migrations/000{2,3,4,5}_*.sql`。它们各自见 `2026-12-11-p2b-*` / `2026-12-11-p2c-*`。

职责边界：`domain` 不 import 任何项目内模块；`acquisition` 只依赖 `domain` + `runtime`；
`storage` 依赖 `domain`；`application` 依赖以上全部；`cli` 只依赖 `application`。

---

### Task 1: `scripts/audit_repository.py` 产出真实 inventory

**Files:**
- Create: `scripts/audit_repository.py`
- Test: `tests/test_audit_repository.py`

**Interfaces:**
- Produces:
  - `FileRecord` dataclass：`path: str`、`category: str`、`size_bytes: int`、`sha256: str`、`status: str`、`references: int`、`migration_target: str`、`recommended_action: str`、`reason: str`
  - `classify(path: str) -> str`（返回 `SOURCE|FRONTEND|CONFIG|RUNTIME|TEST|EVALUATION|SCRIPT|DOC|DEPLOY|CI|LEGACY_DATA|ROOT_FILE`）
  - `scan(root: Path) -> list[FileRecord]`
  - `find_references(root: Path) -> dict[str, int]`（AST import 名 + 文本出现次数）
  - `build_report(records, refs) -> dict[str, object]`（`totals`、`by_category`、`duplicates`（同 sha256 分组）、`empty_files`、`unknown`）
  - CLI：`python3 scripts/audit_repository.py --json /tmp/inv.json [--csv /tmp/inv.csv]`
  - 退出码：`0` 成功；`1` 存在 `status=UNKNOWN`

- [x] **Step 1: 写失败测试**

```python
def test_scan_classifies_known_paths(tmp_path: Path) -> None:
    (tmp_path / "src/blogfeeds").mkdir(parents=True)
    (tmp_path / "src/blogfeeds/cli.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/gotchas.md").write_text("# g\n", encoding="utf-8")
    records = {r.path: r for r in scan(tmp_path)}
    assert records["src/blogfeeds/cli.py"].category == "SOURCE"
    assert records["docs/gotchas.md"].category == "DOC"


def test_scan_detects_duplicates_and_empty_files(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    report = build_report(scan(tmp_path), {})
    assert [sorted(g) for g in report["duplicates"]] == [["a.py", "b.py"]]
    assert report["empty_files"] == ["empty.py"]
```

- [x] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_audit_repository.py -v`
Expected: FAIL — `ImportError: cannot import name 'scan'`

- [x] **Step 3: 实现**

要点：只用 stdlib；跳过 `.git`、`.venv`、`__pycache__`、`data`、`node_modules`；
`sha256` 分块读；`status` 判定规则 —— 有 import 引用 → `ACTIVE`，位于 `legacy/` → `LEGACY`，
空文件 → `UNUSED`，其余无法判定的 → `UNKNOWN`（**不得**默认 `UNUSED`）。

- [x] **Step 4: 运行确认为绿**

Run: `.venv/bin/python -m pytest tests/test_audit_repository.py -v`
Expected: PASS（2 passed）

- [x] **Step 5: 采集迁移前基线**

```bash
.venv/bin/python scripts/audit_repository.py --json docs/evidence/P2/inventory-before.json --csv docs/evidence/P2/inventory-before.csv
```
Expected: 生成两个文件；`jq '.totals' docs/evidence/P2/inventory-before.json` 给出真实文件数。

- [x] **Step 6: 提交**

```bash
git add scripts/audit_repository.py tests/test_audit_repository.py docs/evidence/P2/inventory-before.*
git commit -m "feat(p2a): 只读仓库 inventory 审计脚本 + 迁移前基线"
```

---

### Task 2: 历史数据迁入 `legacy/`（tracked，零丢失）

**Files:**
- Create: `legacy/MANIFEST.json`
- Move: `feeds.opml`、`index.json`、`index.json.bak-2026-06-19`、`combined_raw_2026-06-19.md`、`{blog}/{index.md,Daily/summary_*.md}` → `legacy/`
- Test: `tests/test_legacy_assets.py`

**Interfaces:**
- Produces: `LEGACY_ROOT = Path("legacy")`、`legacy_manifest(root: Path) -> dict[str, str]`（相对路径 → sha256）
- Consumes: Task 1 的 `inventory-before.json`

- [x] **Step 1: 写失败测试**

```python
def test_all_legacy_summaries_preserved() -> None:
    """92 份 index.md 与全部 summary 必须仍在版本控制下。"""
    manifest = json.loads((LEGACY_ROOT / "MANIFEST.json").read_text(encoding="utf-8"))
    index_md = [p for p in manifest if p.endswith("/index.md")]
    summaries = [p for p in manifest if "/Daily/" in p]
    assert len(index_md) == 92
    assert len(summaries) == 21  # 迁移前实测值；若数据增加需显式更新


def test_legacy_files_are_tracked_and_unmodified() -> None:
    manifest = json.loads((LEGACY_ROOT / "MANIFEST.json").read_text(encoding="utf-8"))
    for rel, digest in manifest.items():
        assert hashlib.sha256((LEGACY_ROOT / rel).read_bytes()).hexdigest() == digest, rel
    tracked = subprocess.run(["git", "ls-files", "legacy"], capture_output=True, text=True, check=True).stdout
    assert len(tracked.splitlines()) >= len(manifest)
```

- [x] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_legacy_assets.py -v`
Expected: FAIL — `FileNotFoundError: legacy/MANIFEST.json`

- [x] **Step 3: 执行迁移（脚本化，可重入）**

写 `scripts/migrate_legacy_assets.py`，流程：读 `index.json`/`config/sources.yaml` 确定 92 个 folder →
`git mv {folder} legacy/sources/{folder}`（逐目录）→ `git mv` 根目录 4 个历史文件 →
生成 `legacy/MANIFEST.json`（对**移动后**的文件重新计算 sha256，并与 inventory-before 中同路径
记录比对，不一致即 `exit 1`）→ 二次执行时检测 `legacy/` 已存在则跳过并报 `no-op`。

```bash
.venv/bin/python scripts/migrate_legacy_assets.py --dry-run   # 先看计划
.venv/bin/python scripts/migrate_legacy_assets.py --write
.venv/bin/python scripts/migrate_legacy_assets.py --write     # 幂等验证：必须输出 no-op
```

- [x] **Step 4: 运行确认为绿**

Run: `.venv/bin/python -m pytest tests/test_legacy_assets.py -v`
Expected: PASS（2 passed）

- [x] **Step 5: 全量回归（此时源码尚未移动，必须仍全绿）**

Run: `.venv/bin/python -m pytest -q && .venv/bin/python feed.py doctor --json`
Expected: `300 passed`（或更多）；doctor `ok=true`

> 若失败，说明有代码在硬编码读取 `{blog}/index.md` 或根目录 `index.json`。
> 用 `grep -rn "index.json\|index.md" src/` 定位并把路径改为 `legacy/` 常量。

- [x] **Step 6: 提交**

```bash
git add -A legacy scripts/migrate_legacy_assets.py tests/test_legacy_assets.py
git commit -m "refactor(p2a): 历史数据迁入 legacy/（git mv + sha256 清单，零丢失）"
```

---

### Task 3: 删除 92 个重复 `crawler.py`（前置证明 → 删除 → 回归）

**Files:**
- Delete: `legacy/sources/*/crawler.py`（92 个）
- Modify: `tests/test_registry_inventory.py`（删除 `test_legacy_crawler_scripts_are_preserved`，
  改为断言 crawler 已不存在——该测试的"保护 92 个 crawler"契约被 P2 需求 §8 明确取代）
- Modify: `tests/test_secrets.py`（移除 `crawler.py` 跳过分支与 `test_legacy_crawlers_have_no_credentials`）
- Test: `tests/test_legacy_assets.py`（追加用例）

**Interfaces:**
- Consumes: `SourceRegistry.all()` 的 92 个 `feed_url`；`audit_repository.find_references()`

- [x] **Step 1: 写失败测试（证明"可安全删除"）**

```python
def test_no_legacy_crawler_remains_and_all_sources_covered() -> None:
    crawlers = sorted(LEGACY_ROOT.glob("sources/*/crawler.py"))
    assert crawlers == [], f"仍有 {len(crawlers)} 个重复 crawler.py"
    registry = SourceRegistry.load()
    assert len(registry.all()) == 92  # 删除前后信源数不变


def test_legacy_crawler_code_is_not_referenced() -> None:
    """生产代码不得引用 legacy crawler。

    只扫 `src/` 与 `feed.py`：`tests/` 里出现的 "crawler" 正是守卫本项删除的断言，
    把它们算作违规会让测试自相矛盾。
    """
    hits = subprocess.run(
        ["grep", "-rn", "--include=*.py", "-e", "crawler", "src/", "feed.py"],
        capture_output=True, text=True, check=False,
    ).stdout
    assert "crawler" not in hits.lower()
```

- [x] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_legacy_assets.py -v`
Expected: FAIL — `仍有 92 个重复 crawler.py`

- [x] **Step 3: 记录删除理由后执行删除**

```bash
# 先落证据：每个 crawler 的 sha256 与所属信源是否在注册表中
.venv/bin/python scripts/migrate_legacy_assets.py --report-crawlers docs/evidence/P2/crawler-removal.json
git rm legacy/sources/*/crawler.py
```

`crawler-removal.json` 必须包含：`total`、`sources_covered_in_registry`（应为 92）、
`referenced_by`（应为空）、`sha256` 列表。

- [x] **Step 4: 运行确认为绿**

Run: `.venv/bin/python -m pytest tests/test_legacy_assets.py -v && .venv/bin/python -m pytest -q`
Expected: PASS；全量测试仍 `300 passed`

- [x] **Step 5: 提交**

```bash
git add -A legacy tests/test_legacy_assets.py docs/evidence/P2/crawler-removal.json
git commit -m "refactor(p2a): 删除 92 个重复 legacy crawler.py（注册表已全覆盖，0 引用）"
```

---

### Task 4: 源码子包化（原子迁移 + import 重写）

**Files:**
- Move（`git mv`）: `src/blogfeeds/{models,errors}.py` → `domain/`；
  `{async_http,url_policy,retry,feedparse,normalize,acquisition,state,fetcher,fetchers/*}` → `acquisition/`；
  `{db/*}` → `storage/`；`{storage,combined,index}.py` → `legacy_pipeline/`；
  `{sources}.py` → `domain/sources.py`；`{log}.py` → `runtime/logging.py`；
  `{ingest}.py` → `application/fetch_service.py`（改名同时抽出 service）
- Create: `src/blogfeeds/{domain,acquisition,storage,application,runtime,legacy_pipeline}/__init__.py`
  （交付态：**只这 6 个**；`processing/`、`retrieval/`、`exporters/` 归 P2-B/P2-C，
  `acquisition/fetchers/` 包迁前已存在、随迁移动沿用原 `__init__.py`）
- Test: `tests/test_package_layout.py`

**Interfaces:**
- Produces（后续任务依赖的稳定路径）:
  - `blogfeeds.domain.models`：`FetchStatus`、`FetchResult`、`FeedEntry`、`Settings` 相关冻结类型
  - `blogfeeds.domain.errors`：`exit_code_for`、异常层次
  - `blogfeeds.domain.sources`：`FeedSource`、`SourceRegistry`
  - `blogfeeds.acquisition.service`：`AcquisitionService`、`AcquisitionPolicy`、`AcquisitionReport`
  - `blogfeeds.acquisition.async_http`：`AsyncHttpClient`（交付路径；计划初稿写的 `acquisition.http` 不存在）
  - `blogfeeds.domain.url_policy`：`UrlPolicy`（交付路径；计划初稿写的 `acquisition.policy` 不存在）
  - `blogfeeds.domain.config`：`Settings`（交付路径；包顶层 `config.py` 不存在）
  - `blogfeeds.storage.database`：`Database`、`DEFAULT_DB_RELPATH`
  - `blogfeeds.storage.repository`：`Repository`
  - `blogfeeds.application.fetch_service`：`IngestionRunner`
  - `blogfeeds.runtime.logging`：`get_logger`、`configure_logging`
- 兼容性：**不保留** 旧路径 re-export（spec D-02）

- [x] **Step 1: 写失败测试**

```python
#: 迁移后**不再存在**的旧模块路径（交付版，与 `tests/test_package_layout.py` 一致）。
#: 必须用 `(?![.\w])` 收尾：新路径 `blogfeeds.storage.database` 以旧名 `blogfeeds.storage` 为前缀。
#: 两处刻意不再列入：
#:   * `storage` —— 它现在是新的 SQLite 包名（其 `__init__` 重导出 Database/Repository），
#:     旧平铺 `storage.py` 由**路径级**守卫 `test_old_module_paths_do_not_exist_on_disk` 拦住；
#:   * `db` 包名 —— 与 DEFAULT_DB_RELPATH 的 SQLite 文件名同形，只在字面量位置放行。
OLD_MODULE_PATTERN = re.compile(
    r"blogfeeds\.(?:models|feedparse|async_http|url_policy|retry|ingest|state|"
    r"combined|index|log|core|registry|fetcher|sources|db(?:\.[a-z_]+)?|"
    r"fetchers\.[a-z_]+|(?:config|errors)(?:\.[A-Za-z_]\w*)*)(?![.\w])"
)

def test_new_package_layout_importable() -> None:
    import blogfeeds.acquisition.service  # noqa: F401
    import blogfeeds.application.fetch_service  # noqa: F401
    import blogfeeds.domain.models  # noqa: F401
    import blogfeeds.domain.sources  # noqa: F401
    import blogfeeds.storage.repository  # noqa: F401


def test_no_legacy_import_paths_remain() -> None:
    """迁移后不得再出现旧模块路径（用正则收尾，避免误伤以旧名为前缀的新路径）。"""
    violations = []
    for py in list(Path("src").rglob("*.py")) + list(Path("tests").rglob("*.py")) + [Path("feed.py")]:
        for m in OLD_MODULE_PATTERN.finditer(py.read_text(encoding="utf-8")):
            violations.append(f"{py}: {m.group(0)}")
    assert violations == [], violations


def test_cli_entry_points_work() -> None:
    for cmd in ([sys.executable, "feed.py", "--version"],
                [sys.executable, "-m", "blogfeeds", "--version"]):
        assert subprocess.run(cmd, capture_output=True, check=False).returncode == 0
```

- [x] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_package_layout.py -v`
Expected: FAIL — `ModuleNotFoundError: blogfeeds.acquisition`

- [x] **Step 3: 迁移**

顺序（每步后 `python -c "import blogfeeds"` 保持可导入）：

1. `git mv` + 建 `__init__.py`（含一行 docstring，不用空文件）；
2. 用 `scripts/rewrite_imports.py`（一次性脚本，`--dry-run` 先看）批量替换
   `from blogfeeds.X import` → 新路径；**按最长前缀优先**替换，避免 `blogfeeds.storage` 与
   `blogfeeds.storage.database` 冲突；
3. 修 `pyproject.toml`：`[tool.ruff] src`、`[tool.mypy]` 路径、`[tool.hatch.build.targets.wheel] packages`；
4. `feed.py` 的 import 同步。

- [x] **Step 4: 运行确认为绿**

Run: `.venv/bin/python -m pytest -q && .venv/bin/ruff check . && .venv/bin/mypy`
Expected: 全绿；测试数与迁移前相同

- [x] **Step 5: 验证"从任意目录可运行"**

```bash
.venv/bin/python -m pip install -e . >/dev/null
cd /tmp && /Users/x/Desktop/codes/BlogFeeds-Ecosystem/.venv/bin/blogfeeds doctor --json | head -3
```
Expected: `{"ok": true, ...}`（若报找不到 `config/sources.yaml` → 打包/路径解析遗漏，必须修）

- [x] **Step 6: 提交**

```bash
git add -A
git commit -m "refactor(p2a): 源码子包化（domain/acquisition/storage/application/...），无兼容 shim"
```

---

### Task 5: 文档收敛 + 根目录清理

**Files:**
- Create: `docs/archive/{AI_ERA_TOOLCHAIN,ARCHITECTURE_DESIGN,BlogFeeds-系统分析报告,RSS_CRAWLER_SCHEMA,USER-GUIDE,开发记录_2026-06-19}.md`（带 banner）
- Create: `docs/DEVELOPMENT.md`
- Rename: `docs/SECURITY_MODEL.md` → `docs/SECURITY.md`（`git mv`），并同步**当前有效文档**中的
  全部引用（README、gotchas、AGENT_HANDOFF、adr/*、spec、plans）；历史文档不追改（见链接测试的范围注释）
- Move: `setup.sh` → `scripts/setup.sh`；`requirements.txt` 删除（pyproject 为权威）
- Modify: `README.md`、`docs/ROADMAP.md`、`docs/AGENT_HANDOFF.md`、`docs/ARCHITECTURE.md`、
  `docs/DATA_MODEL.md`、`docs/gotchas.md`、`pyproject.toml`（删除已失效的 `**/crawler.py`
  lint/mypy 排除与其注释——92 个 crawler 已在 Task 3 删除）
- Test: `tests/test_docs_governance.py`

> 覆盖范围由 Task 3 审查补齐：`docs/ARCHITECTURE.md:170` 与 `docs/AGENT_HANDOFF.md:83` 里的
> **规范性禁令**（"不得删除 92 个 crawler.py"）在 Task 3 之后已与事实相反，必须改写，
> 否则文档仍教下一个人违反当前仓库状态。

- [x] **Step 1: 写失败测试**

```python
def test_root_directory_is_clean() -> None:
    # 交付版白名单（含 config/ 与 .gitleaks.toml；AGENTS.md/CHANGELOG.md/LICENSE/web/
    # evaluation/deploy 是后续阶段已登记的位置）。权威版本见 tests/test_docs_governance.py。
    allowed = {
        "README.md", "AGENTS.md", "CHANGELOG.md", "pyproject.toml", "uv.lock",
        ".env.example", ".gitignore", ".gitleaks.toml", "feed.py", "LICENSE", "docs",
        "src", "web", "data", "tests", "evaluation", "scripts", "deploy", ".github",
        "legacy", "config",
    }
    entries = {p.name for p in Path(".").iterdir()}
    # 白名单只允许"项目结构"，不允许任何遗留数据文件或运行期产物
    unexpected = entries - allowed - {
        ".git", ".venv", ".pytest_cache", ".ruff_cache", ".mypy_cache",
        "__pycache__", ".DS_Store", ".superpowers",
        # 已被 .gitignore 排除的覆盖率/测试报告产物
        ".coverage", "htmlcov", "coverage.xml", "junit.xml",
    }
    assert unexpected == set(), f"根目录存在未归类条目: {sorted(unexpected)}"


def test_archived_docs_have_supersede_banner() -> None:
    for md in Path("docs/archive").glob("*.md"):
        head = md.read_text(encoding="utf-8")[:600]
        assert "Historical only" in head, md
        assert "Superseded by" in head, md


FROZEN_DOC_DIRS = ("docs/archive", "docs/evidence", "docs/pr", "docs/phases", "docs/superpowers")

def test_no_broken_internal_markdown_links() -> None:
    """只检查**当前有效**文档的链接。

    `docs/archive|evidence|pr|phases|superpowers` 是历史记录与计划快照，
    描述的是当时的目录状态，改名后不追改（追改会伪造历史）。
    """
    broken = []
    for md in Path("docs").rglob("*.md"):
        if any(str(md).startswith(d) for d in FROZEN_DOC_DIRS):
            continue
        for target in re.findall(r"\]\((?!https?://|#)([^)#]+)", md.read_text(encoding="utf-8")):
            if not (md.parent / target).exists():
                broken.append(f"{md} -> {target}")
    assert broken == [], broken
```

- [x] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_docs_governance.py -v`
Expected: FAIL（根目录存在 `AI_ERA_TOOLCHAIN.md` 等）

- [x] **Step 3: 执行收敛**

每个归档文档头部加：

```markdown
> **Historical only** — 不再作为当前实现规格。
> Original date: <date>。
> Superseded by: [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)（或对应权威文档）。
```

`docs/DEVELOPMENT.md` 必须包含：安装（`uv sync --locked`）、测试、`feed.py` 用法、
`blogfeeds serve`（P3 后）、数据目录说明、故障排查。

- [x] **Step 4: 运行确认为绿**

Run: `.venv/bin/python -m pytest tests/test_docs_governance.py -v`
Expected: PASS（3 passed）

- [x] **Step 5: 提交**

```bash
git add -A
git commit -m "docs(p2a): 文档收敛（权威 10 份 + archive banner），根目录清理，删除 requirements.txt"
```

---

### Task 6: 治理前后对照证据

**Files:**
- Create: `docs/evidence/P2/repository-governance.md`、`inventory-after.json/.csv`
- Test: 无新增（复用 Task 1/2/5 测试）

**Interfaces:**
- Consumes: `scripts/audit_repository.py`（Task 1）、`legacy/MANIFEST.json`（Task 2）

- [x] **Step 1: 采集迁移后 inventory**

```bash
.venv/bin/python scripts/audit_repository.py --json docs/evidence/P2/inventory-after.json --csv docs/evidence/P2/inventory-after.csv
```

- [x] **Step 2: 生成对照表**

`docs/evidence/P2/repository-governance.md` 必须含表格：`Total tracked files`、`Root entries`、
`Python files`、`Markdown docs`、`Legacy crawlers`、`Duplicate files`、`Empty files`、
`Tracked runtime artifacts`、`Broken markdown links`、`Unused dependencies`、`Tests passed`
—— 每行都有 Before / After / 证据命令。

- [x] **Step 3: 全量门禁**

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python -m pytest -q
.venv/bin/python scripts/reproduce_p0.py
.venv/bin/python scripts/mutation_check.py
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1
```
Expected: 全部 exit 0；测试数 ≥ 300

- [x] **Step 4: 提交**

```bash
git add -A docs/evidence/P2
git commit -m "docs(p2a): 仓库治理前后对照证据"
```
