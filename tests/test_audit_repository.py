"""``scripts/audit_repository.py`` 的行为测试（只读仓库 inventory 审计）。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
# ``scripts/`` 不是包，按文件名直接导入被审计脚本
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from audit_repository import build_report, scan  # noqa: E402


def test_scan_classifies_known_paths(tmp_path: Path) -> None:
    (tmp_path / "src/blogfeeds").mkdir(parents=True)
    (tmp_path / "src/blogfeeds/cli.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/gotchas.md").write_text("# g\n", encoding="utf-8")
    records = {r.path: r for r in scan(tmp_path)}
    assert records["src/blogfeeds/cli.py"].category == "SOURCE"
    assert records["docs/gotchas.md"].category == "DOC"


def test_scan_detects_duplicates_and_empty_files(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("same\n", encoding="utf-8")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    report = build_report(scan(tmp_path), {})
    assert [sorted(g) for g in report["duplicates"]] == [["a.py", "b.py"]]
    assert report["empty_files"] == ["empty.py"]
