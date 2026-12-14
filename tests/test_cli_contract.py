"""CLI 契约回归测试：退出码、参数校验、"参数错误不得改动数据"。

覆盖 P0 缺陷 D4（无效 CLI 参数未报错）。
"""

from __future__ import annotations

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
    result = run_cli(["--date", "2026-06-19", "--chain", "direct"], mini_repo)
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
    result = run_cli(["--date", "2026-06-19", "--chain", "direct"], mini_repo)
    assert result.returncode == errors.EXIT_OK, result.stdout + result.stderr
    after = {path.name for path in mini_repo.iterdir()}
    assert after - before == {"data"}, "数据根目录出现了生成产物: %s" % sorted(after - before)


def test_json_log_format_is_machine_readable(mini_repo: Path) -> None:
    import json

    result = run_cli(["--list-sources", "--log-format", "json"], mini_repo)
    assert result.returncode == errors.EXIT_OK
    log_lines = [line for line in result.stderr.splitlines() if line.strip().startswith("{")]
    assert log_lines, "json 日志格式下 stderr 应包含 JSON 行"
    payload = json.loads(log_lines[-1])
    assert payload["event"] == "cli.list_sources"
    assert payload["total"] == 2
