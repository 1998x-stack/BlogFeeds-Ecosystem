"""``scripts/audit_repository.py`` 的行为测试（只读仓库 inventory 审计）。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``scripts/`` 不是包，按文件名直接导入被审计脚本
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from audit_repository import (  # noqa: E402
    FileRecord,
    _write_csv,
    build_report,
    find_generated_reports,
    scan,
)


def test_scan_classifies_known_paths(tmp_path: Path) -> None:
    (tmp_path / "src/blogfeeds").mkdir(parents=True)
    (tmp_path / "src/blogfeeds/cli.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/gotchas.md").write_text("# g\n", encoding="utf-8")
    records = {r.path: r for r in scan(tmp_path)}
    assert records["src/blogfeeds/cli.py"].category == "SOURCE"
    assert records["docs/gotchas.md"].category == "DOC"


def test_blog_data_directory_files_are_legacy_not_unknown(tmp_path: Path) -> None:
    blog = tmp_path / "example.com"
    (blog / "Daily").mkdir(parents=True)
    (blog / "index.md").write_text("# example.com\n", encoding="utf-8")
    (blog / "Daily/summary_2026-06-19.md").write_text("- a\n", encoding="utf-8")
    (blog / "crawler.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "stray.xyz").write_text("?", encoding="utf-8")
    records = {r.path: r for r in scan(tmp_path)}
    assert records["example.com/index.md"].status == "LEGACY"
    assert records["example.com/Daily/summary_2026-06-19.md"].status == "LEGACY"
    assert records["example.com/crawler.py"].status == "LEGACY"
    assert records["stray.xyz"].status == "UNKNOWN"  # 仍须保留 UNKNOWN 兜底


def test_blog_data_file_is_legacy_even_when_referenced(tmp_path: Path) -> None:
    blog = tmp_path / "example.com"
    blog.mkdir()
    (blog / "index.md").write_text("# example.com\n", encoding="utf-8")
    (blog / "crawler.py").write_text("print(1)\n", encoding="utf-8")
    # 被历史开发记录提及的抓取脚本仍是历史数据，不能因此算作“在用代码”
    (tmp_path / "开发记录.md").write_text("见 example.com/crawler.py\n", encoding="utf-8")
    records = {r.path: r for r in scan(tmp_path)}
    assert records["example.com/crawler.py"].references == 1
    assert records["example.com/crawler.py"].status == "LEGACY"


def test_generated_inventory_reports_are_excluded_and_listed(tmp_path: Path) -> None:
    evidence = tmp_path / "docs/evidence/P2"
    evidence.mkdir(parents=True)
    (evidence / "inventory-before.json").write_text('{"path": "b.py"}\n', encoding="utf-8")
    (evidence / "inventory-before.csv").write_text("path\nb.py\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("x = 1\n", encoding="utf-8")
    records = scan(tmp_path)
    refs = {r.path: r.references for r in records}
    report = build_report(records, refs, find_generated_reports(tmp_path))
    assert [r.path for r in records] == ["b.py"]  # 自生成报告不参与盘点
    assert records[0].references == 0  # 也不会被报告文本“自己作证”成 ACTIVE
    assert report["excluded_generated"] == [
        "docs/evidence/P2/inventory-before.csv",
        "docs/evidence/P2/inventory-before.json",
    ]


def test_scan_detects_duplicates_and_empty_files(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    report = build_report(scan(tmp_path), {})
    assert [sorted(g) for g in report["duplicates"]] == [["a.py", "b.py"]]
    assert report["empty_files"] == ["empty.py"]
    assert report["excluded_generated"] == []  # 没有自生成报告时也给空列表


def test_csv_report_uses_lf_line_endings(tmp_path: Path) -> None:
    """CSV 报告必须与全仓 LF 约定一致（``csv`` 默认是 ``\\r\\n``）。"""
    record = FileRecord(
        path="a.py",
        category="SOURCE",
        size_bytes=6,
        sha256="0" * 64,
        status="ACTIVE",
        references=0,
        migration_target="",
        recommended_action="keep",
        reason="test",
    )
    out = tmp_path / "inv.csv"
    _write_csv(out, [record])
    assert b"\r" not in out.read_bytes()
    assert out.read_text(encoding="utf-8").splitlines()[0].startswith("path,")
