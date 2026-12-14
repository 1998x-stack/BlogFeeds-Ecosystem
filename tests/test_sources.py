"""Source Registry 与 URL Policy 回归测试（P1-A）。

覆盖：
  * 领域模型与身份稳定性（URL 变化不改 source_id）
  * 校验：重复 ID / 重复 URL / 非法 scheme / 内嵌凭据 / 缺字段
  * 迁移：92 个信源保留、冲突显式报告、幂等
  * URL Policy：scheme、凭据、私有网段、IPv6、云元数据、重定向复用
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from blogfeeds.domain.sources import (
    SCHEMA_VERSION,
    FeedSource,
    SourceConfigError,
    SourceRegistry,
    derive_source_id,
    dump_yaml,
    export_opml,
    migrate_from_legacy,
)
from blogfeeds.domain.url_policy import UrlPolicy, UrlPolicyError, is_public_ip

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = REPO_ROOT / "config" / "sources.yaml"


# ─────────────────────────── 领域模型 ───────────────────────────


def test_feed_source_is_immutable() -> None:
    import dataclasses

    source = FeedSource(source_id="a", name="A", feed_url="https://a.invalid/feed")
    with pytest.raises(dataclasses.FrozenInstanceError):
        source.name = "B"  # type: ignore[misc]


def test_source_id_is_stable_across_url_change() -> None:
    """身份由名称派生，改 URL 不应改变 source_id。"""
    before = FeedSource(source_id="blog", name="Blog", feed_url="http://old.invalid/rss")
    after = before.with_updates(feed_url="https://new.invalid/feed.xml")
    assert after.source_id == before.source_id == "blog"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Simon Willison", "simon-willison"),
        ("utcc.utoronto.ca/~cks", "utcc.utoronto.ca-cks"),
        ("devblogs.microsoft.com/oldnewthing", "devblogs.microsoft.com-oldnewthing"),
        ("  ", "source"),
    ],
)
def test_derive_source_id(name: str, expected: str) -> None:
    assert derive_source_id(name) == expected


# ─────────────────────────── 校验 ───────────────────────────


def _raw(sources: list, version: int = SCHEMA_VERSION) -> dict:
    return {"version": version, "sources": sources}


def test_valid_config_loads(tmp_path: Path) -> None:
    path = tmp_path / "sources.yaml"
    path.write_text(
        dump_yaml(
            [
                FeedSource(source_id="a", name="A", feed_url="https://a.example.invalid/f"),
                FeedSource(source_id="b", name="B", feed_url="https://b.example.invalid/f"),
            ]
        ),
        encoding="utf-8",
    )
    registry = SourceRegistry.load(path)
    assert len(registry) == 2
    assert [s.source_id for s in registry.all()] == ["a", "b"]
    assert registry.summary() == {"total": 2, "enabled": 2, "disabled": 0}


def test_missing_config_file_is_explicit_error(tmp_path: Path) -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.load(tmp_path / "nope.yaml")
    assert "不存在" in str(exc.value)


def test_duplicate_source_id_is_rejected() -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(
            _raw(
                [
                    {"id": "dup", "name": "A", "feed_url": "https://a.example.invalid/f"},
                    {"id": "dup", "name": "B", "feed_url": "https://b.example.invalid/f"},
                ]
            )
        )
    assert "source_id 重复" in str(exc.value)


def test_duplicate_feed_url_is_rejected_not_silently_deduped() -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(
            _raw(
                [
                    {"id": "a", "name": "A", "feed_url": "https://x.example.invalid/f"},
                    {"id": "b", "name": "B", "feed_url": "https://x.example.invalid/f"},
                ]
            )
        )
    assert "feed_url 重复" in str(exc.value)


@pytest.mark.parametrize(
    ("feed_url", "reason"),
    [
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("ftp://x.example.invalid/f", "scheme_not_allowed"),
        ("https://user:pw@x.example.invalid/f", "credentials_in_url"),
        ("http://127.0.0.1/feed", "private_address"),
        ("http://169.254.169.254/latest/meta-data", "cloud_metadata_host"),
    ],
)
def test_unsafe_feed_url_is_rejected(feed_url: str, reason: str) -> None:
    # 这里用**默认**策略：私有 IP 字面量与元数据主机名在静态阶段就会被拒绝（不依赖 DNS）。
    policy = UrlPolicy()
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(
            _raw([{"id": "a", "name": "A", "feed_url": feed_url}]), policy=policy
        )
    assert reason in str(exc.value)


@pytest.mark.parametrize(
    "bad_id",
    ["UPPER", "with space", ".leading-dot", "-leading-dash", "x" * 65],
)
def test_invalid_source_id_rejected(bad_id: str) -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(
            _raw([{"id": bad_id, "name": "A", "feed_url": "https://a.example.invalid/f"}])
        )
    assert "非法" in str(exc.value)


def test_missing_required_fields_are_all_reported() -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(_raw([{"id": "a"}, {"id": "b", "name": "B"}]))
    message = str(exc.value)
    assert "缺少 name" in message
    assert "缺少 feed_url" in message


def test_bad_schema_version_rejected() -> None:
    with pytest.raises(SourceConfigError) as exc:
        SourceRegistry.from_mapping(
            _raw([{"id": "a", "name": "A", "feed_url": "https://a.example.invalid/f"}], version=99)
        )
    assert "不支持的配置版本" in str(exc.value)


def test_disabled_sources_are_kept_but_not_enabled() -> None:
    registry = SourceRegistry.from_mapping(
        _raw(
            [
                {"id": "a", "name": "A", "feed_url": "https://a.example.invalid/f"},
                {
                    "id": "b",
                    "name": "B",
                    "feed_url": "https://b.example.invalid/f",
                    "enabled": False,
                },
            ]
        )
    )
    assert len(registry.all()) == 2
    assert [s.source_id for s in registry.enabled()] == ["a"]
    assert registry.summary()["disabled"] == 1


# ─────────────────────────── 真实配置（92 源）───────────────────────────


def test_real_config_has_all_92_sources() -> None:
    assert CONFIG.is_file(), "config/sources.yaml 缺失（运行 scripts/migrate_sources.py --write）"
    registry = SourceRegistry.load(CONFIG)
    assert len(registry) == 92
    assert len(registry.enabled()) == 92
    ids = [s.source_id for s in registry.all()]
    assert len(set(ids)) == 92
    urls = [s.feed_url for s in registry.all()]
    assert len(set(urls)) == 92


def test_real_config_matches_legacy_migration() -> None:
    """配置必须与历史资产迁移结果一致（防止手工改动导致丢源）。"""
    registry = SourceRegistry.load(CONFIG)
    migrated, report = migrate_from_legacy(REPO_ROOT)
    assert report.merged_count == 92
    assert [(s.source_id, s.feed_url) for s in registry.all()] == [
        (s.source_id, s.feed_url) for s in migrated
    ]


def test_migration_reports_known_conflict_explicitly() -> None:
    _, report = migrate_from_legacy(REPO_ROOT)
    assert report.opml_count == 92
    assert report.index_md_count == 92
    # antirez.com 的 http/https 漂移必须被显式记录，而不是静默覆盖
    assert len(report.url_conflicts) == 1
    assert "antirez.com" in report.url_conflicts[0]
    assert report.only_in_opml == []
    assert report.only_in_index_md == []


def test_config_roundtrip_is_idempotent() -> None:
    registry = SourceRegistry.load(CONFIG)
    dumped = dump_yaml(registry.all())
    assert dumped == CONFIG.read_text(encoding="utf-8")


# ─────────────────────────── OPML 导出 ───────────────────────────


def test_opml_export_contains_all_sources() -> None:
    registry = SourceRegistry.load(CONFIG)
    opml = export_opml(registry.all())
    assert opml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert opml.count("xmlUrl=") == 92
    import xml.etree.ElementTree as ET

    root = ET.fromstring(opml)
    assert len(list(root.iter("outline"))) == 93  # 92 源 + 1 个分组


# ─────────────────────────── URL Policy ───────────────────────────


@pytest.mark.parametrize(
    "value",
    ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
)
def test_public_ips_allowed(value: str) -> None:
    assert is_public_ip(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",  # IPv4-mapped private
    ],
)
def test_private_ips_rejected(value: str) -> None:
    assert is_public_ip(value) is False


def test_policy_rejects_loopback_and_private() -> None:
    policy = UrlPolicy(resolver=lambda _host: ("127.0.0.1",))
    with pytest.raises(UrlPolicyError) as exc:
        policy.check("http://localhost/feed")
    assert exc.value.reason == "private_address"


def test_policy_rejects_when_any_resolved_address_is_private() -> None:
    """DNS 返回多个地址时，只要有任意一个私有地址就必须拒绝（防 DNS rebinding）。"""
    policy = UrlPolicy(resolver=lambda _host: ("93.184.216.34", "10.0.0.7"))
    with pytest.raises(UrlPolicyError) as exc:
        policy.check("https://mixed.example.invalid/feed")
    assert exc.value.reason == "private_address"


def test_policy_allows_private_only_when_explicitly_testing() -> None:
    policy = UrlPolicy(allow_private_networks=True, resolver=lambda _host: ("127.0.0.1",))
    target = policy.check("http://127.0.0.1:8080/feed")
    assert target.host == "127.0.0.1"


def test_policy_static_only_does_not_resolve() -> None:
    called = []

    def resolver(host: str):
        called.append(host)
        return ("93.184.216.34",)

    policy = UrlPolicy(resolver=resolver)
    policy.check_static("https://example.invalid/feed")
    assert called == []


def test_policy_rejects_unresolvable_host() -> None:
    policy = UrlPolicy(resolver=lambda _host: ())
    with pytest.raises(UrlPolicyError) as exc:
        policy.check("https://nothing.invalid/feed")
    assert exc.value.reason == "unresolvable_host"


def test_policy_rejects_overlong_url() -> None:
    policy = UrlPolicy()
    with pytest.raises(UrlPolicyError) as exc:
        policy.check_static("https://example.invalid/" + "a" * 3000)
    assert exc.value.reason == "url_too_long"


def test_policy_error_is_json_serializable_reason() -> None:
    policy = UrlPolicy()
    with pytest.raises(UrlPolicyError) as exc:
        policy.check_static("gopher://example.invalid/x")
    assert json.loads(json.dumps({"reason": exc.value.reason}))["reason"] == "scheme_not_allowed"


def test_policy_reports_out_of_range_port_as_url_policy_error() -> None:
    """C2：`urlsplit(...).port` 的 ValueError 必须转成 UrlPolicyError。

    否则它会穿透 `async_http.get` 的"永不抛异常"契约：一个把重定向 Location 写成
    `https://x:99999/` 的远端 Feed 就能把整轮采集打挂。
    """
    policy = UrlPolicy(resolver=lambda _host: ("93.184.216.34",))
    with pytest.raises(UrlPolicyError) as exc:
        policy.check_static("http://example.invalid:99999/feed.xml")
    assert exc.value.reason == "invalid_port"
    # 解析路径（请求时真正用的那条）也必须只抛 UrlPolicyError
    with pytest.raises(UrlPolicyError) as exc2:
        policy.check("http://example.invalid:99999/feed.xml")
    assert exc2.value.reason == "invalid_port"
