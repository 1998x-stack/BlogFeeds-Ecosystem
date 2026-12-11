"""配置层回归测试：环境变量解析、默认值、凭据掩码、日期校验。"""

from __future__ import annotations

from pathlib import Path

import pytest

from blogfeeds.config import ENV_VARS, Secret, Settings, validate_date
from blogfeeds.errors import ConfigError


def test_defaults_are_safe(tmp_path: Path) -> None:
    settings = Settings.from_env(environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path)})
    assert settings.http_timeout == 15.0
    assert settings.http_proxy is None
    assert settings.max_entries_per_summary == 10
    assert settings.strict_feed_validation is True
    assert settings.deterministic is False
    # 凭据类配置绝不允许有默认值
    assert settings.clash_api_secret is None
    assert settings.clash_api_url is None
    assert settings.clash_configured is False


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


def test_secret_absent_from_describe(tmp_path: Path) -> None:
    settings = Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_CLASH_API_SECRET": "super-secret-value",
            "BLOG_FEEDS_CLASH_API_URL": "http://127.0.0.1:1",
            "BLOG_FEEDS_CLASH_NODES": "a,b",
        }
    )
    dump = repr(settings.describe())
    assert "super-secret-value" not in dump
    assert settings.clash_configured is True
    assert settings.clash_nodes == ("a", "b")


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
