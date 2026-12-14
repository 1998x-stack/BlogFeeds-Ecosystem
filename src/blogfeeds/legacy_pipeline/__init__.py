"""旧 Markdown 产物流水线：``core`` 编排、``combined``/``index`` 汇总、``storage`` 原子写。

本包只服务历史产物格式（summary.md / combined_raw.md / index.json），
与 SQLite 持久化无关；新能力不得写入本包。
"""

from __future__ import annotations
