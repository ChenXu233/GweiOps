# engine/plugin_manager/bundle.py
"""Manifest v3 制品目录、递归 Bundle 规划与独立激活。"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from engine.plugin_manager.base import PluginBase, PluginType
from engine.plugin_manager.manifest import Manifest

CORE_VERSION = "0.1.0"
MAX_DEPTH = 8
MAX_NODES = 128
MAX_CHILDREN = 64


def _core_spec(value: str) -> SpecifierSet:
    # 设计清单使用 ">=0.3.0 <0.4.0";packaging 需要逗号分隔。
    return SpecifierSet(re.sub(r"\s+(?=[<>!=~])", ",", value.strip()))


class BundleError(ValueError):
    def __init__(self, code: str, message: str, release: str = ""):
        super().__init__(message)
        self.code = code
        self.release = release


class _BundleInstance(PluginBase):
    """Bundle 没有执行代码;这个空实例只承载生命周期与展示。"""

    tenant = ""
    binding = ""

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self):
        return True

    async def handle_event(self, event, data):
        return {"status": "ignored"}

    async def execute_task(self, task, params):
        raise BundleError("bundle_not_executable", "Bundle 不是能力执行者")


@dataclass
class ReleaseRecord:
    manifest: Manifest
    plugin_dir: Path = Path(".")
    module_name: str = ""
    instance: PluginBase | None = None
    error: str = ""


@dataclass
class Activation:
    id: str
    release: str
    tenant: str = ""
    binding: str = ""
    exports: frozenset[str] | None = None
    active: bool = True


@dataclass
class ReleaseRegistry:
    records: dict[str, ReleaseRecord] = field(default_factory=dict)
    activations: dict[str, Activation] = field(default_factory=dict)

    @property
    def instances(self) -> dict[str, PluginBase]:
        return {
            release: record.instance
            for release, record in self.records.items()
            if record.instance is not None
        }

    def add_available(
        self, manifest: Manifest, plugin_dir: Path = Path("."), module_name: str = ""
    ) -> None:
        if manifest.api_version != 3:
            raise BundleError("manifest_version", "ReleaseCatalog 只接受 Manifest v3", manifest.release)
        existing = self.records.get(manifest.release)
        if existing:
            if manifest_digest(existing.manifest) != manifest_digest(manifest):
                raise BundleError(
                    "immutable_release", "同名同版本的摘要不同,不能静默替换", manifest.release
                )
            return
        self.records[manifest.release] = ReleaseRecord(
            manifest=manifest, plugin_dir=plugin_dir, module_name=module_name
        )

    def register(
        self,
        manifest: Manifest,
        instance: PluginBase,
        *,
        plugin_dir: Path | None = None,
        module_name: str = "",
    ) -> str:
        self.add_available(manifest, plugin_dir or Path("."), module_name)
        self.records[manifest.release].instance = instance
        return manifest.release

    def _instantiate(self, record: ReleaseRecord) -> PluginBase:
        if record.instance is not None:
            return record.instance
        if record.manifest.type == PluginType.BUNDLE:
            record.instance = _BundleInstance()
            return record.instance
        if record.manifest.endpoint:
            from .grpc_loader import GrpcPluginProxy

            record.instance = GrpcPluginProxy(record.manifest, record.manifest.endpoint)
            return record.instance
        module = importlib.import_module(record.module_name)
        record.instance = getattr(module, record.manifest.class_name)()
        return record.instance

    def plan(self, root: str, *, core_version: str = CORE_VERSION) -> dict[str, Any]:
        """纯函数式全图校验;失败前不 import、不注册 scope、不写激活。"""
        if root not in self.records:
            raise BundleError("release_missing", f"没有找到制品 {root}", root)
        visited: set[str] = set()
        order: list[str] = []

        def visit(
            release: str,
            stack: tuple[str, ...],
            ancestors: list[dict[str, tuple[str, ...]]],
            depth: int,
        ) -> dict[str, Any]:
            if depth > MAX_DEPTH:
                raise BundleError("max_depth", f"Bundle 嵌套超过 {MAX_DEPTH} 层", release)
            if len(visited) >= MAX_NODES and release not in visited:
                raise BundleError("node_budget", f"Bundle 节点超过 {MAX_NODES}", release)
            if release in stack:
                raise BundleError("cycle", "循环依赖:" + " -> ".join((*stack, release)), release)
            record = self.records.get(release)
            if record is None:
                raise BundleError("release_missing", f"缺少子制品 {release}", release)
            manifest = record.manifest
            try:
                if manifest.requires_core and Version(core_version) not in _core_spec(manifest.requires_core):
                    raise BundleError(
                        "core_incompatible",
                        f"{release} 要求核心 {manifest.requires_core},当前 {core_version}",
                        release,
                    )
            except InvalidSpecifier as exc:
                raise BundleError("core_spec_invalid", f"{release} 的 requires.core 非法:{exc}", release) from exc

            requested = requested_permissions(manifest)
            for ceiling in ancestors:
                for group, values in requested.items():
                    if not set(values) <= set(ceiling.get(group, ())):
                        raise BundleError(
                            "permission_amplification",
                            f"{release} 的 {group} 权限突破父包上限:{', '.join(values)}",
                            release,
                        )
            if len(manifest.children) > MAX_CHILDREN:
                raise BundleError("child_budget", f"{release} 的子引用超过 {MAX_CHILDREN}", release)

            children: list[dict[str, Any]] = []
            if release not in visited:
                visited.add(release)
            for child in manifest.children:
                target = self.records.get(child.release)
                if target is None:
                    raise BundleError(
                        "release_missing", f"子引用 {child.id} 指向未安装制品 {child.release}", child.release
                    )
                if child.release in (*stack, release):
                    raise BundleError(
                        "cycle", "循环依赖:" + " -> ".join((*stack, release, child.release)), child.release
                    )
                actual = manifest_digest(target.manifest)
                if actual != child.digest:
                    raise BundleError(
                        "digest_mismatch",
                        f"子引用 {child.id} 的摘要不符:声明 {child.digest},实际 {actual}",
                        child.release,
                    )
                child_node = visit(
                    child.release,
                    (*stack, release),
                    [*ancestors, manifest.permission_ceiling] if manifest.type == PluginType.BUNDLE else ancestors,
                    depth + 1,
                )
                child_node["child_id"] = child.id
                child_node["required"] = child.required
                children.append(child_node)

            available: set[str] = set()
            for child in children:
                child_manifest = self.records[child["release"]].manifest
                available.update(
                    child_manifest.exports.get("capabilities", ())
                    if child_manifest.type == PluginType.BUNDLE
                    else child_manifest.capabilities
                )
            for capability in manifest.exports.get("capabilities", ()):
                if capability not in available:
                    raise BundleError(
                        "export_not_backed",
                        f"{release} 导出了子树未公开的能力 {capability}",
                        release,
                    )
            if release not in order:
                order.append(release)
            return {
                "release": release,
                "name": manifest.name,
                "version": manifest.version,
                "kind": manifest.type.value,
                "digest": manifest_digest(manifest),
                "required": True,
                "permissions": {key: list(value) for key, value in requested.items()},
                "exports": {key: list(value) for key, value in manifest.exports.items()},
                "state": "planned",
                "error": "",
                "children": children,
                "activations": [],
            }

        tree = visit(root, (), [], 0)
        return {"root": tree, "releases": sorted(visited), "activation_order": order}

    def install(self, root: str, *, tenant: str = "", binding: str = "") -> dict[str, Any]:
        """全图验证通过后按依赖顺序实例化与激活;每次激活有独立 ID。"""
        plan = self.plan(root)
        for release in plan["activation_order"]:
            self.records[release].error = ""
            self._instantiate(self.records[release])
        root_record = self.records[root]
        public = frozenset(root_record.manifest.exports.get("capabilities", ()))
        for release in plan["activation_order"]:
            record = self.records[release]
            exports = frozenset(set(public) & set(record.manifest.capabilities))
            self.activate(release, tenant=tenant, binding=binding, exports=exports)
        return self.display(root)

    def activate(
        self,
        release: str,
        *,
        tenant: str = "",
        binding: str = "",
        exports: frozenset[str] | None = None,
    ) -> Activation:
        record = self.records.get(release)
        if record is None:
            raise BundleError("release_missing", f"没有找到制品 {release}", release)
        # 独立叶子也走核心兼容校验;Bundle 必须走完整 install/plan。
        if record.manifest.type == PluginType.BUNDLE:
            self.plan(release)
        elif record.manifest.requires_core and Version(CORE_VERSION) not in _core_spec(record.manifest.requires_core):
            raise BundleError("core_incompatible", f"{release} 与当前核心不兼容", release)
        self._instantiate(record)
        record.error = ""
        activation = Activation(
            id=str(uuid.uuid4()),
            release=release,
            tenant=tenant,
            binding=binding,
            exports=(frozenset(record.manifest.capabilities) if exports is None else exports),
        )
        self.activations[activation.id] = activation
        return activation

    def deactivate(self, activation_id: str) -> bool:
        activation = self.activations.get(activation_id)
        if activation is None or not activation.active:
            return False
        activation.active = False
        return True

    def providers(
        self, capability: str, *, tenant: str, binding: str, stopped: set[str]
    ) -> list[tuple[PluginBase, int]]:
        exact: list[tuple[PluginBase, int]] = []
        shared: list[tuple[PluginBase, int]] = []
        for activation in self.activations.values():
            if not activation.active:
                continue
            record = self.records[activation.release]
            instance = record.instance
            if instance is None or record.error or record.manifest.name in stopped:
                continue
            if capability not in record.manifest.capabilities:
                continue
            if activation.exports is not None and capability not in activation.exports:
                continue
            instance_tenant = str(getattr(instance, "tenant", "") or record.manifest.tenant or "")
            instance_binding = str(getattr(instance, "binding", "") or record.manifest.binding or "")
            if activation.binding != binding or instance_binding != binding:
                continue
            priority = record.manifest.capabilities_priority.get(capability, 0)
            if activation.tenant == tenant and instance_tenant in ("", tenant):
                exact.append((instance, priority))
            elif not activation.tenant and not instance_tenant:
                shared.append((instance, priority))
        matches = exact or shared
        return sorted(matches, key=lambda item: item[1], reverse=True)

    def get(self, release: str) -> PluginBase | None:
        record = self.records.get(release)
        return record.instance if record else None

    def manifest(self, release: str) -> Manifest | None:
        record = self.records.get(release)
        return record.manifest if record else None

    def plugin_dir(self, release: str) -> Path | None:
        record = self.records.get(release)
        return record.plugin_dir if record else None

    def states(self, tenant: str = "", stopped: set[str] | None = None) -> list[Any]:
        from engine.plugin_manager.registry import PluginState

        stopped = stopped or set()
        out = []
        for release, record in sorted(self.records.items()):
            active = [
                activation
                for activation in self.activations.values()
                if activation.active
                and activation.release == release
                and activation.tenant in ("", tenant)
            ]
            tenant_enabled = record.manifest.name not in stopped
            out.append(
                PluginState(
                    manifest=record.manifest,
                    enabled=bool(active) and tenant_enabled and not record.error,
                    instances=[release] if record.instance is not None else [],
                    reason="已激活" if active else "等待激活",
                    error=record.error,
                    platform_available=True,
                    tenant_enabled=tenant_enabled,
                    release=release,
                    activation_id=active[0].id if active else "",
                    activation_ids=[activation.id for activation in active],
                )
            )
        return out

    def display(self, root: str) -> dict[str, Any]:
        plan = self.plan(root)
        active_releases = {
            activation.release for activation in self.activations.values() if activation.active
        }

        def render(node: dict[str, Any]) -> dict[str, Any]:
            node["children"] = [render(child) for child in node["children"]]
            record = self.records[node["release"]]
            node["activations"] = sorted(
                activation.id
                for activation in self.activations.values()
                if activation.active and activation.release == node["release"]
            )
            is_active = node["release"] in active_releases
            if record.error:
                node["state"], node["error"] = "error", record.error
            elif record.instance is None:
                node["state"] = "not_installed"
            elif is_active:
                node["state"] = "available"
            else:
                node["state"] = "inactive"
            if node["kind"] == PluginType.BUNDLE.value and is_active and node["children"]:
                failed = [child for child in node["children"] if child["state"] != "available"]
                if any(child["required"] for child in failed):
                    node["state"] = "error"
                    node["error"] = "必需子插件不可用"
                elif failed:
                    node["state"] = "degraded"
                    node["error"] = "可选子插件不可用"
            return node

        plan["root"] = render(plan["root"])
        return plan

    def plans(self) -> list[dict[str, Any]]:
        referenced = {
            child.release
            for record in self.records.values()
            for child in record.manifest.children
        }
        out = []
        for release, record in sorted(self.records.items()):
            if record.manifest.type != PluginType.BUNDLE or release in referenced:
                continue
            try:
                out.append(self.display(release))
            except BundleError as exc:
                out.append(
                    {
                        "root": {
                            "release": release,
                            "name": record.manifest.name,
                            "version": record.manifest.version,
                            "kind": "bundle",
                            "digest": manifest_digest(record.manifest),
                            "required": True,
                            "permissions": {},
                            "exports": {
                                key: list(value) for key, value in record.manifest.exports.items()
                            },
                            "state": "error",
                            "error": str(exc),
                            "children": [],
                        },
                        "releases": [release],
                        "activation_order": [],
                    }
                )
        return out

    async def launch(self) -> None:
        active = {
            activation.release for activation in self.activations.values() if activation.active
        }
        for release, record in self.records.items():
            if record.instance is None or release not in active:
                continue
            try:
                await record.instance.on_startup()
            except Exception as exc:  # noqa: BLE001 - 单插件失败只影响自身
                record.error = str(exc)

    async def shutdown(self) -> None:
        for record in reversed(list(self.records.values())):
            if record.instance is not None:
                await record.instance.on_shutdown()

    def clear(self) -> None:
        self.records.clear()
        self.activations.clear()


def manifest_digest(manifest: Manifest) -> str:
    raw = json.dumps(asdict(manifest), ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def requested_permissions(manifest: Manifest) -> dict[str, tuple[str, ...]]:
    if manifest.type == PluginType.BUNDLE:
        return dict(manifest.permission_ceiling)
    requested = {key: tuple(value) for key, value in manifest.permissions.items()}
    if manifest.data_scopes:
        requested["data"] = tuple(
            dict.fromkeys((*requested.get("data", ()), *manifest.data_scopes))
        )
    if manifest.effects:
        requested["effects"] = tuple(
            dict.fromkeys((*requested.get("effects", ()), *manifest.effects.keys()))
        )
    return requested


__all__ = [
    "Activation",
    "BundleError",
    "CORE_VERSION",
    "ReleaseRecord",
    "ReleaseRegistry",
    "manifest_digest",
    "requested_permissions",
]
