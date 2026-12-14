"""新 CLI（fetch/runs/articles/stats/doctor/export）契约测试（P1-D）。

全部离线：``fetch`` 走本地 fixture server。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from acq_server import AcqServer
from conftest import REPO_ROOT, SRC_DIR


def cli(args, base: Path, extra_env=None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("BLOG_FEEDS_")}
    env["BLOG_FEEDS_BASE_DIR"] = str(base)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["BLOG_FEEDS_LOG_LEVEL"] = "WARNING"
    # `--allow-private-networks` 是**双重开关**：显式参数 + 测试环境标记（见 docs/SECURITY.md）
    env["BLOG_FEEDS_ENV"] = "test"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "feed.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )


def write_source(base: Path, folder: str, url: str) -> None:
    path = base / folder
    path.mkdir(parents=True, exist_ok=True)
    (path / "index.md").write_text(
        "# %s\n\n- **RSS URL**: %s\n- **Website**: %s\n" % (folder, url, url), encoding="utf-8"
    )


@pytest.fixture()
def live_repo(tmp_path: Path):
    """指向本地 fixture server 的迷你仓库（含 config/sources.yaml）。"""
    with AcqServer() as server:
        base = tmp_path / "repo"
        base.mkdir()
        write_source(base, "fixture-a.com", server.url("/ok.xml"))
        write_source(base, "fixture-b.com", server.url("/404"))
        migrated = cli(["sources", "migrate", "--write", "--allow-private-networks"], base)
        assert migrated.returncode == 0, migrated.stderr
        yield base, server


def test_fetch_json_contract(live_repo) -> None:
    base, _ = live_repo
    result = cli(["fetch", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["attempted_sources"] == 2
    assert payload["successful_sources"] == 1
    assert payload["failed_sources"] == 1
    assert payload["ingest"]["new_articles"] == 2
    assert payload["database"]["integrity"] == "ok"
    # 部分失败 -> 退出码 4
    assert result.returncode == 4


def test_fetch_no_raw_ingests_without_error(live_repo) -> None:
    """C1：`fetch --no-raw` 必须真正入库（不得因外键悬空而整轮失败）。"""
    base, _ = live_repo
    result = cli(["fetch", "--no-raw", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["ingest"]["new_articles"] == 2
    assert payload["database"]["counts"]["raw_objects"] == 0
    assert payload["database"]["counts"]["articles"] == 2
    assert payload["database"]["integrity"] == "ok"
    assert result.returncode == 4  # fixture-b.com 是 404 -> 部分失败


def test_fetch_all_failed_exit_code(live_repo) -> None:
    base, server = live_repo
    # 把所有源都指向 404
    # 注意：feed_url 有唯一约束，两个源必须用不同 URL（query 不同即可）
    write_source(base, "fixture-a.com", server.url("/404?a"))
    write_source(base, "fixture-b.com", server.url("/404?b"))
    cli(["sources", "migrate", "--write", "--allow-private-networks"], base)
    result = cli(["fetch", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["failed_sources"] == 2
    assert result.returncode == 5


def test_fetch_single_source(live_repo) -> None:
    base, _ = live_repo
    result = cli(["fetch", "--source", "fixture-a.com", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["attempted_sources"] == 1
    assert result.returncode == 0


def test_fetch_unknown_source_is_usage_error(live_repo) -> None:
    base, _ = live_repo
    result = cli(["fetch", "--source", "nope", "--json", "--allow-private-networks"], base)
    assert result.returncode == 2
    assert "未知信源" in result.stderr


def test_runs_and_stats_and_articles(live_repo) -> None:
    base, _ = live_repo
    cli(["fetch", "--json", "--allow-private-networks"], base)

    runs = json.loads(cli(["runs", "list", "--json"], base).stdout)
    assert runs["count"] == 1
    run_id = runs["runs"][0]["run_id"]

    shown = json.loads(cli(["runs", "show", run_id, "--json"], base).stdout)
    assert shown["ok"] is True
    assert shown["run"]["run_id"] == run_id
    assert len(shown["attempts"]) == 2
    assert len(shown["new_articles"]) == 2

    stats = json.loads(cli(["stats", "--json"], base).stdout)
    assert stats["table_counts"]["articles"] == 2

    articles = json.loads(cli(["articles", "list", "--json"], base).stdout)
    assert articles["count"] == 2

    new_only = json.loads(
        cli(["articles", "list", "--new", "--run", run_id, "--json"], base).stdout
    )
    assert new_only["count"] >= 1


def test_runs_show_unknown_run(live_repo) -> None:
    base, _ = live_repo
    result = cli(["runs", "show", "nope", "--json"], base)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert result.returncode == 2


def test_doctor_json(live_repo) -> None:
    base, _ = live_repo
    result = cli(["doctor", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    names = {c["check"] for c in payload["checks"]}
    assert {"python", "sources", "acquisition_config", "db_integrity", "data_writable"} <= names
    assert result.returncode == 0


def test_export_markdown_and_json(live_repo) -> None:
    base, _ = live_repo
    cli(["fetch", "--json", "--allow-private-networks"], base)
    markdown = cli(["export", "--format", "markdown"], base)
    assert markdown.returncode == 0
    assert "# BlogFeeds Articles" in markdown.stdout

    out = base / "articles.json"
    exported = cli(["export", "--format", "json", "--out", str(out)], base)
    assert exported.returncode == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["count"] == 2


def test_sources_health_json(live_repo) -> None:
    base, _ = live_repo
    cli(["fetch", "--json", "--allow-private-networks"], base)
    result = cli(["sources", "health", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["total"] == 2
    assert payload["never_checked"] == 0
    statuses = {row["source_id"]: row["last_status"] for row in payload["sources"]}
    assert statuses["fixture-a.com"] == "ok"
    assert statuses["fixture-b.com"] == "http_error"
    failing = {row["source_id"]: row["consecutive_failures"] for row in payload["sources"]}
    assert failing["fixture-b.com"] == 1


def test_retry_failed_selects_only_failing(live_repo) -> None:
    base, _ = live_repo
    cli(["fetch", "--json", "--allow-private-networks"], base)
    result = cli(["fetch", "--retry-failed", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["attempted_sources"] == 1  # 只有 fixture-b.com 失败过


def test_help_lists_new_commands() -> None:
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "feed.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    for command in ("fetch", "runs", "articles", "stats", "doctor", "export", "sources"):
        assert command in result.stdout


def test_retry_failed_on_clean_database_exits_zero(live_repo) -> None:
    """I3：健康库上 `--retry-failed` 选不到任何源，必须正常退出 0。"""
    base, _ = live_repo
    result = cli(["fetch", "--retry-failed", "--json", "--allow-private-networks"], base)
    payload = json.loads(result.stdout)
    assert payload["attempted_sources"] == 0
    assert payload["failed_sources"] == 0
    assert payload["ingest"]["new_articles"] == 0
    assert result.returncode == 0


def test_allow_private_networks_requires_test_env_marker(live_repo) -> None:
    """I6：生产 CLI 不得凭一个参数就关掉 SSRF 防护（必须同时标记为测试环境）。"""
    base, _ = live_repo
    blocked = cli(
        ["fetch", "--json", "--allow-private-networks"],
        base,
        extra_env={"BLOG_FEEDS_ENV": ""},
    )
    assert blocked.returncode != 0
    assert blocked.stdout == ""  # 拒绝发生在抓取之前，不得输出任何"成功"JSON
    assert "allow-private-networks" in blocked.stderr
    assert "BLOG_FEEDS_ENV=test" in blocked.stderr


def test_allow_private_networks_warns_loudly_when_active(live_repo) -> None:
    """I6：真正生效时必须留下显眼的警告，便于事后发现有人用了它。"""
    base, _ = live_repo
    result = cli(["fetch", "--json", "--allow-private-networks"], base)
    assert result.returncode == 4
    assert "警告" in result.stderr
    assert "allow-private-networks" in result.stderr
