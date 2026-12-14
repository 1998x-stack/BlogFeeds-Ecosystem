"""强类型配置：环境变量 -> :class:`Settings`。

设计取舍
--------
* 只用标准库 dataclass，不引入 pydantic：Python 3.9 兼容、零运行时依赖、
  校验失败信息完全可控（对应 ``ConfigError`` -> 退出码 3）。
* 所有配置项都有安全默认值；**本系统不需要任何凭据**。
  代理相关配置（如有）只描述"连到哪个 HTTP 代理"，不包含控制器协议与凭据。
* 显式列出可识别的环境变量（:data:`ENV_VARS`），便于测试与文档一致性校验。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Mapping, Optional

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
ENV_MAX_ENTRIES = "BLOG_FEEDS_MAX_ENTRIES_PER_SUMMARY"
ENV_STRICT_VALIDATION = "BLOG_FEEDS_STRICT_FEED_VALIDATION"
ENV_DETERMINISTIC = "BLOG_FEEDS_DETERMINISTIC"
#: 运行环境标记。**唯一用途**：为 `--allow-private-networks` 这类型"仅测试"的开关提供
#: 第二道闸门（取值必须为 ``test``）。刻意不做成 :class:`Settings` 字段——它不是配置，
#: 而是"这是测试环境"的声明，绝不能出现在生产部署里（见 docs/SECURITY.md §4b）。
ENV_TEST_MODE = "BLOG_FEEDS_ENV"

#: 历史数据归档目录（相对仓库根目录）。P2-A 起 92 个信源目录与根目录历史产物都在这里，
#: 并且**受版本控制**：放进 gitignored 的 ``data/`` 会让历史数据只剩工作区副本。
LEGACY_ROOT = Path("legacy")

#: 信源数据在 ``legacy/`` 下的子目录名（``legacy/sources/{folder}/index.md``）。
LEGACY_SOURCES_SUBDIR = "sources"

#: legacy Markdown 流水线的产物目录（相对数据根目录）。P2 要求 §6 规定仓库根不得存放
#: 生成产物与历史 summary；``data/`` 已被 .gitignore 覆盖，是运行时产物的唯一归处。
#: 该流水线等 P2-B 的 SQLite 路径落地后整体退休，因此这里只挪落点、不改语义。
EXPORTS_DIR = Path("data") / "exports"

#: 全部可识别环境变量（测试锁定：新增配置必须登记，防止"隐式配置"）
ENV_VARS = (
    ENV_BASE_DIR,
    ENV_LOG_LEVEL,
    ENV_LOG_FORMAT,
    ENV_HTTP_TIMEOUT,
    ENV_HTTP_PROXY,
    ENV_USER_AGENT,
    ENV_MAX_ENTRIES,
    ENV_STRICT_VALIDATION,
    ENV_DETERMINISTIC,
    ENV_TEST_MODE,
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
    max_entries_per_summary: int = 10
    strict_feed_validation: bool = True
    deterministic: bool = False
    log_level: str = "INFO"
    log_format: str = "text"

    # ── 派生属性 ───────────────────────────────────────────────
    @property
    def opml_path(self) -> Path:
        """历史 OPML 资产路径（P2-A 起在 ``legacy/feeds.opml``）。

        解析规则见 :func:`legacy_asset_path`：迁移前布局与测试 fixture 仍在 ``base_dir`` 根。
        """
        return legacy_asset_path(self.base_dir, "feeds.opml")

    @property
    def exports_dir(self) -> Path:
        """legacy Markdown 流水线的产物根目录（``{base_dir}/data/exports``）。

        产物落在 gitignored 的 ``data/`` 下，而不是数据根目录（正常运行时即仓库根），
        否则跑一次抓取就会在仓库根重新长出信源目录与 ``index.json``。
        """
        return self.base_dir / EXPORTS_DIR

    @property
    def index_path(self) -> Path:
        """``index.json`` 的落点：``{base_dir}/data/exports/index.json``。"""
        return self.exports_dir / "index.json"

    def combined_path(self, run_date: str) -> Path:
        """``combined_raw_{date}.md`` 的落点（同上，产物不进仓库根）。"""
        return self.exports_dir / ("combined_raw_%s.md" % run_date)

    def daily_dir(self, folder: str) -> Path:
        """某信源的每日 summary 目录：``{base_dir}/data/exports/{folder}/Daily``。"""
        return self.exports_dir / folder / "Daily"

    def summary_path(self, folder: str, run_date: str) -> Path:
        """``summary_{date}.md`` 的落点（同上，按信源分目录）。"""
        return self.daily_dir(folder) / ("summary_%s.md" % run_date)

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

        return cls(
            base_dir=root,
            http_timeout=_parse_float(env, ENV_HTTP_TIMEOUT, 15.0),
            http_proxy=_env(env, ENV_HTTP_PROXY) or None,
            user_agent=_env(env, ENV_USER_AGENT) or "blogfeeds-ecosystem",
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
            "max_entries_per_summary": self.max_entries_per_summary,
            "strict_feed_validation": self.strict_feed_validation,
            "deterministic": self.deterministic,
            "log_level": self.log_level,
            "log_format": self.log_format,
        }


#: 仓库根的**识别标志**：命中任一即认为该目录是项目根（源码检出 / editable 安装）。
#: ``legacy/`` 是目录、``config/sources.yaml`` 是文件，所以判定统一用"存在"，
#: 不为每个标志再维护一份"是目录还是文件"的表。
PROJECT_ROOT_SENTINELS = (LEGACY_ROOT, Path("config") / "sources.yaml")


def require_project_root(candidate: Path) -> Path:
    """校验 ``candidate`` 具备仓库根特征并原样返回，否则抛 :class:`ConfigError`。

    Raises:
        ConfigError: 缺少 :data:`PROJECT_ROOT_SENTINELS` 里的全部标志。
    """
    candidate = Path(candidate)
    if any((candidate / name).exists() for name in PROJECT_ROOT_SENTINELS):
        return candidate
    raise ConfigError(
        "无法推断数据根目录：%s 不像仓库根（缺少 %s）。请显式设置 %s"
        % (
            candidate,
            " 或 ".join(name.as_posix() for name in PROJECT_ROOT_SENTINELS),
            ENV_BASE_DIR,
        )
    )


def default_base_dir() -> Path:
    """仓库根目录（``src/blogfeeds/domain/config.py`` 向上四级）。

    层级数由文件位置决定：``domain`` 子包使本模块比迁移前深一级，
    因此这里必须是 ``parents[3]``，否则基准目录会停在 ``src`` 下。

    ``parents[3]`` 只在**源码检出**（含 editable 安装）里等于仓库根；装成普通 wheel 后
    本文件位于 ``<venv>/lib/python3.X/blogfeeds/domain/config.py``，推算结果是
    ``<venv>/lib/python3.X`` —— 它**存在**，因此 :meth:`Settings.from_env` 的"存在即可"
    检查会接受它，随后 ``blogfeeds fetch`` 会往 ``<venv>/lib/…/data/`` 写库。
    因此推断结果必须过 :func:`require_project_root`：不像仓库根就抛 :class:`ConfigError`
    并点名 ``BLOG_FEEDS_BASE_DIR``，而不是把猜错的路径静默传下去。

    Raises:
        ConfigError: 推算出的目录不具备仓库根特征（典型：wheel 安装）。
    """
    return require_project_root(Path(__file__).resolve().parents[3])


def legacy_sources_dir(base_dir: Path) -> Path:
    """返回信源 Markdown 数据目录（各个 ``{folder}/index.md`` 所在处）。

    历史布局把 ``{folder}/…`` 直接放在数据根目录下；P2-A 之后整目录归档到
    ``legacy/sources/``。根目录下仍存在信源目录时（迁移前布局、测试 fixture、
    ``scripts/reproduce_p0.py`` 复制出的工作区）以根目录为准，否则用 ``legacy/sources``。

    Args:
        base_dir: 数据根目录（``Settings.base_dir``）。

    Returns:
        含信源目录的路径；两处都没有时返回 ``base_dir`` 本身（调用方会读到空列表）。
    """
    base = Path(base_dir)
    if any((entry / "index.md").is_file() for entry in base.iterdir() if entry.is_dir()):
        return base
    legacy_sources = base / LEGACY_ROOT / LEGACY_SOURCES_SUBDIR
    return legacy_sources if legacy_sources.is_dir() else base


def has_daily_summaries(scan_dir: Path) -> bool:
    """回答"这个根有没有可建内容"：至少有一份 ``{folder}/Daily/summary_*.md`` 吗。

    :func:`legacy_scan_dir`（决定读哪里）与 ``combined.collect_summaries`` /
    ``index.collect_blogs``（真的去读）都调它，因此三者不可能对同一个根给出不同答案。

    不能用"目录是否存在"当判据：一次成功的 ``--build-raw`` 会**创建** ``data/exports``，
    但只写入 ``index.json`` 与 ``combined_raw_*.md``，不含任何 ``{folder}/Daily/``。
    按存在判断的话，同一条命令第二次执行就会选中这个空目录、两个 builder 全部跳过、
    退出码 3 —— "文档里写着能跑"的命令第二次就失败，看起来像仓库坏了。

    Args:
        scan_dir: 候选扫描根（不存在也接受）。

    Returns:
        至少有一份 ``{folder}/Daily/summary_*.md`` 时为 ``True``。
    """
    base = Path(scan_dir)
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        try:
            if any(path.is_file() for path in (entry / "Daily").glob("summary_*.md")):
                return True
        except OSError:  # pragma: no cover - 读不到的目录按"没有"处理
            continue
    return False


def legacy_scan_dir(base_dir: Path) -> Path:
    """legacy Markdown 流水线的**读取**根目录（``{folder}/Daily/summary_*.md`` 所在处）。

    正常运行时产物写在 :attr:`Settings.exports_dir`（``{base_dir}/data/exports``），因此只要
    那里面**确实有** ``{folder}/Daily/summary_*.md`` 就优先（判据见
    :func:`has_daily_summaries`）；否则退回 :func:`legacy_sources_dir` 的结果（该函数自己
    还会处理迁移前布局与测试 fixture）。两处都没有 summary 时退回的是信源数据目录本身，
    两个 builder 都会跳过 → ``--build-raw`` 退出码 3。

    Args:
        base_dir: 数据根目录（``Settings.base_dir``）。

    Returns:
        combined/index 应当扫描的目录。
    """
    exports = Path(base_dir) / EXPORTS_DIR
    if has_daily_summaries(exports):
        return exports
    return legacy_sources_dir(base_dir)


def legacy_asset_path(base_dir: Path, name: str) -> Path:
    """返回根目录历史产物（``feeds.opml`` / ``index.json`` 等）的当前路径。

    ``legacy/{name}`` 存在时用它，否则退回 ``{base_dir}/{name}``（迁移前布局与测试 fixture）。

    Args:
        base_dir: 数据根目录。
        name: 资产文件名，例如 ``"feeds.opml"``。

    Returns:
        该资产当前所在路径（不保证存在）。
    """
    base = Path(base_dir)
    legacy_path = base / LEGACY_ROOT / name
    return legacy_path if legacy_path.is_file() else base / name
