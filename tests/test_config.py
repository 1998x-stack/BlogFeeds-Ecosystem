"""配置层回归测试：环境变量解析、默认值、凭据掩码、日期校验。"""

from __future__ import annotations

from pathlib import Path

import pytest

from blogfeeds.domain.config import (
    ENV_BASE_DIR,
    ENV_VARS,
    Secret,
    Settings,
    default_base_dir,
    has_daily_summaries,
    legacy_scan_dir,
    require_project_root,
    validate_date,
)
from blogfeeds.domain.errors import ConfigError

#: 仓库根（``tests/test_config.py`` 向上两级）
REPO_ROOT = Path(__file__).resolve().parents[1]


def test_defaults_are_safe(tmp_path: Path) -> None:
    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})
    assert settings.http_timeout == 15.0
    assert settings.http_proxy is None
    assert settings.max_entries_per_summary == 10
    assert settings.strict_feed_validation is True
    assert settings.deterministic is False


def test_env_overrides(tmp_path: Path) -> None:
    settings = Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_HTTP_TIMEOUT": "3.5",
            "BLOG_FEEDS_HTTP_PROXY": "http://127.0.0.1:7890",
            "BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY": "3",
            "BLOG_FEEDS_STRICT_FEED_VALIDATION": "0",
            "BLOG_FEEDS_DETERMINISTIC": "1",
            "BLOG_FEEDS_LOG_LEVEL": "debug",
            "BLOG_FEEDS_LOG_FORMAT": "JSON",
        }
    )
    assert settings.http_timeout == 3.5
    assert settings.http_proxy == "http://127.0.0.1:7890"
    assert settings.max_entries_per_summary == 3
    assert settings.strict_feed_validation is False
    assert settings.deterministic is True
    assert settings.log_level == "DEBUG"
    assert settings.log_format == "json"


def test_secret_is_never_printed() -> None:
    secret = Secret("super-secret-value")
    assert str(secret) == "***"
    assert repr(secret) == "Secret(***)"
    assert "%s" % secret == "***"
    assert f"{secret}" == "***"
    assert secret.reveal() == "super-secret-value"
    assert bool(Secret("x")) is True
    assert bool(Secret("")) is False


def test_no_credential_config_exists(tmp_path: Path) -> None:
    """P0.5：系统不再有任何凭据类配置项。"""
    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})
    fields = set(vars(settings))
    assert not [name for name in fields if "secret" in name.lower()], fields
    assert not [name for name in ENV_VARS if "SECRET" in name], ENV_VARS


def test_legacy_clash_env_vars_are_ignored(tmp_path: Path) -> None:
    """旧环境变量即使存在于环境中，也不得影响配置（无隐式依赖）。"""
    settings = Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_CLASH_API_URL": "http://127.0.0.1:1",
            "BLOG_FEEDS_CLASH_API_SECRET": "unused",
            "BLOG_FEEDS_CLASH_NODES": "a,b",
        }
    )
    assert "unused" not in repr(settings.describe())
    assert not [f for f in vars(settings) if "clash" in f]


@pytest.mark.parametrize("value", ["2026-01-01", "1999-12-31", "2026-02-28"])
def test_validate_date_accepts_valid(value: str) -> None:
    assert validate_date(value) == value


@pytest.mark.parametrize(
    "value", ["", "2026-1-1", "2026/01/01", "not-a-date", "2026-02-30", "20260101", "  "]
)
def test_validate_date_rejects_invalid(value: str) -> None:
    with pytest.raises(ConfigError):
        validate_date(value)


@pytest.mark.parametrize(
    "env",
    [
        {"BLOG_FEEDS_LOG_LEVEL": "LOUD"},
        {"BLOG_FEEDS_LOG_FORMAT": "yaml"},
        {"BLOG_FEEDS_HTTP_TIMEOUT": "abc"},
        {"BLOG_FEEDS_HTTP_TIMEOUT": "-1"},
        {"BLOG_FEEDS_HTTP_TIMEOUT": "0"},
        {"BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY": "abc"},
        {"BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY": "-2"},
        {"BLOG_FEEDS_STRICT_FEED_VALIDATION": "maybe"},
    ],
)
def test_invalid_env_raises_config_error(tmp_path: Path, env: dict) -> None:
    environ = {"BLOG_FEEDS_BASE_DIR": str(tmp_path)}
    environ.update(env)
    with pytest.raises(ConfigError):
        Settings.from_env(environ=environ)


def test_base_dir_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path / "nope")})


def test_default_base_dir_is_repo_root() -> None:
    """默认基准目录必须就是仓库根（轮子安装下这个假设不成立，因此有下面的 sentinel 守卫）。"""
    assert default_base_dir() == REPO_ROOT
    assert (default_base_dir() / "legacy").is_dir()


def test_default_base_dir_rejects_layout_without_project_root_sentinel(tmp_path: Path) -> None:
    """合成一个"存在但不像仓库根"的目录（等价于 wheel 下的 ``<venv>/lib/python3.X``）必须报错。

    这类目录 **存在**，所以 ``Settings.from_env`` 的"存在即可"检查会放过它；
    缺少 sentinel 时不报错，用户只会看到 "0 sources" 与一个写错位置的数据目录。
    """
    installed = tmp_path / "python3.11"  # 只有目录，没有 legacy/ 也没有 config/sources.yaml
    installed.mkdir()
    with pytest.raises(ConfigError) as excinfo:
        require_project_root(installed)
    assert ENV_BASE_DIR in str(excinfo.value), "错误信息必须点名用户该设哪个变量"
    assert str(installed) in str(excinfo.value)


def test_require_project_root_accepts_either_sentinel(tmp_path: Path) -> None:
    """两个 sentinel 各自单独就够：``legacy/`` 目录或 ``config/sources.yaml`` 文件。"""
    by_legacy = tmp_path / "with-legacy"
    (by_legacy / "legacy").mkdir(parents=True)
    assert require_project_root(by_legacy) == by_legacy

    by_config = tmp_path / "with-config"
    (by_config / "config").mkdir(parents=True)
    (by_config / "config" / "sources.yaml").write_text("version: 1\n", encoding="utf-8")
    assert require_project_root(by_config) == by_config


def test_legacy_scan_dir_uses_exports_only_when_it_has_summaries(tmp_path: Path) -> None:
    """``data/exports`` 只装着构建产物时必须退回 ``legacy/sources``。

    按"目录是否存在"选根会让同一条 ``--build-raw`` 第二次选中一个只有
    ``index.json``/``combined_raw_*.md`` 的空目录，两个 builder 全部跳过、退出码 3。
    """
    legacy_daily = tmp_path / "legacy" / "sources" / "fixture-legacy.com" / "Daily"
    legacy_daily.mkdir(parents=True)
    (legacy_daily / "summary_2026-06-19.md").write_text("# legacy\n", encoding="utf-8")

    exports = tmp_path / "data" / "exports"
    exports.mkdir(parents=True)
    (exports / "index.json").write_text("{}\n", encoding="utf-8")
    (exports / "combined_raw_2026-06-19.md").write_text("# raw\n", encoding="utf-8")
    assert has_daily_summaries(exports) is False
    assert legacy_scan_dir(tmp_path) == tmp_path / "legacy" / "sources"

    runtime_daily = exports / "fixture-runtime.com" / "Daily"
    runtime_daily.mkdir(parents=True)
    (runtime_daily / "summary_2026-06-19.md").write_text("# runtime\n", encoding="utf-8")
    assert has_daily_summaries(exports) is True
    assert legacy_scan_dir(tmp_path) == exports, "运行时布局（真有 summary）必须优先"


def test_settings_is_immutable(tmp_path: Path) -> None:
    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.http_timeout = 1.0  # type: ignore[misc]
    clone = settings.with_overrides(http_timeout=1.0)
    assert clone.http_timeout == 1.0
    assert settings.http_timeout == 15.0


def test_every_env_var_is_documented_in_example() -> None:
    """强约束：新增配置项必须同步写入 .env.example，避免"隐式配置"。"""
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    missing = [name for name in ENV_VARS if name not in example]
    assert missing == [], "以下环境变量未在 .env.example 中说明: %s" % missing
