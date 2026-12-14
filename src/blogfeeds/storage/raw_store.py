"""原始响应内容寻址存储（``data/raw/<sha256>.xml``）。

约定
----
* 文件名 = 内容的 SHA-256（十六进制），因此同一内容只存一份；
* 原子写（临时文件 + ``os.replace``），中断不会留下半截文件；
* 数据库只存 ``content_hash`` 引用与字节数，不存正文；
* :meth:`RawObjectStore.find_orphans` 用于发现"文件存在但库里没引用"的孤儿文件。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from pathlib import Path
from typing import List, Set

from ..runtime.logging import get_logger

logger = get_logger("db.raw")

#: 默认相对仓库根；.gitignore 已忽略 data/
DEFAULT_RAW_DIR_RELPATH = Path("data") / "raw"


class RawObjectStore:
    """按内容寻址保存原始 Feed 响应。

    Args:
        root: 存储根目录。
        max_files: 单次运行写入上限（防止异常情况下写爆磁盘）；None 表示不限。
    """

    def __init__(self, root: Path, max_files: int | None = None) -> None:
        self.root = Path(root)
        self.max_files = max_files
        self._written = 0

    def path_for(self, content_hash: str) -> Path:
        """返回内容对应的文件路径（按前两位分桶，避免单目录文件过多）。"""
        return self.root / content_hash[:2] / ("%s.xml" % content_hash)

    def exists(self, content_hash: str) -> bool:
        return self.path_for(content_hash).is_file()

    def put(self, payload: bytes, content_hash: str | None = None) -> str:
        """保存内容，返回 SHA-256。

        Args:
            payload: 原始字节。
            content_hash: 已知哈希（避免重复计算）；必须与内容一致。

        Returns:
            十六进制 SHA-256。

        Raises:
            ValueError: 传入的 ``content_hash`` 与实际内容不符。
        """
        digest = hashlib.sha256(payload).hexdigest()
        if content_hash is not None and content_hash != digest:
            raise ValueError("content_hash 与内容不一致")
        if self.max_files is not None and self._written >= self.max_files:
            logger.warning("raw.cap_reached", extra={"cap": self.max_files})
            return digest
        target = self.path_for(digest)
        if target.is_file():
            return digest  # 内容已存在：不重复写
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".%s." % digest, suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            Path(tmp).replace(target)
            self._written += 1
        finally:
            if Path(tmp).exists():  # pragma: no cover - 清理失败不影响主流程
                with contextlib.suppress(OSError):
                    Path(tmp).unlink()
        return digest

    def read(self, content_hash: str) -> bytes:
        """读取已存内容；不存在则抛 ``FileNotFoundError``。"""
        return self.path_for(content_hash).read_bytes()

    def verify(self, content_hash: str) -> bool:
        """校验文件内容与其文件名（哈希）一致。"""
        path = self.path_for(content_hash)
        if not path.is_file():
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == content_hash

    def find_orphans(self, referenced: Set[str]) -> List[Path]:
        """返回磁盘上存在、但数据库没有引用的文件。"""
        if not self.root.is_dir():
            return []
        orphans: List[Path] = []
        for path in sorted(self.root.rglob("*.xml")):
            if path.stem not in referenced:
                orphans.append(path)
        return orphans

    def total_bytes(self) -> int:
        if not self.root.is_dir():
            return 0
        return sum(p.stat().st_size for p in self.root.rglob("*.xml"))
