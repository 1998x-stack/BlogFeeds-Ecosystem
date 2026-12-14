"""迁移 SQL 的逐语句切分（BF-DB-001 的执行器配套）。

为什么不能 ``sql.split(";")``
--------------------------
迁移文件里合法出现分号的地方不止"语句边界"：字符串字面量（``'a;b'``）、``--`` 行注释、
``/* */`` 块注释，以及 ``CREATE TRIGGER ... BEGIN ... END;`` 的触发器**体**。按分号硬切会把
触发器拆成几条不完整语句，执行时才报 ``incomplete input``——而那时事务已经开始写了。
所以这里是一个逐字符状态机，只在**顶层**分号处切。

迁移文件允许的语法（本模块是唯一权威）
------------------------------------
1. 语句之间用顶层分号分隔；空语句（只有空白/注释）丢弃，语句内的注释原样保留。
2. 引号：``'…'``（``''`` 转义）、``"…"``（``""`` 转义）、`` `…` ``、``[ … ]``；
   引号内一律不切、不识别注释。
3. 注释：``--`` 到行尾、``/* … */``（不支持嵌套块注释）。
4. ``CREATE [TEMP] TRIGGER``：``BEGIN`` 与其配套 ``END`` 之间的分号不切；体内的
   ``CASE … END`` 由 ``CASE`` 计数抵消，不会被误当触发器体结束。
5. **不允许**事务控制语句（``BEGIN`` / ``COMMIT`` / ``ROLLBACK`` / ``SAVEPOINT`` / ``RELEASE``，
   作为语句的第一个关键字出现即拒绝）：事务边界由
   :meth:`blogfeeds.storage.database.Database.migrate` 独占，迁移语句与它自己的
   ``schema_migrations`` 行必须在同一个事务里。也正因为如此，迁移文件里不会出现语句级的
   ``BEGIN``，"``BEGIN`` 只可能是触发器体起点"这个前提才成立。
6. **不允许**把 ``BEGIN`` / ``END`` / ``CASE`` 当作未加引号的标识符（作为关键字使用没问题，
   用作列名请加引号，例如 ``"begin"``）。

不做的：不解析 SQL 语法树、不重排语句、不改写语句内容（注释与缩进保持原样）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

#: 引号起始符 -> 对应结束符
_QUOTE_CLOSERS: Dict[str, str] = {"'": "'", '"': '"', "`": "`", "[": "]"}

#: 语句首关键字落在其中即视为事务控制语句（会破坏执行器独占的事务边界）
_TRANSACTION_CONTROL = frozenset({"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE"})


def _skip_quoted(sql: str, start: int) -> int:
    """返回从 ``start``（指向起始引号）开始的引号片段结束后的下标。

    未闭合的引号返回 ``len(sql)``：切分器不假装能修好它，让 SQLite 自己报语法错误。
    """
    opener = sql[start]
    closer = _QUOTE_CLOSERS[opener]
    index = start + 1
    length = len(sql)
    while index < length:
        if sql[index] == closer:
            doubled = closer != "]" and index + 1 < length and sql[index + 1] == closer
            if doubled:  # ``''`` / ``""`` 是转义后的引号字符
                index += 2
                continue
            return index + 1
        index += 1
    return length


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char in "_$"


def _skip_literal(sql: str, start: int) -> Optional[int]:
    """``start`` 处是引号或注释时返回该片段结束后的下标；是普通代码字符时返回 ``None``。"""
    char = sql[start]
    if char in _QUOTE_CLOSERS:
        return _skip_quoted(sql, start)
    if char == "-" and sql.startswith("--", start):
        newline = sql.find("\n", start)
        return len(sql) if newline < 0 else newline
    if char == "/" and sql.startswith("/*", start):
        closing = sql.find("*/", start + 2)
        return len(sql) if closing < 0 else closing + 2
    return None


def _advance_trigger_state(
    word: str, trigger_body: int, case_depth: int, waiting_trigger: bool
) -> Tuple[int, int, bool]:
    """按关键字推进"是否在触发器体内"的状态，返回 ``(体内层数, CASE 层数, 待遇 BEGIN)``。"""
    if word == "TRIGGER":
        return trigger_body, case_depth, True
    if word == "BEGIN":
        if waiting_trigger:
            return trigger_body + 1, case_depth, False
    elif word == "CASE":
        if trigger_body:
            return trigger_body, case_depth + 1, waiting_trigger
    elif word == "END":
        if case_depth:
            return trigger_body, case_depth - 1, waiting_trigger
        if trigger_body:
            return trigger_body - 1, case_depth, waiting_trigger
    return trigger_body, case_depth, waiting_trigger


def split_sql_statements(sql: str) -> List[str]:
    """把迁移脚本切成可逐条执行的语句（只在**顶层**分号处切）。

    Args:
        sql: 迁移文件按 utf-8 解码后的全文。

    Returns:
        非空语句列表；顺序与文件一致，每条语句内部不含顶层分号。

    Raises:
        ValueError: 脚本里出现事务控制语句（见模块 docstring 第 5 条）。
    """
    statements: List[str] = []
    buffer: List[str] = []
    first_word: Optional[str] = None
    trigger_body = 0  # CREATE TRIGGER 体中 BEGIN…END 的嵌套层数
    case_depth = 0  # 触发器体内 CASE…END 的嵌套层数
    waiting_trigger = False  # 当前语句是 CREATE TRIGGER，还没遇到体的 BEGIN
    index = 0
    length = len(sql)
    while index < length:
        literal_end = _skip_literal(sql, index)
        if literal_end is not None:
            buffer.append(sql[index:literal_end])
            index = literal_end
            continue
        char = sql[index]
        if char.isalpha() or char == "_":
            word_end = index + 1
            while word_end < length and _is_word_char(sql[word_end]):
                word_end += 1
            word = sql[index:word_end].upper()
            if first_word is None:
                first_word = word
            trigger_body, case_depth, waiting_trigger = _advance_trigger_state(
                word, trigger_body, case_depth, waiting_trigger
            )
            buffer.append(sql[index:word_end])
            index = word_end
            continue
        if char == ";" and not trigger_body:
            _emit(statements, buffer, first_word)
            buffer, first_word, waiting_trigger = [], None, False
            index += 1
            continue
        buffer.append(char)
        index += 1
    _emit(statements, buffer, first_word)
    return statements


def _emit(statements: List[str], buffer: List[str], first_word: Optional[str]) -> None:
    """把累积的缓冲收尾成一条语句（空缓冲丢弃，事务控制语句拒绝）。"""
    statement = "".join(buffer).strip()
    if not statement:
        return
    if first_word in _TRANSACTION_CONTROL:
        raise ValueError("迁移文件不得包含事务控制语句 %s：事务边界由迁移执行器独占" % first_word)
    statements.append(statement)
