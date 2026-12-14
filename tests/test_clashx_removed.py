"""P0.5 验收测试：ClashX 集成必须"彻底移除"，而不是搬到环境变量里。

约束来源：`docs/adr/ADR-001-remove-clashx.md`。

这些断言刻意用"扫描源码文本"的方式实现——因为要防的正是
"某个模块悄悄又把控制器协议/凭据读回来"这类回归。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src" / "blogfeeds"

#: 运行期代码中不允许出现的**代码级**标识（不是散文式注释）。
#: 说明：允许在注释/错误信息里出现"已废弃"的技术说明（要求 4.3），
#: 但绝不允许重新出现配置项、环境变量、模块导入或控制器端点。
FORBIDDEN_PATTERNS = {
    "config-field": re.compile(r"clash_(api_url|api_secret|group|nodes|configured)"),
    "env-const": re.compile(r"CLASH_(API_URL|API_SECRET|GROUP|NODES)"),
    "module-import": re.compile(r"(import|from)\s+\.?node_rotate"),
    "controller-endpoint": re.compile(r"/proxies/|external-controller"),
    "defaults-read": re.compile(r"defaults\s+read"),
    "node-list": re.compile(r"NODE_CANDIDATES|GROUP_ENCODED|NodeRotateFetcher"),
}


def _iter_python_files() -> List[Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_clash_reference_in_runtime_code() -> None:
    offenders = []
    for path in _iter_python_files():
        text = path.read_text(encoding="utf-8")
        for name, pattern in FORBIDDEN_PATTERNS.items():
            match = pattern.search(text)
            if match:
                offenders.append(
                    "%s: %s -> %r" % (path.relative_to(REPO_ROOT), name, match.group(0))
                )
    assert offenders == [], "运行期代码仍存在 ClashX 集成: %s" % offenders


def test_node_rotate_module_is_deleted() -> None:
    """任何层级都不得再有 node_rotate 模块——用 rglob，包再搬也不会让断言真空成立。"""
    assert sorted(SRC.rglob("node_rotate.py")) == []


def test_node_rotate_is_not_registered() -> None:
    from blogfeeds.acquisition.fetcher import list_fetchers

    assert "node_rotate" not in list_fetchers()


def test_removed_fetcher_gives_migration_hint() -> None:
    """旧 CLI 参数必须给出明确弃用信息，而不是含糊的"未知 fetcher"。"""
    from blogfeeds.acquisition.fetcher import validate_chain_names
    from blogfeeds.domain.errors import CliUsageError

    with pytest.raises(CliUsageError) as exc:
        validate_chain_names(["node_rotate"])
    message = str(exc.value)
    assert "已废弃" in message
    assert "BLOG_FEEDS_HTTP_PROXY" in message


def test_no_proxy_controller_endpoint_in_source() -> None:
    """不得残留任何本地控制器端点或 macOS defaults 依赖。"""
    pattern = re.compile(r"(defaults\s+read|127\.0\.0\.1:\d{2,5}/proxies)", re.IGNORECASE)
    offenders = []
    for path in _iter_python_files():
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == []


def test_setup_script_has_no_clash_dependency() -> None:
    script = (REPO_ROOT / "scripts" / "setup.sh").read_text(encoding="utf-8")
    assert "clash" not in script.lower()
    assert "defaults read" not in script


def test_env_example_has_no_credential_variables() -> None:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "CLASH" not in text.upper()
    assert "SECRET" not in text.upper()


def test_pyproject_has_no_unused_network_extras() -> None:
    """curl-cffi / aiohttp-socks 无任何调用点，不应再声明为依赖。"""
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "curl-cffi" not in text
    assert "aiohttp-socks" not in text
