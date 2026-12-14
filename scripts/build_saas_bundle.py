# scripts/build_saas_bundle.py
"""生成 SaaS 根 Bundle 清单。

子插件的 digest 必须**算**出来,不能手填:它是"这一版子插件"的身份,手填的
摘要会在子插件一改就变成谎话。这个脚本读每个子插件的清单、算摘要、写回
`plugins/builtin/saas/bundle.yaml`。

改了任何子插件之后重跑它,再提交生成的清单。
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.plugin_manager.bundle import manifest_digest  # noqa: E402
from engine.plugin_manager.manifest import Manifest  # noqa: E402

SAAS = ROOT / "plugins" / "builtin" / "saas"

# 根 Bundle 的子插件。required 是"托管实例缺了它就算没开成"。
CHILDREN = (
    ("onboarding", True),
    ("plans", True),
    ("billing", True),
    ("catalog", False),
    ("ops", False),
)


def main() -> int:
    children = []
    for directory, required in CHILDREN:
        manifest = Manifest.from_yaml(SAAS / directory / "plugin.yaml")
        children.append(
            {
                "id": manifest.name,
                "release": manifest.release,
                "digest": manifest_digest(manifest),
                "required": required,
            }
        )
    # 键名照清单的词法写:`apiVersion` 与 `requires.core`。写成 snake_case 时
    # 加载器不认识,会静默落回 v2,而文件看上去声明了 v3。
    bundle = {
        "name": "saas-bundle",
        "version": "1.0.0",
        "type": "bundle",
        "description": "SaaS 实例的经营面:注册开通、套餐、计费、托管目录、运营台",
        "apiVersion": "v3",
        "requires": {"core": ">=0.1.0 <0.2.0"},
        "children": children,
        # 经营面属于托管实例:自建实例装上引擎不该自动长出账单。
        "default_enabled": False,
    }
    target = SAAS / "bundle.yaml"
    target.write_text(
        yaml.safe_dump(bundle, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    print(f"wrote {target.relative_to(ROOT)} with {len(children)} children")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
