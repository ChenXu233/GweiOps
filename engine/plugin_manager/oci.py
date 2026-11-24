# engine/plugin_manager/oci.py
"""签名 OCI 离线包、完整闭包校验与原子安装/回滚。"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from engine.plugin_manager.base import PluginType
from engine.plugin_manager.bundle import ReleaseRegistry, manifest_digest
from engine.plugin_manager.manifest import Manifest

LAYER_MEDIA_TYPE = "application/vnd.gweiops.plugin.v1.tar+gzip"
METADATA_MEDIA_TYPE = "application/vnd.gweiops.package.v1+json"
SIGNATURE_NAME = "gweiops-signature.json"
MAX_BLOB_BYTES = 512 * 1024 * 1024


class OCIError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _descriptor(data: bytes, media_type: str, **annotations: Any) -> dict[str, Any]:
    result = {"mediaType": media_type, "digest": _digest(data), "size": len(data)}
    if annotations:
        result["annotations"] = {key: str(value) for key, value in annotations.items()}
    return result


def _plugin_archive(directory: Path) -> bytes:
    raw = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            paths = sorted(path for path in directory.rglob("*") if not path.is_symlink())
            if len(list(directory.rglob("*"))) != len(paths):
                raise OCIError("symlink_forbidden", f"{directory}: 离线包不允许符号链接")
            for path in paths:
                relative = path.relative_to(directory).as_posix()
                info = tarfile.TarInfo(relative)
                info.mtime = 0
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                if path.is_dir():
                    info.type = tarfile.DIRTYPE
                    info.mode = 0o755
                    archive.addfile(info)
                elif path.is_file():
                    data = path.read_bytes()
                    info.size = len(data)
                    info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                    archive.addfile(info, io.BytesIO(data))
                else:
                    raise OCIError("unsupported_file", f"{path}: 只支持普通文件和目录")
    return raw.getvalue()


def _write_blob(blobs: Path, data: bytes) -> str:
    digest = _digest(data)
    target = blobs / digest.removeprefix("sha256:")
    target.write_bytes(data)
    return digest


def build_offline_package(
    plugin_dirs: list[Path], output: Path, *, root: str, private_key_pem: bytes, key_id: str
) -> Path:
    """构建含全部插件 payload 的 OCI layout;输出目录不存在时才创建。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if output.exists():
        raise OCIError("output_exists", f"输出已存在:{output}")
    if not plugin_dirs:
        raise OCIError("empty_package", "离线包至少包含一个插件")
    private = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise OCIError("key_type", "打包密钥必须是 Ed25519")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=output.parent))
    try:
        blobs = staging / "blobs" / "sha256"
        blobs.mkdir(parents=True)
        entries = []
        layers = []
        releases = set()
        for directory in sorted(plugin_dirs, key=lambda path: str(path)):
            manifest = Manifest.from_yaml(directory / "plugin.yaml")
            if manifest.api_version != 3:
                raise OCIError("manifest_version", f"{manifest.release}: OCI 离线包只接受 Manifest v3")
            if manifest.release in releases:
                raise OCIError("duplicate_release", f"重复制品 {manifest.release}")
            releases.add(manifest.release)
            payload = _plugin_archive(directory)
            layer = _descriptor(
                payload,
                LAYER_MEDIA_TYPE,
                **{"org.gweiops.release": manifest.release, "org.gweiops.manifest-digest": manifest_digest(manifest)},
            )
            _write_blob(blobs, payload)
            layers.append(layer)
            entries.append(
                {
                    "release": manifest.release,
                    "digest": manifest_digest(manifest),
                    "layer": layer["digest"],
                    "size": len(payload),
                }
            )
        if root not in releases:
            raise OCIError("root_missing", f"根制品 {root} 不在离线包里")
        metadata = {"schemaVersion": 1, "root": root, "plugins": sorted(entries, key=lambda item: item["release"])}
        metadata_bytes = _canonical(metadata)
        metadata_desc = _descriptor(metadata_bytes, METADATA_MEDIA_TYPE)
        _write_blob(blobs, metadata_bytes)
        manifest_doc = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": metadata_desc,
            "layers": layers,
            "annotations": {"org.gweiops.root": root},
        }
        manifest_bytes = _canonical(manifest_doc)
        manifest_desc = _descriptor(
            manifest_bytes, "application/vnd.oci.image.manifest.v1+json", **{"org.gweiops.root": root}
        )
        _write_blob(blobs, manifest_bytes)
        (staging / "oci-layout").write_bytes(_canonical({"imageLayoutVersion": "1.0.0"}))
        (staging / "index.json").write_bytes(
            _canonical({"schemaVersion": 2, "manifests": [manifest_desc]})
        )
        signed_payload = _canonical(
            {"root": root, "manifest": manifest_desc["digest"], "metadata": metadata_desc["digest"]}
        )
        signature = {
            "algorithm": "Ed25519",
            "keyId": key_id,
            "payload": base64.b64encode(signed_payload).decode("ascii"),
            "signature": base64.b64encode(private.sign(signed_payload)).decode("ascii"),
        }
        (staging / SIGNATURE_NAME).write_bytes(_canonical(signature))
        os.replace(staging, output)
        return output
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _load_public_key(value: bytes | Any):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if isinstance(value, Ed25519PublicKey):
        return value
    key = serialization.load_pem_public_key(value)
    if not isinstance(key, Ed25519PublicKey):
        raise OCIError("key_type", "信任公钥必须是 Ed25519")
    return key


def _blob(package: Path, descriptor: dict[str, Any]) -> bytes:
    digest = str(descriptor.get("digest") or "")
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise OCIError("digest_invalid", f"非法 blob 摘要 {digest}")
    path = package / "blobs" / "sha256" / digest.removeprefix("sha256:")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise OCIError("blob_missing", f"缺少 blob {digest}") from exc
    if len(data) > MAX_BLOB_BYTES or len(data) != descriptor.get("size") or _digest(data) != digest:
        raise OCIError("digest_mismatch", f"blob 摘要或大小不符 {digest}")
    return data


def _safe_extract(data: bytes, target: Path) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            members = archive.getmembers()
            if sum(member.size for member in members) > MAX_BLOB_BYTES:
                raise OCIError("package_too_large", "解包后内容超过上限")
            for member in members:
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts or chr(92) in member.name:
                    raise OCIError("unsafe_path", f"不安全归档路径 {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise OCIError("unsafe_link", f"归档不允许链接或特殊文件 {member.name}")
                destination = target.joinpath(*path.parts)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                destination.write_bytes(stream.read() if stream else b"")
    except (tarfile.TarError, OSError) as exc:
        raise OCIError("archive_invalid", f"插件层无法解包:{exc}") from exc


@dataclass
class VerifiedPackage:
    root: str
    manifests: dict[str, Manifest]
    directories: dict[str, Path]
    plan: dict[str, Any]


def verify_and_extract(package: Path, staging: Path, trusted_keys: dict[str, bytes | Any]) -> VerifiedPackage:
    if (package / "oci-layout").read_bytes() != _canonical({"imageLayoutVersion": "1.0.0"}):
        raise OCIError("layout", "不是受支持的 OCI layout")
    try:
        index = json.loads((package / "index.json").read_text(encoding="utf-8"))
        signature = json.loads((package / SIGNATURE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OCIError("package_invalid", f"OCI 索引或签名不可读:{exc}") from exc
    descriptors = index.get("manifests") or []
    if len(descriptors) != 1:
        raise OCIError("manifest_count", "离线包必须恰好有一个 OCI manifest")
    manifest_desc = descriptors[0]
    manifest_bytes = _blob(package, manifest_desc)
    manifest_doc = json.loads(manifest_bytes)
    root = str((manifest_doc.get("annotations") or {}).get("org.gweiops.root") or "")
    metadata_desc = manifest_doc.get("config") or {}
    expected_payload = _canonical(
        {"root": root, "manifest": manifest_desc["digest"], "metadata": metadata_desc.get("digest")}
    )
    try:
        payload = base64.b64decode(signature["payload"], validate=True)
        signed = base64.b64decode(signature["signature"], validate=True)
    except (KeyError, ValueError) as exc:
        raise OCIError("signature_invalid", "签名编码无效") from exc
    if payload != expected_payload or signature.get("algorithm") != "Ed25519":
        raise OCIError("signed_content_mismatch", "签名覆盖的根、manifest 或 metadata 与包不一致")
    key = trusted_keys.get(str(signature.get("keyId") or ""))
    if key is None:
        raise OCIError("untrusted_key", "签名 keyId 不在信任列表")
    from cryptography.exceptions import InvalidSignature

    try:
        _load_public_key(key).verify(signed, payload)
    except InvalidSignature as exc:
        raise OCIError("signature_invalid", "Ed25519 验签失败") from exc
    metadata_bytes = _blob(package, metadata_desc)
    metadata = json.loads(metadata_bytes)
    if metadata.get("root") != root:
        raise OCIError("root_mismatch", "OCI manifest 与 metadata 根制品不一致")
    manifests: dict[str, Manifest] = {}
    directories: dict[str, Path] = {}
    by_layer = {str(layer.get("digest")): layer for layer in manifest_doc.get("layers") or []}
    entries = metadata.get("plugins") or []
    if not entries:
        raise OCIError("empty_package", "metadata 没有插件")
    for entry in entries:
        release = str(entry.get("release") or "")
        layer_desc = by_layer.pop(str(entry.get("layer") or ""), None)
        if not release or release in manifests or layer_desc is None:
            raise OCIError("closure_invalid", f"插件 {release or '?'} 的层引用无效或重复")
        payload = _blob(package, layer_desc)
        target = staging / hashlib.sha256(release.encode("utf-8")).hexdigest()
        target.mkdir()
        _safe_extract(payload, target)
        manifest = Manifest.from_yaml(target / "plugin.yaml")
        if manifest.release != release or manifest_digest(manifest) != entry.get("digest"):
            raise OCIError("manifest_mismatch", f"{release}: 清单身份或摘要不符")
        if manifest.type != PluginType.BUNDLE and not manifest.endpoint:
            raise OCIError("unsafe_code_package", f"{release}: 离线外部插件必须使用 endpoint,不导入外来 Python 代码")
        manifests[release] = manifest
        directories[release] = target
    if by_layer:
        raise OCIError("unreferenced_layer", "包里有 metadata 未声明的插件层")
    registry = ReleaseRegistry()
    for release, manifest in manifests.items():
        registry.add_available(manifest, directories[release])
    plan = registry.plan(root)
    return VerifiedPackage(root, manifests, directories, plan)


class LocalOCIInstaller:
    """版本目录不可变;安装状态最后原子切换,失败不影响旧版本。"""

    def __init__(self, root: Path, trusted_keys: dict[str, bytes | Any]):
        self.root = root
        self.trusted_keys = trusted_keys
        self.releases = root / "releases"
        self.state_path = root / "installations.json"
        self.releases.mkdir(parents=True, exist_ok=True)

    def _state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"schemaVersion": 1, "slots": {}}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def state(self) -> dict[str, Any]:
        return self._state()

    def _save(self, state: dict[str, Any]) -> None:
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_bytes(_canonical(state))
        os.replace(temporary, self.state_path)

    def _release_dir(self, release: str) -> Path:
        return self.releases / hashlib.sha256(release.encode("utf-8")).hexdigest()

    def install(self, package: Path, *, slot: str = "") -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="staging-", dir=self.root))
        try:
            verified = verify_and_extract(package, staging, self.trusted_keys)
            slot = slot or verified.manifests[verified.root].name
            state = self._state()
            record = state["slots"].get(slot) or {
                "current": "", "previous": "", "status": "uninstalled", "packages": {}
            }
            state["slots"][slot] = record
            current = record.get("current") or ""
            if record.get("status") == "installed" and current == verified.root:
                return dict(record, slot=slot, changed=False)
            for release, source in verified.directories.items():
                destination = self._release_dir(release)
                if destination.exists():
                    existing = Manifest.from_yaml(destination / "plugin.yaml")
                    if manifest_digest(existing) != manifest_digest(verified.manifests[release]):
                        raise OCIError("immutable_release", f"{release}: 已安装目录内容不同")
                    continue
                temporary = self.releases / (destination.name + ".tmp")
                if temporary.exists():
                    shutil.rmtree(temporary)
                shutil.copytree(source, temporary)
                os.replace(temporary, destination)
            record["packages"][verified.root] = {
                "releases": sorted(verified.manifests),
                "digest": verified.plan["root"]["digest"],
                "digests": {release: manifest_digest(manifest) for release, manifest in verified.manifests.items()},
            }
            record["previous"] = current if current and current != verified.root else record.get("previous", "")
            record["current"] = verified.root
            record["status"] = "installed"
            record["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._save(state)
            return dict(record, slot=slot, changed=True)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def rollback(self, slot: str) -> dict[str, Any]:
        state = self._state()
        record = state["slots"].get(slot)
        if not record or not record.get("previous"):
            raise OCIError("rollback_unavailable", "没有可回滚的旧版本")
        target = record["previous"]
        package = record["packages"].get(target) or {}
        for release in package.get("releases") or []:
            manifest = Manifest.from_yaml(self._release_dir(release) / "plugin.yaml")
            expected = (package.get("digests") or {}).get(release)
            if expected and manifest_digest(manifest) != expected:
                raise OCIError("digest_mismatch", f"{release}: 已安装清单摘要不符")
        record["current"], record["previous"] = target, record["current"]
        record["status"] = "installed"
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._save(state)
        return dict(record, slot=slot, changed=True)

    def uninstall(self, slot: str) -> dict[str, Any]:
        state = self._state()
        record = state["slots"].get(slot)
        if not record:
            raise OCIError("not_installed", f"{slot} 未安装")
        record["status"] = "uninstalled"
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._save(state)
        return dict(record, slot=slot, changed=True)

    def registry(self, slot: str) -> ReleaseRegistry:
        state = self._state()
        record = state["slots"].get(slot)
        if not record or record.get("status") != "installed":
            raise OCIError("not_active", f"{slot} 没有活动安装")
        package = record["packages"][record["current"]]
        registry = ReleaseRegistry()
        for release in package["releases"]:
            directory = self._release_dir(release)
            manifest = Manifest.from_yaml(directory / "plugin.yaml")
            expected = (package.get("digests") or {}).get(release)
            if expected and manifest_digest(manifest) != expected:
                raise OCIError("digest_mismatch", f"{release}: 已安装清单摘要不符")
            registry.add_available(manifest, directory)
        registry.plan(record["current"])
        return registry


__all__ = ["LocalOCIInstaller", "OCIError", "VerifiedPackage", "build_offline_package", "verify_and_extract"]
