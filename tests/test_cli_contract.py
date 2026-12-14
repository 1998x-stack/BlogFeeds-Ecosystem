"""CLI 契约回归测试：退出码、参数校验、"参数错误不得改动数据"。

覆盖 P0 缺陷 D4（无效 CLI 参数未报错）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from blogfeeds.domain import errors
from conftest import exports_dir, run_cli

pytestmark = pytest.mark.usefixtures("mini_repo")


def test_help_exits_zero(mini_repo: Path) -> None:
    result = run_cli(["--help"], mini_repo)
    assert result.returncode == errors.EXIT_OK, result.stderr
    assert "usage" in result.stdout.lower()
    # --help 必须对外公布退出码语义
    assert "退出码" in result.stdout


def test_version_exits_zero(mini_repo: Path) -> None:
    result = run_cli(["--version"], mini_repo)
    assert result.returncode == errors.EXIT_OK
    assert result.stdout.startswith("blogfeeds ")


def test_list_fetchers_exits_zero_and_lists_chain_order(mini_repo: Path) -> None:
    result = run_cli(["--list-fetchers"], mini_repo)
    assert result.returncode == errors.EXIT_OK, result.stderr
    for name in ("direct", "proxy_curl", "rsshub", "html_parse"):
        assert name in result.stdout


def test_list_sources_exits_zero(mini_repo: Path) -> None:
    result = run_cli(["--list-sources"], mini_repo)
    assert result.returncode == errors.EXIT_OK, result.stderr
    assert "Total sources: 2" in result.stdout
    assert "fixture-a.com" in result.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["--bogus-flag"],
        ["--date"],  # 缺少取值
        ["--date", "not-a-date"],
        ["--date", "2026-02-30"],  # 形似合法但不存在
        ["--chain", "nosuch"],
        ["--chain", ""],
        ["--log-format", "yaml"],
        ["positional-junk"],
    ],
)
def test_invalid_arguments_exit_usage_error(mini_repo: Path, args: list) -> None:
    result = run_cli(args, mini_repo)
    assert result.returncode == errors.EXIT_USAGE, (
        "参数 %r 应返回退出码 2，实际 %d\nstdout=%s\nstderr=%s"
        % (args, result.returncode, result.stdout, result.stderr)
    )


def test_invalid_arguments_do_not_touch_artifacts(mini_repo: Path) -> None:
    """D4 核心不变量：参数错误绝不能改写 index.json / combined_raw。"""
    # 先直接铺一份产物作为基线（不依赖抓取路径，聚焦"参数校验"这一条不变量）
    daily = exports_dir(mini_repo) / "fixture-a.com" / "Daily"
    daily.mkdir(parents=True, exist_ok=True)
    (daily / "summary_2026-06-19.md").write_text(
        "# fixture-a.com Daily Summary - 2026-06-19\n\n- [a](https://x/1)\n", encoding="utf-8"
    )
    first = run_cli(["--build-raw", "--date", "2026-06-19", "--deterministic"], mini_repo)
    assert first.returncode == errors.EXIT_OK, first.stderr
    index_path = exports_dir(mini_repo) / "index.json"
    combined_path = exports_dir(mini_repo) / "combined_raw_2026-06-19.md"
    before = (index_path.read_bytes(), combined_path.read_bytes())

    for bad in (["--chain", "nosuch"], ["--bogus-flag"], ["--date", "nope"]):
        result = run_cli(bad, mini_repo)
        assert result.returncode == errors.EXIT_USAGE
        assert (index_path.read_bytes(), combined_path.read_bytes()) == before, (
            "无效参数 %r 改动了产物文件" % (bad,)
        )


def test_bad_log_level_env_exits_config_error(mini_repo: Path) -> None:
    result = run_cli(["--list-sources"], mini_repo, extra_env={"BLOG_FEEDS_LOG_LEVEL": "LOUD"})
    assert result.returncode == errors.EXIT_CONFIG, result.stderr
    assert "BLOG_FEEDS_LOG_LEVEL" in result.stderr


def test_missing_base_dir_exits_config_error(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    result = run_cli(["--list-sources"], missing)
    assert result.returncode == errors.EXIT_CONFIG, result.stderr


def test_crawl_writes_summary_combined_and_index(mini_repo: Path) -> None:
    result = run_cli(
        ["--date", "2026-06-19", "--chain", "direct", "--allow-private-networks"], mini_repo
    )
    assert result.returncode == errors.EXIT_OK, result.stdout + result.stderr
    exports = exports_dir(mini_repo)
    summary = exports / "fixture-a.com" / "Daily" / "summary_2026-06-19.md"
    assert summary.is_file()
    assert "Entry One" in summary.read_text(encoding="utf-8")
    assert (exports / "combined_raw_2026-06-19.md").is_file()
    assert (exports / "index.json").is_file()


def test_full_run_creates_no_artifacts_at_data_root(mini_repo: Path) -> None:
    """P2 要求 §6：一次完整跑批只在数据根目录新增 gitignored 的 ``data/``。"""
    before = {path.name for path in mini_repo.iterdir()}
    result = run_cli(
        ["--date", "2026-06-19", "--chain", "direct", "--allow-private-networks"], mini_repo
    )
    assert result.returncode == errors.EXIT_OK, result.stdout + result.stderr
    after = {path.name for path in mini_repo.iterdir()}
    assert after - before == {"data"}, "数据根目录出现了生成产物: %s" % sorted(after - before)


def test_json_log_format_is_machine_readable(mini_repo: Path) -> None:
    result = run_cli(["--list-sources", "--log-format", "json"], mini_repo)
    assert result.returncode == errors.EXIT_OK
    log_lines = [line for line in result.stderr.splitlines() if line.strip().startswith("{")]
    assert log_lines, "json 日志格式下 stderr 应包含 JSON 行"
    payload = json.loads(log_lines[-1])
    assert payload["event"] == "cli.list_sources"
    assert payload["total"] == 2


# ── --build-raw：干净检出下必须能重建，空转必须非零退出（F1）───────────────
#: ``--build-raw`` 在干净检出里要重建的那一天（``legacy/`` 归档里有它的 summary）
ARCHIVED_RUN_DATE = "2026-06-19"


def _write_archived_summary(legacy_sources: Path, folder: str, body: str) -> None:
    """在 ``legacy/sources/{folder}/`` 下铺一份信源目录 + 当日 summary。"""
    source = legacy_sources / folder
    daily = source / "Daily"
    daily.mkdir(parents=True)
    (source / "index.md").write_text(
        "# %s\n\n- **RSS URL**: https://%s/feed\n" % (folder, folder), encoding="utf-8"
    )
    (daily / ("summary_%s.md" % ARCHIVED_RUN_DATE)).write_text(
        "# %s Daily Summary - %s\n\n%s" % (folder, ARCHIVED_RUN_DATE, body), encoding="utf-8"
    )


def test_build_raw_falls_back_to_legacy_sources(tmp_path: Path) -> None:
    """只有 ``legacy/sources/`` 的数据根（= 干净检出）也必须能重建出两个产物。"""
    base = tmp_path / "archive-only"
    _write_archived_summary(
        base / "legacy" / "sources", "fixture-legacy.com", "- [e](https://x/1)\n"
    )
    assert not exports_dir(base).exists()  # 前提：运行时布局还不存在

    result = run_cli(["--build-raw", "--date", ARCHIVED_RUN_DATE, "--deterministic"], base)
    assert result.returncode == errors.EXIT_OK, result.stdout + result.stderr

    combined = exports_dir(base) / ("combined_raw_%s.md" % ARCHIVED_RUN_DATE)
    index_path = exports_dir(base) / "index.json"
    assert combined.is_file()
    assert "fixture-legacy.com" in combined.read_text(encoding="utf-8")
    assert index_path.is_file()
    assert json.loads(index_path.read_text(encoding="utf-8"))["metadata"]["total_blogs"] == 1


def _exports_snapshot(base: Path) -> dict:
    """``data/exports`` 下全部文件的相对路径 → 字节（用于逐字节比对两次构建）。"""
    root = exports_dir(base)
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_build_raw_prefers_exports_dir_over_legacy_sources(tmp_path: Path) -> None:
    """``data/exports`` 存在时必须以它为准（那是运行时布局，产物就写在那里）。"""
    base = tmp_path / "both-layouts"
    _write_archived_summary(
        base / "legacy" / "sources", "fixture-archived.com", "- [old](https://x/0)\n"
    )
    _write_archived_summary(exports_dir(base), "fixture-runtime.com", "- [new](https://x/1)\n")

    result = run_cli(["--build-raw", "--date", ARCHIVED_RUN_DATE, "--deterministic"], base)
    assert result.returncode == errors.EXIT_OK, result.stdout + result.stderr

    combined = (exports_dir(base) / ("combined_raw_%s.md" % ARCHIVED_RUN_DATE)).read_text(
        encoding="utf-8"
    )
    assert "fixture-runtime.com" in combined
    assert "fixture-archived.com" not in combined
    document = json.loads((exports_dir(base) / "index.json").read_text(encoding="utf-8"))
    assert list(document["blogs"]) == ["fixture-runtime.com"]


def test_build_raw_is_repeatable_in_the_same_tree(tmp_path: Path) -> None:
    """同一棵树里连跑两次 ``--build-raw`` 都必须成功，且产物逐字节相同。

    第一次运行会**创建** ``data/exports``，但里面只有 ``index.json`` 与
    ``combined_raw_*.md``，没有任何 ``{folder}/Daily/summary_*.md``。若扫描根按
    "``data/exports`` 是否存在"来选，第二次就会选中这个空目录、两个 builder 全部跳过、
    退出码 3 —— 一条文档里写着能跑的命令第二次就失败。按内容选根（见
    :func:`blogfeeds.domain.config.has_daily_summaries`）则第二次仍退回 ``legacy/sources``，
    结果与第一次逐字节一致。
    """
    base = tmp_path / "archive-only-twice"
    _write_archived_summary(
        base / "legacy" / "sources", "fixture-legacy.com", "- [e](https://x/1)\n"
    )
    args = ["--build-raw", "--date", ARCHIVED_RUN_DATE, "--deterministic"]

    first = run_cli(args, base)
    assert first.returncode == errors.EXIT_OK, first.stdout + first.stderr
    first_snapshot = _exports_snapshot(base)
    assert set(first_snapshot) == {"index.json", "combined_raw_%s.md" % ARCHIVED_RUN_DATE}
    # 前提：构建不会把 summary 复制进 data/exports，因此第二次运行时 exports 里没有可建内容
    assert not list(exports_dir(base).glob("*/Daily/summary_*.md"))

    second = run_cli(args, base)
    assert second.returncode == errors.EXIT_OK, second.stdout + second.stderr
    assert _exports_snapshot(base) == first_snapshot


def test_build_raw_without_any_input_exits_config_error(tmp_path: Path) -> None:
    """没有可重建的内容时 ``--build-raw`` 必须非零退出（配置/前置条件缺失 = 3）。"""
    base = tmp_path / "nothing-to-build"
    base.mkdir()

    result = run_cli(["--build-raw", "--date", ARCHIVED_RUN_DATE], base)
    assert result.returncode == errors.EXIT_CONFIG, result.stdout + result.stderr
    assert "--build-raw" in result.stderr and "3" in result.stderr
    assert not (base / "data").exists(), "空转不得凭空造出产物目录"
