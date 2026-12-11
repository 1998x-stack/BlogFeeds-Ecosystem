"""Fetcher 接口与注册表。

接口约定
--------
* ``fetch`` 是 **async** 方法：HTTP 抓取天然异步，同步编排会让 session
  生命周期无法正确管理（P0 缺陷 D1/D2 的根因）。
* fetcher 只负责"取字节 + 报告传输层结论"，**不写盘、不解析业务语义**之外的判断。
* fetcher 一律由 :func:`build_chain` 用统一签名 ``(settings, session)`` 构造，
  构造函数参数不允许自定义（避免再次出现"装配参数不匹配"）。
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Type

from .config import Settings
from .errors import CliUsageError
from .log import get_logger

logger = get_logger("fetcher")

if TYPE_CHECKING:  # pragma: no cover
    FetcherClass = Type["BaseFetcher"]
else:  # pragma: no cover - 运行期仅为标注用途
    FetcherClass = type

#: 名称 -> Fetcher 类（注册顺序即默认链路顺序）
_FETCHERS: Dict[str, FetcherClass] = {}

#: 是否已完成"导入 fetchers 子包触发注册"这一步（用 dict 承载，避免 global 赋值）
_STATE = {"loaded": False}


def ensure_fetchers_loaded() -> None:
    """导入 :mod:`blogfeeds.fetchers` 以触发 ``@register_fetcher`` 注册。

    采用惰性导入而非在包 ``__init__`` 中导入，避免 ``fetcher`` <-> ``fetchers``
    的循环依赖，同时让 ``import blogfeeds`` 不必拉起 aiohttp。
    """
    if _STATE["loaded"]:
        return
    from . import fetchers  # noqa: F401  (导入即注册)

    _STATE["loaded"] = True


def register_fetcher(name: str) -> Any:
    """注册 fetcher 实现的装饰器。"""

    def wrapper(cls: Any) -> Any:
        cls.fetcher_name = name
        _FETCHERS[name] = cls
        return cls

    return wrapper


def list_fetchers() -> Dict[str, FetcherClass]:
    """返回 ``{name: cls}`` 的副本（保持注册顺序）。"""
    ensure_fetchers_loaded()
    return dict(_FETCHERS)


def get_fetcher(name: str) -> Optional[FetcherClass]:
    ensure_fetchers_loaded()
    return _FETCHERS.get(name)


class FetchResult:
    """一次抓取尝试的结果。

    ``success`` 表示"传输层拿到可用内容"，不表示"内容一定是合法 Feed"——
    后者由 :mod:`blogfeeds.storage` 的条目提取判定，P0 契约 PR 会将其统一到
    显式状态模型（见 docs/gotchas.md）。
    """

    __slots__ = ("content", "detail", "fetcher", "success")

    def __init__(
        self,
        content: Optional[str],
        fetcher: str,
        success: bool = False,
        detail: str = "",
    ) -> None:
        self.content = content
        self.fetcher = fetcher
        self.success = success
        self.detail = detail

    @classmethod
    def ok(cls, content: str, fetcher: str = "unknown", detail: str = "") -> FetchResult:
        return cls(content, fetcher, success=True, detail=detail)

    @classmethod
    def fail(cls, fetcher: str = "unknown", detail: str = "") -> FetchResult:
        return cls(None, fetcher, success=False, detail=detail)

    def __repr__(self) -> str:
        return "<FetchResult %s success=%s detail=%r>" % (self.fetcher, self.success, self.detail)


class BaseFetcher(ABC):
    """所有抓取策略的基类。"""

    fetcher_name = "base"

    def __init__(self, settings: Settings, session: Any = None) -> None:
        self.settings = settings
        self.session = session

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        """该策略在当前配置下是否可用（不可用则链路跳过，不算失败）。"""
        return True

    @abstractmethod
    async def fetch(self, url: str) -> FetchResult:
        """抓取 ``url``。实现必须自行捕获异常并返回 FetchResult。"""
        raise NotImplementedError

    @classmethod
    def description(cls) -> str:
        doc = inspect.getdoc(cls) or ""
        return doc.splitlines()[0] if doc else cls.fetcher_name


def validate_chain_names(names: Sequence[str]) -> List[str]:
    """校验链路名称，未知名称抛 :class:`CliUsageError`（退出码 2）。"""
    known = list_fetchers()
    unknown = [n for n in names if n not in known]
    if unknown:
        raise CliUsageError("未知 fetcher: %s（可用: %s）" % (", ".join(unknown), ", ".join(known)))
    if not names:
        raise CliUsageError("抓取链路为空：%s" % ", ".join(known))
    return list(names)


def build_chain(
    settings: Settings,
    session: Any = None,
    names: Optional[Sequence[str]] = None,
) -> List[BaseFetcher]:
    """按名称实例化 fetcher 链。

    Raises:
        CliUsageError: 名称未知或链路为空。
    """
    resolved = list(names) if names else list(list_fetchers())
    validate_chain_names(resolved)
    chain: List[BaseFetcher] = []
    for name in resolved:
        cls = _FETCHERS[name]
        if not cls.is_available(settings):
            logger.debug("fetcher.unavailable", extra={"fetcher": name})
            continue
        chain.append(cls(settings=settings, session=session))
    return chain


def default_chain_names() -> List[str]:
    """默认链路（注册顺序）。"""
    return list(list_fetchers())


def describe_fetchers(settings: Optional[Settings] = None) -> List[Mapping[str, str]]:
    """返回 fetcher 清单（供 --list-fetchers 与文档使用）。"""
    rows: List[Mapping[str, str]] = []
    for name, cls in list_fetchers().items():
        available = "yes" if (settings is None or cls.is_available(settings)) else "no"
        rows.append({"name": name, "available": available, "description": cls.description()})
    return rows
