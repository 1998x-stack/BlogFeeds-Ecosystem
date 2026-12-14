"""``sources`` 子命令的 CLI 契约测试（JSON stdout、退出码）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import run_cli


def _json(result) -> dict:
    """解析 stdout；JSON 模式下 stdout 必须**只有**合法 JSON。"""
    return json.loads(result.stdout)


def test_sources_list_json(mini_repo: Path) -> None:
    # 迷你仓库没有 config/sources.yaml -> 必须给出可执行的错误，而不是空结果
    result = run_cli(["sources", "list", "--json", "--allow-private-networks"], mini_repo)
    payload = _json(result)
    assert payload["ok"] is False
    assert "migrate_sources.py" in json.dumps(payload, ensure_ascii=False)
    assert result.returncode == 3


def test_sources_migrate_then_list_json(mini_repo: Path) -> None:
    migrated = run_cli(
        ["sources", "migrate", "--write", "--json", "--allow-private-networks"], mini_repo
    )
    assert migrated.returncode == 0, migrated.stderr
    assert (mini_repo / "config" / "sources.yaml").is_file()

    listed = run_cli(["sources", "list", "--json", "--allow-private-networks"], mini_repo)
    assert listed.returncode == 0, listed.stderr
    payload = _json(listed)
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert {row["source_id"] for row in payload["sources"]} == {"fixture-a.com", "fixture-b.com"}


def test_sources_validate_json_ok(mini_repo: Path) -> None:
    run_cli(["sources", "migrate", "--write", "--allow-private-networks"], mini_repo)
    # 迷你仓库的 URL 指向 127.0.0.1（测试服务器）-> 默认策略会拒绝私有地址。
    # 这正是生产安全规则的体现；用测试专用策略验证"内容本身"是合法的：
    from blogfeeds.domain.sources import DEFAULT_CONFIG_RELPATH, SourceRegistry
    from blogfeeds.domain.url_policy import UrlPolicy

    registry = SourceRegistry.load(
        mini_repo / DEFAULT_CONFIG_RELPATH, policy=UrlPolicy(allow_private_networks=True)
    )
    assert len(registry) == 2

    # 而 CLI 使用**生产默认策略**，必须拒绝：
    result = run_cli(["sources", "validate", "--json"], mini_repo)
    payload = _json(result)
    assert payload["ok"] is False
    assert payload["problems"]
    assert "private_address" in json.dumps(payload, ensure_ascii=False)
    assert result.returncode == 3


def test_sources_validate_json_on_real_config() -> None:
    """真实配置必须通过生产默认策略（全部为公网 https URL）。"""
    result = run_cli(["sources", "validate", "--json"], Path.cwd())
    assert result.returncode == 0, result.stdout
    payload = _json(result)
    assert payload["ok"] is True
    assert payload["count"] == 92
    assert payload["problems"] == []


def test_sources_export_opml_contains_all(mini_repo: Path) -> None:
    run_cli(["sources", "migrate", "--write", "--allow-private-networks"], mini_repo)
    out = mini_repo / "exported.opml"
    result = run_cli(
        ["sources", "export-opml", "--out", str(out), "--allow-private-networks"], mini_repo
    )
    assert result.returncode == 0, result.stderr
    assert out.read_text(encoding="utf-8").count("xmlUrl=") == 2


def test_sources_migrate_is_idempotent(mini_repo: Path) -> None:
    first = run_cli(
        ["sources", "migrate", "--write", "--json", "--allow-private-networks"], mini_repo
    )
    second = run_cli(
        ["sources", "migrate", "--write", "--json", "--allow-private-networks"], mini_repo
    )
    assert first.returncode == second.returncode == 0
    assert _json(first)["written"] is True
    assert _json(second)["idempotent"] is True
    assert _json(second)["written"] is False


def test_sources_dry_run_writes_nothing(mini_repo: Path) -> None:
    result = run_cli(
        ["sources", "migrate", "--dry-run", "--json", "--allow-private-networks"], mini_repo
    )
    assert result.returncode == 0
    assert _json(result)["written"] is False
    assert not (mini_repo / "config" / "sources.yaml").exists()


def test_unknown_sources_action_is_usage_error(mini_repo: Path) -> None:
    result = run_cli(["sources", "bogus-action"], mini_repo)
    assert result.returncode == 2


@pytest.mark.parametrize("command", ["sources"])
def test_subcommand_requires_action(mini_repo: Path, command: str) -> None:
    result = run_cli([command], mini_repo)
    assert result.returncode == 2


def test_legacy_invocation_still_works(mini_repo: Path) -> None:
    """加入子命令后，旧的 --list-* 用法必须继续可用。"""
    result = run_cli(["--list-fetchers"], mini_repo)
    assert result.returncode == 0
    assert "direct" in result.stdout
