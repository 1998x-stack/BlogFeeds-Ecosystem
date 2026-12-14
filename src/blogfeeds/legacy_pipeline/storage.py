"""原子写入与 Feed 条目提取。

为什么必须原子写
----------------
历史产物（``index.json`` / ``combined_raw_{date}.md``）是仓库的核心数据资产。
旧实现直接 ``open(path, "w")`` 覆盖写，进程在写入过程中被中断就会留下截断文件，
且"参数错误但流程照跑"时会用空数据覆盖历史。这里统一改为
``临时文件 + os.replace``（同目录，保证同一文件系统上的原子替换）。
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import List, Optional

from ..domain.errors import StorageError
from ..domain.models import FeedEntry
from ..runtime.logging import get_logger

logger = get_logger("storage")


def atomic_write_text(path: Path, text: str) -> Path:
    """原子地把 ``text`` 写入 ``path``。

    Raises:
        StorageError: 目录不可写或替换失败。
    """
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StorageError("无法创建目录 %s: %s" % (path.parent, exc)) from exc

    fd = -1
    tmp_path: Optional[str] = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=".%s." % path.name, suffix=".tmp", dir=str(path.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = -1  # 所有权已转移给 handle
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp_path).replace(path)
        tmp_path = None
        return path
    except OSError as exc:
        raise StorageError("写入 %s 失败: %s" % (path, exc)) from exc
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        if tmp_path and Path(tmp_path).exists():
            # 清理失败不应掩盖主错误
            with contextlib.suppress(OSError):  # pragma: no cover
                Path(tmp_path).unlink()


def render_summary(folder: str, run_date: str, entries: List[FeedEntry]) -> str:
    """渲染 ``Daily/summary_{date}.md`` 的内容。"""
    title = folder.replace("_", " ").title()
    lines = ["# %s Daily Summary - %s" % (title, run_date), ""]
    if entries:
        lines.extend(entry.as_markdown() for entry in entries)
    else:
        lines.append("*No new entries found.*")
    lines.append("")
    return "\n".join(lines)


def count_summary_entries(path: Path) -> int:
    """统计一份 summary 文件里的条目行数（供 index.json 使用）。"""
    try:
        with path.open(encoding="utf-8") as handle:
            return sum(1 for line in handle if line.startswith("- ["))
    except OSError:
        return 0
