"""结构化日志。

约定：
  * 日志一律写 **stderr**，stdout 只承载 CLI 的人类可读输出，便于管道/测试分离。
  * 支持 ``text`` 与 ``json`` 两种格式；json 供 CI 与机器消费。
  * 记录字段统一用 key=value（text）或扁平 JSON（json），便于 grep 与聚合。
  * **绝不**记录凭据：凭据以 :class:`blogfeeds.domain.config.Secret` 传递，
    其 ``str/repr`` 恒为 ``***``。
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict, Optional

LOGGER_NAME = "blogfeeds"

_RESERVED = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
)


class _KeyValueFormatter(logging.Formatter):
    """人类可读：``2026-01-01T00:00:00+08:00 INFO  run.start date=2026-01-01``。"""

    def format(self, record: logging.LogRecord) -> str:
        base = "%(asctime)s %(levelname)-7s %(message)s" % {
            "asctime": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "levelname": record.levelname,
            "message": record.getMessage(),
        }
        extra = _extras(record)
        if extra:
            base += " " + " ".join("%s=%s" % (k, _fmt(v)) for k, v in extra.items())
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


class _JsonFormatter(logging.Formatter):
    """机器可读：每行一个 JSON 对象。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        payload.update({k: _jsonable(v) for k, v in _extras(record).items()})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _extras(record: logging.LogRecord) -> Dict[str, Any]:
    return {
        k: v for k, v in record.__dict__.items() if k not in _RESERVED and not k.startswith("_")
    }


def _fmt(value: Any) -> str:
    text = str(value)
    return '"%s"' % text if " " in text else text


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def configure(level: str = "INFO", fmt: str = "text", stream: Optional[Any] = None) -> None:
    """配置根 logger。重复调用是幂等的（会替换已有 handler）。"""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(_JsonFormatter() if fmt == "json" else _KeyValueFormatter())
    logger.addHandler(handler)


# 日志名是稳定标识符，可能恰好与当前模块同名；不要用日志名反推源码位置。
# 它们沿用移动前的名字（改名会改变日志输出），所以 ``db`` / ``ingest`` / ``core`` / ``acquisition``
# 这类后缀既不保证与今天的模块路径一致，也不因为一致就更可信：拿它当路径依据会读错源码。
def get_logger(suffix: str = "") -> logging.Logger:
    """返回子 logger，名字恒为 ``LOGGER_NAME`` + ``"." + suffix``。

    例：``get_logger("cli")`` 得到 ``blogfeeds.cli``。

    后缀是日志标识符而不是模块路径（见上方注释），不要据此定位源码文件。
    """
    return logging.getLogger("%s.%s" % (LOGGER_NAME, suffix) if suffix else LOGGER_NAME)
