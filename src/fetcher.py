"""
Pluggable Fetcher interface + registry.

Each fetcher implements BaseFetcher and registers via @register_fetcher.
The orchestrator chains fetchers in priority order.
"""

from abc import ABC, abstractmethod
from typing import Optional

# Registry: name -> FetcherClass
_FETCHERS: dict[str, type['BaseFetcher']] = {}


def register_fetcher(name: str):
    """Decorator to register a fetcher implementation."""
    def wrapper(cls):
        _FETCHERS[name] = cls
        cls.fetcher_name = name
        return cls
    return wrapper


def get_fetcher(name: str) -> Optional[type['BaseFetcher']]:
    return _FETCHERS.get(name)


def list_fetchers() -> dict[str, type['BaseFetcher']]:
    return dict(_FETCHERS)


class FetchResult:
    """Result from a fetch attempt."""

    __slots__ = ('content', 'fetcher', 'success')

    def __init__(self, content: Optional[str], fetcher: str, success: bool = False):
        self.content = content
        self.fetcher = fetcher
        self.success = success

    @classmethod
    def ok(cls, content: str, fetcher: str = "unknown"):
        return cls(content, fetcher, success=True)

    @classmethod
    def fail(cls, fetcher: str = "unknown"):
        return cls(None, fetcher, success=False)


class BaseFetcher(ABC):
    """Base class for all fetch strategies."""

    fetcher_name = "base"

    @abstractmethod
    def fetch(self, url: str) -> FetchResult:
        """
        Attempt to fetch the given URL.
        Must be thread-safe (or called sequentially).
        """
        ...

    @classmethod
    def description(cls) -> str:
        """Human-readable description of this strategy."""
        return cls.__doc__ or cls.fetcher_name
