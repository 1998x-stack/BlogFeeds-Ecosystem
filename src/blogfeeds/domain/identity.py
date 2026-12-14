"""文章身份的领域规则（P2-B Task 2 / gotchas G35）。

一条 Feed 条目的身份只能来自两处：**同信源内的 ``external_id``**（GUID/ID）或**可用的
URL**（保守规范化后的 ``canonical_url``）。两者都缺时条目只有标题——

* 标题**不是**身份：按标题合并会把"每周回顾""Weekly Roundup"这类同名不同文的条目并成一
  篇，是比重复更严重的错误（见 ``acquisition/normalize.py`` 的禁止项）；
* 也不能"先生成一条以后再说"：``articles`` 的 ``UNIQUE (source_id, canonical_url)`` 在
  SQLite 里把多个 NULL 视为互不相同，于是这种"以后再说"的行**每轮都会多插一条**
  （gotchas G35 的实测：同一份只有标题的 Feed 连抓三轮 -> 3 篇文章、0 条身份别名）。

所以本模块给出的结论是**拒绝建行**：:func:`resolve_identity_keys` 在两个键都缺时抛
:class:`~blogfeeds.domain.errors.IncompleteIdentityError`，由 :meth:`Repository.ingest_source`
逐条捕获、计数为 ``skipped_no_identity``（:data:`SKIPPED_NO_IDENTITY`）并继续处理同源其余条目。

刻意不做的事：不按标题判重、不用内容指纹冒充身份（内容相同 ≠ 同一篇）、不从标题猜 URL。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..acquisition.normalize import canonicalize_url
from .errors import IncompleteIdentityError

#: 报告/``crawl_runs.failure_categories`` 里"无身份被跳过"的键名（唯一拼写）。
SKIPPED_NO_IDENTITY = "skipped_no_identity"


@dataclass(frozen=True)
class IdentityKeys:
    """一条候选在**同一信源作用域内**可用的身份键。

    Attributes:
        external_id: 去空白后的 GUID/ID；空串视同缺失。
        canonical_url: 保守规范化（去 fragment、小写 scheme/host、保留 query）后的 URL；
            非 http(s)（例如 ``"#"``、``"tag:..."``）视同缺失。
    """

    external_id: Optional[str]
    canonical_url: Optional[str]


def resolve_identity_keys(*, external_id: Optional[str], url: Optional[str]) -> IdentityKeys:
    """把候选的原始字段收敛成可用身份键（纯函数，无 IO）。

    Args:
        external_id: Feed 提供的 GUID/ID（可为 None）。
        url: 候选的链接（可为 None；``"#"`` 这类占位值会被 :func:`canonicalize_url` 折成 None）。

    Returns:
        :class:`IdentityKeys`（至少有一个键非空）。

    Raises:
        IncompleteIdentityError: 两个键都缺。**不要**在调用方用标题兜底——见模块 docstring。
    """
    identity = (external_id or "").strip() or None
    canonical = canonicalize_url(url)
    if identity is None and canonical is None:
        raise IncompleteIdentityError(
            "条目既没有可信 external_id 也没有可用 URL，无法建立稳定身份"
            "（不得用标题当身份，见 gotchas G35）"
        )
    return IdentityKeys(external_id=identity, canonical_url=canonical)
