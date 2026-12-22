# tests/test_integration/test_core_version_boundary.py
"""核心版本号那一处与内置插件 `requires.core` 的边界。

`CORE_VERSION` 是唯一的版本来源(`/api/health`、OpenAPI、MCP 的 serverInfo 都读它),
但内置的 v3 清单各自写了 `requires.core: ">=0.1.0 <0.2.0"`。两处现在都对得上,
是因为它们恰好都是 0.1.0 —— 哪一天只把 `CORE_VERSION` 升到 0.2.0,`plan()` 会判
`core_incompatible`,那几个内置包(含 SaaS 根 Bundle)就一个都不装了,而报错只在
运行期的 record.error 里。所以这里把"升版本时必须一起改清单"变成一条会红的判据。

同时钉住:pyproject 的版本与 `CORE_VERSION` 同一份事实,不能只改一边。
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.version import Version

from engine.plugin_manager.bundle import CORE_VERSION, _core_spec
from engine.plugin_manager.manifest import Manifest

ROOT = Path(__file__).resolve().parents[2]
BUILTIN = ROOT / "plugins" / "builtin"


def _manifests() -> list[tuple[Path, Manifest]]:
    out = []
    for path in sorted(BUILTIN.rglob("*.yaml")):
        # 只有 v3 的清单才有 requires.core;v2 的不需要在加载期读出来
        try:
            manifest = Manifest.from_yaml(path)
        except Exception:  # noqa: BLE001 - Bundle 与别的清单形状不同,不是这条判据的对象
            continue
        out.append((path, manifest))
    return out


def test_requires_core_of_every_builtin_accepts_this_core_version():
    found = [(path, manifest) for path, manifest in _manifests() if manifest.requires_core]
    assert found, "没有任何内置清单声明 requires.core?那这条判据没意义"

    rejected = []
    for path, manifest in found:
        if Version(CORE_VERSION) not in _core_spec(manifest.requires_core):
            rejected.append(f"{path.relative_to(ROOT)}: {manifest.requires_core}")
    assert not rejected, (
        f"CORE_VERSION={CORE_VERSION},但这些内置清单不认它:"
        + ", ".join(rejected)
        + " —— 升核心版本要一起改它们,否则它们会在加载期被判 core_incompatible"
    )


def test_the_pyproject_version_is_the_same_fact_as_core_version():
    raw = tomllib.loads((ROOT / "engine" / "pyproject.toml").read_text(encoding="utf-8"))
    assert raw["project"]["version"] == CORE_VERSION


def test_core_version_is_a_valid_semver():
    parsed = Version(CORE_VERSION)
    assert parsed.major >= 0
