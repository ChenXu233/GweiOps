# tests/test_integration/test_bundle_v3.py
"""Manifest v3、递归 Bundle 与多版本激活解析。"""

from __future__ import annotations

import asyncio

import pytest

from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.bundle import (
    BundleError,
    ReleaseRegistry,
    manifest_digest,
)
from engine.plugin_manager.manifest import BundleChild, Manifest
from engine.plugin_manager.registry import PluginRegistry

CORE = ">=0.1.0 <0.2.0"


class _Leaf(PluginBase):
    def __init__(self, version):
        self.version = version
        self.tenant = ""
        self.binding = ""

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {}

    async def execute_task(self, task, params):
        return {"version": self.version, "task": task}


def _leaf(name="leaf", version="1.0.0", *, capabilities=None, permissions=None, priority=0, tasks=None):
    capabilities = list(capabilities or [])
    return Manifest(
        name=name,
        version=version,
        type=PluginType.ACTION,
        description="leaf",
        api_version=3,
        class_name="Leaf",
        requires_core=CORE,
        capabilities=capabilities,
        capabilities_priority={name: priority for name in capabilities},
        permissions=permissions or {},
        tasks=tasks or {},
    )


def _ref(manifest, child_id="child", required=True, digest=None):
    return BundleChild(
        id=child_id,
        release=manifest.release,
        digest=digest or manifest_digest(manifest),
        required=required,
    )


def _bundle(name, version, children, *, ceiling=None, exports=None):
    return Manifest(
        name=name,
        version=version,
        type=PluginType.BUNDLE,
        description="bundle",
        api_version=3,
        requires_core=CORE,
        permission_ceiling=ceiling or {},
        children=tuple(children),
        exports=exports or {},
    )


def test_two_level_bundle_installs_displays_and_hides_internal_capabilities():
    registry = PluginRegistry()
    leaf = _leaf(
        capabilities=["demo.read", "demo.internal"],
        permissions={"data": ["issue.read"]},
        tasks={"demo.read": "read_selected"},
    )
    nested = _bundle(
        "nested", "1.0.0", [_ref(leaf)],
        ceiling={"data": ["issue.read"]},
        exports={"capabilities": ["demo.read"]},
    )
    optional = _leaf(name="optional", capabilities=[])
    root = _bundle(
        "root", "1.0.0",
        [_ref(nested, "nested"), _ref(optional, "optional", required=False)],
        ceiling={"data": ["issue.read"]},
        exports={"capabilities": ["demo.read"]},
    )
    for manifest in (leaf, nested, optional, root):
        registry.register(manifest, _Leaf(manifest.version))

    installed = registry.releases.install(root.release, tenant="acme")
    assert installed["root"]["children"][0]["children"][0]["release"] == leaf.release
    assert installed["root"]["state"] == "available"
    assert installed["activation_order"] == [leaf.release, nested.release, optional.release, root.release]

    provider = registry.resolve("demo.read", tenant="acme", binding="")
    assert provider.version == "1.0.0"
    with pytest.raises(LookupError):
        registry.resolve("demo.internal", tenant="acme", binding="")
    result = asyncio.run(registry.run_capability("demo.read", {}, tenant="acme", binding=""))
    assert result["task"] == "read_selected"

    registry.releases.records[optional.release].error = "optional offline"
    assert registry.releases.display(root.release)["root"]["state"] == "degraded"
    registry.releases.records[leaf.release].error = "required offline"
    assert registry.releases.display(root.release)["root"]["state"] == "error"


def test_same_name_versions_resolve_by_activation_scope_and_priority_not_name():
    registry = PluginRegistry()
    v1 = _leaf(name="same", version="1.0.0", capabilities=["demo.read"], priority=1, tasks={"demo.read": "v1"})
    v2 = _leaf(name="same", version="2.0.0", capabilities=["demo.read"], priority=5, tasks={"demo.read": "v2"})
    registry.register(v1, _Leaf("1.0.0"))
    registry.register(v2, _Leaf("2.0.0"))
    with pytest.raises(LookupError):
        registry.resolve("demo.read", tenant="acme", binding="")

    first = registry.releases.activate(v1.release, tenant="acme")
    second = registry.releases.activate(v2.release, tenant="acme")
    registry.releases.activate(v1.release, tenant="beta")
    assert registry.resolve("demo.read", tenant="acme", binding="").version == "2.0.0"
    assert registry.resolve("demo.read", tenant="beta", binding="").version == "1.0.0"
    assert first.id != second.id

    registry.releases.deactivate(second.id)
    selected = asyncio.run(registry.run_capability("demo.read", {}, tenant="acme", binding=""))
    assert selected == {"version": "1.0.0", "task": "v1"}
    registry.set_tenant_decisions("beta", {"same": False})
    with pytest.raises(LookupError):
        registry.resolve("demo.read", tenant="beta", binding="")


def test_equal_priority_active_providers_are_ambiguous():
    releases = ReleaseRegistry()
    first = _leaf(name="first", capabilities=["demo.read"], priority=3)
    second = _leaf(name="second", version="2.0.0", capabilities=["demo.read"], priority=3)
    releases.register(first, _Leaf("1.0.0"))
    releases.register(second, _Leaf("2.0.0"))
    releases.activate(first.release, tenant="acme")
    releases.activate(second.release, tenant="acme")
    registry = PluginRegistry()
    registry.releases = releases
    with pytest.raises(LookupError, match="并列"):
        registry.resolve("demo.read", tenant="acme", binding="")


def test_digest_permission_export_core_and_cycle_fail_before_activation():
    leaf = _leaf(capabilities=["demo.read"], permissions={"effects": ["pr.open"]})
    good = _bundle(
        "good", "1.0.0", [_ref(leaf)],
        ceiling={"effects": ["pr.open"]}, exports={"capabilities": ["demo.read"]},
    )
    digest_bad = _bundle("digest", "1.0.0", [_ref(leaf, digest="sha256:" + "0" * 64)])
    permission_bad = _bundle("permission", "1.0.0", [_ref(leaf)], ceiling={"effects": []})
    export_bad = _bundle(
        "export", "1.0.0", [_ref(leaf)],
        ceiling={"effects": ["pr.open"]}, exports={"capabilities": ["demo.internal"]}
    )
    incompatible_leaf = _leaf(name="future")
    incompatible_leaf.requires_core = ">=9.0.0"
    core_bad = _bundle("core", "1.0.0", [_ref(incompatible_leaf, required=False)])
    releases = ReleaseRegistry()
    for manifest in (leaf, good, digest_bad, permission_bad, export_bad, incompatible_leaf, core_bad):
        releases.register(manifest, _Leaf(manifest.version))
    expected = {
        digest_bad.release: "digest_mismatch",
        permission_bad.release: "permission_amplification",
        export_bad.release: "export_not_backed",
        core_bad.release: "core_incompatible",
    }
    for root, code in expected.items():
        with pytest.raises(BundleError) as exc:
            releases.install(root)
        assert exc.value.code == code
        assert not releases.activations

    cycle_a = _bundle("cycle-a", "1.0.0", [])
    cycle_b = _bundle("cycle-b", "1.0.0", [])
    cycle_a.children = (
        BundleChild(id="b", release=cycle_b.release, digest="sha256:" + "0" * 64, required=True),
    )
    cycle_b.children = (
        BundleChild(id="a", release=cycle_a.release, digest="sha256:" + "0" * 64, required=True),
    )
    cycle_a.children = (
        BundleChild(id="b", release=cycle_b.release, digest=manifest_digest(cycle_b), required=True),
    )
    releases.register(cycle_a, _Leaf("1.0.0"))
    releases.register(cycle_b, _Leaf("1.0.0"))
    with pytest.raises(BundleError) as exc:
        releases.install(cycle_a.release)
    assert exc.value.code == "cycle"
    assert not releases.activations


def test_manifest_v3_yaml_shape_and_bundle_code_rejection(tmp_path):
    path = tmp_path / "plugin.yaml"
    path.write_text(
        """apiVersion: v3
name: root
version: 1.0.0
type: bundle
description: root bundle
requires:
  core: ">=0.1.0 <0.2.0"
permission_ceiling:
  data: [issue.read]
children:
  - id: leaf
    release: leaf@1.0.0
    digest: sha256:0000000000000000000000000000000000000000000000000000000000000000
    required: true
exports:
  capabilities: [demo.read]
""",
        encoding="utf-8",
    )
    manifest = Manifest.from_yaml(path)
    assert manifest.api_version == 3
    assert manifest.children[0].required is True
    assert manifest.exports["capabilities"] == ("demo.read",)

    path.write_text(
        path.read_text(encoding="utf-8") + """
class_name: NotAllowed""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Bundle"):
        Manifest.from_yaml(path)


def test_bundle_read_and_install_api(tmp_path, monkeypatch):
    registry = PluginRegistry()
    leaf = _leaf(capabilities=["demo.read"])
    root = _bundle("root", "1.0.0", [_ref(leaf)], exports={"capabilities": ["demo.read"]})
    registry.register(leaf, _Leaf("1.0.0"))
    registry.register(root, _Leaf("1.0.0"))

    from engine.api.routes import plugins as routes
    from engine.api.schemas import BundleInstallDTO

    monkeypatch.setattr(routes, "registry", registry)
    monkeypatch.setattr(routes, "require", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "require_deployment", lambda *args, **kwargs: None)

    async def no_reconcile(*args, **kwargs):
        return None

    monkeypatch.setattr(routes.lifecycle, "reconcile", no_reconcile)
    listed = asyncio.run(routes.list_bundles(object()))
    assert listed[0].root.release == root.release
    assert listed[0].root.children[0].release == leaf.release
    installed = asyncio.run(routes.install_bundle(BundleInstallDTO(release=root.release), object()))
    assert installed.root.state == "available"
    assert registry.resolve("demo.read") is not None


def test_depth_limit_and_immutable_release_identity():
    leaf = _leaf()
    current = leaf
    for index in range(9):
        current = _bundle(f"level-{index}", "1.0.0", [_ref(current)])
    releases = ReleaseRegistry()
    releases.register(leaf, _Leaf("1.0.0"))
    # 重新从叶子构造并注册整条链,保留每层真实摘要。
    current = leaf
    for index in range(9):
        current = _bundle(f"level-{index}", "1.0.0", [_ref(current)])
        releases.register(current, _Leaf(current.version))
    with pytest.raises(BundleError) as exc:
        releases.plan(current.release)
    assert exc.value.code == "max_depth"

    changed = _leaf(version="1.0.0", capabilities=["changed.read"])
    with pytest.raises(BundleError) as exc:
        releases.add_available(changed)
    assert exc.value.code == "immutable_release"
