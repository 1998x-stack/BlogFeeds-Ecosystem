"""强类型配置：环境变量 -> :class:`Settings`。

设计取舍
--------
* 只用标准库 dataclass，不引入 pydantic：Python 3.9 兼容、零运行时依赖、
  校验失败信息完全可控（对应 ``ConfigError`` -> 退出码 3）。
* **所有**配置项都有安全默认值，唯一例外是凭据类配置（如
  ``BLOG_FEEDS_CLASH_API_SECRET``）：没有默认值，缺失即视为"未配置"，
  依赖它的 fetcher 自动禁用，绝不以默认值兜底。
* 显式列出可识别的环境变量（:data:`ENV_VARS`），便于测试与文档一致性校验。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from .errors import ConfigError

BEIJING_TZ = timezone(timedelta(hours=8))
DATE_FORMAT = "%Y-%m-%d"

ENV_PREFIX = "BLOG_FEEDS_"

ENV_BASE_DIR = "BLOG_FEEDS_BASE_DIR"
ENV_LOG_LEVEL = "BLOG_FEEDS_LOG_LEVEL"
ENV_LOG_FORMAT = "BLOG_FEEDS_LOG_FORMAT"
ENV_HTTP_TIMEOUT = "BLOG_FEEDS_HTTP_TIMEOUT"
ENV_HTTP_PROXY = "BLOG_FEEDS_HTTP_PROXY"
ENV_USER_AGENT = "BLOG_FEEDS_USER_AGENT"
ENV_CLASH_API_URL = "BLOG_FEEDS_CLASH_API_URL"
ENV_CLASH_API_SECRET = "BLOG_FEEDS_CLASH_API_SECRET"
ENV_CLASH_GROUP = "BLOG_FEEDS_CLASH_GROUP"
ENV_CLASH_NODES = "BLOG_FEEDS_CLASH_NODES"
ENV_MAX_ENTRIES = "BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY"
ENV_STRICT_VALIDATION = "BLOG_FEEDS_STRICT_FEED_VALIDATION"
ENV_DETERMINISTIC = "BLOG_FEEDS_DETERMINISTIC"

#: 全部可识别环境变量（测试锁定：新增配置必须登记，防止"隐式配置"）
ENV_VARS = (
    ENV_BASE_DIR,
    ENV_LOG_LEVEL,
    ENV_LOG_FORMAT,
    ENV_HTTP_TIMEOUT,
    ENV_HTTP_PROXY,
    ENV_USER_AGENT,
    ENV_CLASH_API_URL,
    ENV_CLASH_API_SECRET,
    ENV_CLASH_GROUP,
    ENV_CLASH_NODES,
    ENV_MAX_ENTRIES,
    ENV_STRICT_VALIDATION,
    ENV_DETERMINISTIC,
)

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("text", "json")

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


class Secret:
    """凭据包装：``str/repr/format`` 恒为 ``***``，只有 :meth:`reveal` 能取值。

    目的是让"不小心把凭据打进日志"在类型层面就不可能发生。
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __str__(self) -> str:  # pragma: no cover - 恒为掩码
        return "***"

    def __repr__(self) -> str:
        return "Secret(***)"

    def __format__(self, spec: str) -> str:  # pragma: no cover
        return "***"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)


def today_in_beijing(now: Optional[datetime] = None) -> str:
    """返回北京时间当天日期字符串（YYYY-MM-DD）。"""
    moment = now or datetime.now(BEIJING_TZ)
    return moment.astimezone(BEIJING_TZ).strftime(DATE_FORMAT)


def validate_date(value: str) -> str:
    """校验 YYYY-MM-DD 并返回规范化字符串；非法则抛 :class:`ConfigError`。"""
    text = (value or "").strip()
    if not text:
        raise ConfigError("日期不能为空，格式应为 YYYY-MM-DD")
    try:
        parsed = datetime.strptime(text, DATE_FORMAT)
    except ValueError:
        raise ConfigError("非法日期 %r：格式应为 YYYY-MM-DD" % value) from None
    if parsed.strftime(DATE_FORMAT) != text:
        raise ConfigError("非法日期 %r：格式应为 YYYY-MM-DD" % value)
    return text


def _env(environ: Mapping[str, str], name: str) -> Optional[str]:
    raw = environ.get(name)
    if raw is None:
        return None
    return raw.strip()


def _parse_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _env(environ, name)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in _TRUTHY:
        return True
    if lowered in _FALSY:
        return False
    raise ConfigError("%s=%r 不是合法布尔值（可用 1/0/true/false/yes/no）" % (name, raw))


def _parse_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = _env(environ, name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError("%s=%r 不是合法数字" % (name, raw)) from None
    if value <= 0:
        raise ConfigError("%s=%r 必须大于 0" % (name, raw))
    return value


def _parse_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = _env(environ, name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError("%s=%r 不是合法整数" % (name, raw)) from None
    if value < 0:
        raise ConfigError("%s=%r 不能为负数" % (name, raw))
    return value


@dataclass(frozen=True)
class Settings:
    """一次运行所需的全部配置（不可变）。"""

    base_dir: Path
    http_timeout: float = 15.0
    http_proxy: Optional[str] = None
    user_agent: str = "blogfeeds-ecosystem"
    #: 凭据类配置：无默认值，未设置即为 None
    clash_api_url: Optional[str] = None
    clash_api_secret: Optional[Secret] = None
    clash_group: str = "GLOBAL"
    clash_nodes: Tuple[str, ...] = field(default_factory=tuple)
    max_entries_per_summary: int = 10
    strict_feed_validation: bool = True
    deterministic: bool = False
    log_level: str = "INFO"
    log_format: str = "text"

    # ── 派生属性 ───────────────────────────────────────────────
    @property
    def opml_path(self) -> Path:
        return self.base_dir / "feeds.opml"

    @property
    def index_path(self) -> Path:
        return self.base_dir / "index.json"

    def combined_path(self, run_date: str) -> Path:
        return self.base_dir / ("combined_raw_%s.md" % run_date)

    def daily_dir(self, folder: str) -> Path:
        return self.base_dir / folder / "Daily"

    def summary_path(self, folder: str, run_date: str) -> Path:
        return self.daily_dir(folder) / ("summary_%s.md" % run_date)

    @property
    def clash_configured(self) -> bool:
        """node_rotate 是否具备运行条件（缺任一必需项即禁用）。"""
        return bool(self.clash_api_url and self.clash_api_secret and self.clash_nodes)

    def with_overrides(self, **overrides: object) -> Settings:
        """返回替换若干字段后的新配置（保持不可变语义）。"""
        return replace(self, **overrides)  # type: ignore[arg-type]

    # ── 构造 ──────────────────────────────────────────────────
    @classmethod
    def from_env(
        cls,
        environ: Optional[Mapping[str, str]] = None,
        base_dir: Optional[Path] = None,
    ) -> Settings:
        """从环境变量构造配置并校验。

        Raises:
            ConfigError: 任一环境变量非法，或数据根目录不存在。
        """
        env: Mapping[str, str] = os.environ if environ is None else environ

        root = base_dir
        if root is None:
            raw_root = _env(env, ENV_BASE_DIR)
            root = Path(raw_root).expanduser() if raw_root else default_base_dir()
        root = Path(root).expanduser().resolve()
        if not root.exists():
            raise ConfigError("数据根目录不存在: %s（可通过 %s 指定）" % (root, ENV_BASE_DIR))
        if not root.is_dir():
            raise ConfigError("数据根路径不是目录: %s" % root)

        log_level = (_env(env, ENV_LOG_LEVEL) or "INFO").upper()
        if log_level not in LOG_LEVELS:
            raise ConfigError(
                "%s=%r 非法，可选: %s" % (ENV_LOG_LEVEL, log_level, ", ".join(LOG_LEVELS))
            )
        log_format = (_env(env, ENV_LOG_FORMAT) or "text").lower()
        if log_format not in LOG_FORMATS:
            raise ConfigError(
                "%s=%r 非法，可选: %s" % (ENV_LOG_FORMAT, log_format, ", ".join(LOG_FORMATS))
            )

        clash_secret = _env(env, ENV_CLASH_API_SECRET)
        clash_url = _env(env, ENV_CLASH_API_URL)
        clash_nodes = tuple(
            n.strip() for n in (_env(env, ENV_CLASH_NODES) or "").split(",") if n.strip()
        )

        return cls(
            base_dir=root,
            http_timeout=_parse_float(env, ENV_HTTP_TIMEOUT, 15.0),
            http_proxy=_env(env, ENV_HTTP_PROXY) or None,
            user_agent=_env(env, ENV_USER_AGENT) or "blogfeeds-ecosystem",
            clash_api_url=clash_url or None,
            clash_api_secret=Secret(clash_secret) if clash_secret else None,
            clash_group=_env(env, ENV_CLASH_GROUP) or "GLOBAL",
            clash_nodes=clash_nodes,
            max_entries_per_summary=_parse_int(env, ENV_MAX_ENTRIES, 10),
            strict_feed_validation=_parse_bool(env, ENV_STRICT_VALIDATION, True),
            deterministic=_parse_bool(env, ENV_DETERMINISTIC, False),
            log_level=log_level,
            log_format=log_format,
        )

    def describe(self) -> Dict[str, object]:
        """脱敏后的配置快照（用于启动日志）。"""
        return {
            "base_dir": str(self.base_dir),
            "http_timeout": self.http_timeout,
            "http_proxy": self.http_proxy or "",
            "clash_configured": self.clash_configured,
            "clash_api_url": self.clash_api_url or "",
            "clash_api_secret": str(self.clash_api_secret) if self.clash_api_secret else "",
            "max_entries_per_summary": self.max_entries_per_summary,
            "strict_feed_validation": self.strict_feed_validation,
            "deterministic": self.deterministic,
            "log_level": self.log_level,
            "log_format": self.log_format,
        }


def default_base_dir() -> Path:
    """仓库根目录（``src/blogfeeds/config.py`` 向上三级）。"""
    return Path(__file__).resolve().parents[2]
