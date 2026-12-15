# ARCHITECTURE

> Phase 0 定稿，P1 增补采集引擎，**P2-A 更新为子包布局**。
> 本文档取代已归档的 [`docs/archive/ARCHITECTURE_DESIGN.md`](archive/ARCHITECTURE_DESIGN.md)
> 与 [`docs/archive/RSS_CRAWLER_SCHEMA.md`](archive/RSS_CRAWLER_SCHEMA.md) 中关于运行期的描述。

## 1. 包结构（现状）

```text
src/blogfeeds/
├── cli.py cli_fetch.py cli_sources.py   入口与参数/退出码协议层（薄）
├── domain/        models errors config sources url_policy     契约：无 I/O、模块级无项目内 import（例外见 §2）
├── acquisition/   service async_http retry feedparse normalize
│                  fetcher fetchers/* state registry          采集引擎
├── storage/       database repository raw_store sqlite_state
│                  migrations/*.sql                            SQLite 持久化
├── application/   fetch_service                              采集 + 入库编排（IngestionRunner）
├── runtime/       logging                                    结构化日志
└── legacy_pipeline/ core storage combined index              旧 Markdown 产物流水线
```

`feed.py` 是兼容入口（`sys.path` 注入 + 转调 `blogfeeds.cli:main`）；
`python3 feed.py …`、`python3 -m blogfeeds …`、安装后的 `blogfeeds …` 三者等价。

## 1b. 两条路径

**P1 主路径（`blogfeeds fetch`）**

```text
cli_fetch
  └─ IngestionRunner         application/fetch_service.py
       ├─ SourceRegistry     domain/sources.py（config/sources.yaml 是唯一权威配置）
       ├─ AcquisitionService acquisition/service.py（并发/预算/重试/唯一判定）
       │    ├─ AsyncHttpClient  acquisition/async_http.py（单 session、逐跳 URL 策略）
       │    ├─ UrlPolicy        domain/url_policy.py（SSRF 防线）
       │    ├─ RetryPolicy      acquisition/retry.py
       │    ├─ feedparse        acquisition/feedparse.py（状态唯一来源）
       │    ├─ normalize        acquisition/normalize.py（ArticleCandidate）
       │    └─ StateStore       acquisition/state.py + storage/sqlite_state.py
       └─ Repository         storage/repository.py（运行/尝试/文章版本，单写者事务）
            └─ RawObjectStore  storage/raw_store.py（data/raw 内容寻址）
```

**legacy 路径（`feed.py --date …` / `--build-raw`）**

```text
CLI (feed.py) ──► legacy_pipeline/core.py  编排：单 session、逐源串行
                     ├─ acquisition/registry.py      index.md 扫描（历史资产）
                     ├─ acquisition/fetcher.py       链路装配 / 唯一"响应→结果"翻译
                     ├─ acquisition/fetchers/*       direct / proxy_curl（rsshub、html_parse 占位）
                     ├─ acquisition/feedparse.py     唯一的"是否合法 Feed"判定
                     ├─ acquisition/curl_transport.py 唯一的 curl 传输实现
                     └─ legacy_pipeline/{combined,index,storage}.py  派生产物 → data/exports/（原子写、可复现）
```

详细行为规范见 [`ACQUISITION_SPEC.md`](ACQUISITION_SPEC.md)；决策见
[`adr/ADR-002`](adr/ADR-002-async-http-client.md)、[`adr/ADR-003`](adr/ADR-003-sqlite-persistence.md)。

## 2. 分层与依赖方向

| 层 | 包 / 模块 | 允许依赖 |
|----|-----------|----------|
| 契约 | `domain/models`, `domain/errors` | 无（不含 I/O，不 import 项目内其他模块） |
| 领域值 | `domain/config`, `domain/sources`, `domain/url_policy` | 契约 + 标准库 |
| 基础设施 | `runtime/logging`, `storage/*` | 契约 + `acquisition` 的数据载体（见下方例外 2） |
| 采集 | `acquisition/*` | 契约 + 基础设施 |
| 编排 | `application/*`, `legacy_pipeline/*` | 以上全部 |
| 入口 | `cli*.py`, `feed.py`, `__main__.py` | 全部 |

**依赖只能向下**，`__init__.py` 只做重导出，不放实现。这个规则有**两处已记录在案的例外**，
它们都是 P2-A 遗留的过渡态，不是可以照抄的先例：

1. **`domain/sources.py::migrate_from_legacy` 在函数体内 import `acquisition.registry`**
   （`sources.py:427-428`）。该函数把历史资产（`feeds.opml` + `{folder}/index.md`）翻译成
   `FeedSource` 列表，而扫描 `index.md` / 解析 OPML 的唯一实现恰好住在
   `acquisition/registry.py`。这里是**函数内 import**，所以 `domain` 的模块级导入图仍然是干净的，
   只有调用这条历史迁移路径时才会建立 `domain → acquisition` 边。P2-B 把 legacy Markdown
   路径退休后，这个函数连同该 import 一起删除；在此之前不要以它为依据在 `domain/` 里新增
   模块级反向依赖。
2. **`storage/sqlite_state.py` 与 `storage/repository.py` 反向 import `acquisition`**
   （`sqlite_state.py:7` 取 `SourceState`，`repository.py:31` 取 `ArticleCandidate`）。
   这两处是**已接受的倒置**：`SourceState` / `ArticleCandidate` 是采集侧的纯数据载体，SQLite
   需要把它们落库/取出，而把它们挪到 `domain/` 只是搬文件、不改行为（这两个 dataclass 目前
   仍随采集语义演进）。P2-B 会把它们提升为 `domain/` 的持久化无关契约，届时
   `storage → acquisition` 边自然消失；在那之前，`storage` 依赖 `acquisition` 的**仅限这两个
   数据类**，不得引入 `service`/`fetcher` 等功能模块。

## 3. 关键设计决策

### D-1 fetcher 接口是 async
* **问题**：旧接口 `def fetch(url) -> FetchResult` 是同步的，但实现要用 aiohttp；
  `DirectFetcher.__init__` 还要一个 `ClientSession`，而 `ClientSession` 在 aiohttp≥3.9
  不能脱离事件循环构造 → 链路装配必崩（P0 D1/D2）。
* **决策**：`async def fetch()`；`legacy_pipeline/core.py:run_async` 用 `async with ClientSession()`
  创建**唯一** session 并保证关闭；同步脚本经 `core.run()`（`asyncio.run`）进入。
* **代价**：需要 async 测试辅助（本项目用 `asyncio.run` 而非 pytest-asyncio，减少依赖）。

### D-2 判定集中在 `feedparse`
* **问题**：每个 fetcher 各自用 `len(content) > 200` 猜成功 → 无法区分
  HTML 错误页 / 截断 XML / 合法空 Feed（P0 D5/D6/D7）。
* **决策**：`acquisition/feedparse.py:classify()` 是唯一判定入口，返回 `FetchStatus`；
  `acquisition/fetcher.py:evaluate_response()` 是唯一"响应 → 结果"翻译函数，所有 fetcher 共用。
* **保证**：`tests/test_curl_transport.py::test_direct_and_curl_agree_on_status`
  强制两种传输层对同一内容给出**相同**状态，防止判定逻辑再次分叉。

### D-3 curl 必须回报 HTTP 状态码
* **问题**：`curl -s` 对 404 退出码为 0 → 错误页被当成功（D6）。
* **决策**：`acquisition/curl_transport.py` 统一使用
  `-o - --write-out <marker>%{http_code}`，从 stdout 尾部拆出状态码。

### D-4 配置是强类型且不可变
* `domain/config.py:Settings.from_env()` 校验一切并给出 `ConfigError`（退出码 3）；
  凭据用 `Secret` 包装，`str/repr/format` 恒为 `***`。
* **系统不需要任何凭据**（P0.5 起 ClashX 集成整体移除，见 ADR-001）。
  未实现的 fetcher 通过 `is_available()` 返回 `False` 被跳过，而不是"永远失败"。

### D-5 日期是一等公民
* 旧实现有模块级 `TODAY = datetime.now(...)`，在**导入时**求值并被用作默认参数，
  导致 `--date` 对 summary 完全无效（D3）。
* 现在 `run_date` 由 CLI 解析后显式贯穿 `core → storage → combined → index`，
  模块中不存在任何"导入时求值的时间常量"。

### D-6 派生产物必须可复现
* 原子写（临时文件 + `os.replace`）。
* 产物落 `data/exports/`（gitignored），不再往仓库根写文件。
* 空数据不覆盖历史（`combined`/`index` 都会跳过并 WARNING）。
* `--deterministic` 让 `generated_at` 固定为 `{run_date}T00:00:00+08:00`，
  使 `index.json` 可做字节级回归（D9）。

### D-7 legacy 路径逐源串行
* 为确定性（`RunReport.outcomes` 顺序 == 目录名顺序）刻意串行。
* 并发是**另一条路径**（`application/fetch_service.py` + `acquisition/service.py`）
  的职责，见 ADR-002 与 `docs/ACQUISITION_SPEC.md`。

## 4. legacy 一次运行的时序

```text
cli.main
 └─ 解析参数（argparse，未知参数 → CliUsageError → exit 2）
 └─ resolve_run_date(--date)（非法 → exit 2）
 └─ validate_chain_names(--chain)（未知 → exit 2）   ← 均在写入之前
 └─ Settings.from_env()（非法环境变量 → exit 3）
 └─ configure_logging(level, format)（stderr）
 └─ asyncio.run(legacy_pipeline.core.run_async(...))
     ├─ registry.all_sources(base_dir)                 # 排序 → 确定性
     ├─ async with ClientSession(...) as session:       # 唯一 session
     │   ├─ build_chain(settings, session)              # 不可用的 fetcher 被跳过
     │   └─ for source: _process_source()
     │        ├─ for fetcher: result = await fetcher.fetch(url)
     │        ├─ if result.is_success: break
     │        ├─ 失败 → SourceOutcome(FAILED, detail="<status>:<detail>")
     │        └─ 成功 → atomic_write(data/exports/<folder>/Daily/summary_{run_date}.md)
     ├─ combined.build(settings, run_date)              # 无 summary 则跳过
     └─ index.build(settings, run_date)                 # 无任何历史 summary 则跳过
 └─ errors.exit_code_for(report) → 进程退出码
```

## 5. 扩展点

### 新增 fetcher
```python
from blogfeeds.acquisition.fetcher import BaseFetcher, evaluate_response, register_fetcher
from blogfeeds.domain.models import FetchResult

@register_fetcher("my_fetcher")
class MyFetcher(BaseFetcher):
    """一句话描述（会出现在 --list-fetchers）。"""

    @classmethod
    def is_available(cls, settings) -> bool:
        return True          # False = 未配置，链路会跳过而不是算失败

    async def fetch(self, url: str) -> FetchResult:
        body, http_status = await my_transport(url)
        # 判定一律交给 evaluate_response，不要自己写"成功/失败"逻辑
        return evaluate_response(self.fetcher_name, url, body, http_status, self.settings)
```
然后在 `src/blogfeeds/acquisition/fetchers/__init__.py` 导入以触发注册。

### 新增信源
1. 在 `config/sources.yaml` 里加一条（`name` / `feed_url` / `folder` 等字段，见
   [`DATA_MODEL.md`](DATA_MODEL.md) §1）。它是**唯一权威配置**，运行期只读它。
2. 需要交换格式（OPML）时导出到任意路径：`python3 feed.py sources export-opml --out <path>`。
   `legacy/` 是只读历史资产（完整性由 `legacy/MANIFEST.json` + `tests/test_legacy_assets.py`
   的 sha256 守住），没有任何步骤会写入它。
3. 校验：`python3 feed.py sources validate --json`。
4. 如果要加**新信源**（而不只是改现有条目），必须同步 `tests/test_registry_inventory.py` 里的
   信源数（`EXPECTED_SOURCE_COUNT`）与指纹（`EXPECTED_SOURCES_DIGEST`）——只改数不改指纹会被
   `test_source_digest_is_unchanged` 报出。

## 6. 与历史资产的关系

| 历史资产 | 现状 |
|----------|------|
| `{blog}/crawler.py` × 92 | **已删除**（P2-A）：每个都是同一逻辑的重复实现，注册表已覆盖全部 92 源、0 引用。删除证明见 `docs/evidence/P2/crawler-removal.json`。 |
| `{blog}/index.md` × 92、`Daily/summary_*.md`、`feeds.opml`、`index.json`、`combined_raw_*.md` | 仍在版本控制下，但**位置是 `legacy/`**（`legacy/sources/<folder>/…`），只读、不参与 lint、不被运行期读取。完整性由 `legacy/MANIFEST.json` + `tests/test_legacy_assets.py` 的 sha256 比对守住。 |
| 根目录 `{blog}/` 布局 | 已不存在。运行期数据在 `data/`（gitignored），历史数据在 `legacy/`。 |
| `feed.py` | 保留为兼容入口，内部转调 `blogfeeds.cli`。 |
| `requirements.txt` | **已删除**（P2-A）；依赖唯一权威是 `pyproject.toml` + `uv.lock`。 |
| 根目录 `ARCHITECTURE_DESIGN.md` / `RSS_CRAWLER_SCHEMA.md` / `开发记录_2026-06-19.md` / `USER-GUIDE.md` / `BlogFeeds-系统分析报告.md` / `AI_ERA_TOOLCHAIN.md` | 已移入 `docs/archive/`（带"已取代"banner），运行期描述以本文档为准。 |

## 7. P3–P5 目标架构（规划）

[产品规格](OPPORTUNITY_ENGINE_SPEC.md) 定义三类领域实体。P2-C/G2 前置，继续模块化单体、单写者。

acquisition → processing → immutable snapshots / FTS / jobs → intelligence（provider/prompts/triage/evidence/budget）→ application（opportunity/asset/pattern services）→ CLI / FastAPI / React。

按需新增 domain/{opportunity,asset,pattern}.py、storage/{opportunities,assets,patterns}.py、intelligence/{opportunity,asset,pattern}.py 及对应 application 用例；不预建空包。domain 纯规则；intelligence 纯分析、provider 模型协议；application 唯一编排，CLI/API 只做协议转换。任务业务提交及最终 job 状态同事务验证租约 fencing。P4 由 acquisition/application 受限任务读取外部资料，模型只输出候选及建议；不得直接执行工具。沿用 UrlPolicy/DNS pinning，可信模型凭据与外部网络隔离。P3-D API/UI 同源，Opportunity 首页，Assets/Patterns 同级；原 Reader/Brief/Jobs/Sources 保留。见 [实施计划](superpowers/plans/2026-12-15-p3-p5-opportunity-engine.md)。
