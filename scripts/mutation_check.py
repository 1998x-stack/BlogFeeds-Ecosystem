#!/usr/bin/env python3
"""变异验证（mutation check）：证明回归测试真的能抓住对应缺陷。

对每个 P0 缺陷，把修复代码"改回缺陷状态"，运行对应回归测试，
预期该测试 **FAIL**；随后恢复代码，再跑一次确认 **PASS**。

这是"测试通过"之外更强的一类证据：证明测试不是摆设。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

REPO = Path(__file__).resolve().parents[1]

#: (缺陷编号, 说明, 文件, 原文, 变异后, 目标测试)
MUTATIONS: List[Tuple[str, str, str, str, str, str]] = [
    (
        "D1",
        "DirectFetcher 构造参数不匹配",
        "src/blogfeeds/acquisition/fetchers/direct.py",
        "def __init__(self, settings: Settings, session: Optional[Any] = None) -> None:",
        "def __init__(self, session: Optional[Any] = None) -> None:  # mutated",
        "tests/test_fetchers.py::test_every_registered_fetcher_shares_one_constructor_signature",
    ),
    (
        "D2",
        "Session 未被关闭",
        "src/blogfeeds/legacy_pipeline/core.py",
        "async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:",
        "session = aiohttp.ClientSession(timeout=timeout, headers=headers)  # mutated: no close",
        "tests/test_fetchers.py::test_exactly_one_session_per_run_and_it_is_closed",
    ),
    (
        "D3",
        "保存时忽略 run_date",
        "src/blogfeeds/legacy_pipeline/core.py",
        "path = settings.summary_path(source.folder, date)",
        "path = settings.summary_path(source.folder, today_in_beijing())  # mutated",
        "tests/test_date_and_stats.py::test_summary_file_uses_requested_date",
    ),
    (
        "D4",
        "不校验 fetcher 链名称",
        "src/blogfeeds/acquisition/fetcher.py",
        """    unknown = [n for n in names if n not in known]""",
        """    unknown = []  # mutated: 不校验未知名称""",
        "tests/test_cli_contract.py::test_invalid_arguments_exit_usage_error",
    ),
    (
        "D8",
        "统计最新一份 summary 而非请求日期",
        "src/blogfeeds/legacy_pipeline/index.py",
        """            storage.count_summary_entries(daily_dir / ("summary_%s.md" % run_date))""",
        """            storage.count_summary_entries(
                daily_dir / ("summary_%s.md" % dates[-1])
            )  # mutated: 取最新""",
        "tests/test_date_and_stats.py::test_index_stats_are_bound_to_requested_date",
    ),
    (
        "D9",
        "确定性模式下仍用墙钟",
        "src/blogfeeds/legacy_pipeline/index.py",
        "    if settings.deterministic:",
        "    if False:  # mutated",
        "tests/test_idempotency.py::test_deterministic_index_bytes_are_stable",
    ),
    (
        "D5",
        "损坏 Feed 仍算成功（忽略解析器告警）",
        "src/blogfeeds/acquisition/feedparse.py",
        "    if inspection.malformed and strict:",
        "    if False:  # mutated: 忽略 bozo",
        "tests/test_feed_validation.py::test_truncated_feed_is_malformed_and_fails",
    ),
    (
        "D6",
        "HTTP 错误响应仍算成功（不看状态码）",
        "src/blogfeeds/acquisition/feedparse.py",
        """    if 200 <= code < 300:
        return None
    return FetchStatus.HTTP_ERROR""",
        """    return None  # mutated: 不看 HTTP 状态码""",
        "tests/test_curl_transport.py::test_proxy_curl_reports_http_error_for_404",
    ),
    (
        "D7",
        "合法空 Feed 仍算失败",
        "src/blogfeeds/domain/models.py",
        "SUCCESS_STATUSES = frozenset("
        "{FetchStatus.OK, FetchStatus.EMPTY, FetchStatus.NOT_MODIFIED})",
        "SUCCESS_STATUSES = frozenset({FetchStatus.OK})  # mutated",
        "tests/test_feed_validation.py::test_valid_empty_feed_is_success_not_failure",
    ),
]


def run_test(test_id: str) -> Tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", test_id, "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    tail = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    return proc.returncode, tail[-1] if tail else ""


def main() -> int:
    failures = 0
    print("%-4s %-32s %-26s %s" % ("#", "变异（重新引入缺陷）", "期望", "实际"))
    print("-" * 96)
    for code, label, rel, original, mutated, test_id in MUTATIONS:
        path = REPO / rel
        backup = path.read_text(encoding="utf-8")
        if original not in backup:
            print("%-4s %-32s %-26s %s" % (code, label, "FAIL(变异未生效)", "原文未找到"))
            failures += 1
            continue
        try:
            path.write_text(backup.replace(original, mutated, 1), encoding="utf-8")
            rc_mutated, tail_mutated = run_test(test_id)
        finally:
            path.write_text(backup, encoding="utf-8")
        rc_restored, tail_restored = run_test(test_id)

        ok = rc_mutated != 0 and rc_restored == 0
        print(
            "%-4s %-32s %-26s mutated_rc=%s restored_rc=%s  %s"
            % (code, label, "FAIL -> PASS", rc_mutated, rc_restored, "OK" if ok else "BROKEN")
        )
        print("      变异后: %s" % tail_mutated)
        print("      恢复后: %s" % tail_restored)
        if not ok:
            failures += 1

    print()
    if failures:
        print("变异验证未通过：%d 项" % failures)
        return 1
    print("变异验证通过：%d 项缺陷全部能被对应回归测试捕获" % len(MUTATIONS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
