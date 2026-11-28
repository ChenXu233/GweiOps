# engine/plugin_manager/catalog.py
"""远程目录的状态。

离线发行里没有目录:这不是故障,是这一档的常态。配了目录但连不上时,
如实说“不可达”,并让离线包安装照常进行 —— 目录只是发现渠道,不是安装前提。
"""

from __future__ import annotations

from typing import Any


def catalog_status(url: str = "", *, timeout_s: float = 5.0) -> dict[str, Any]:
    """返回目录状态:{configured, reachable, url, reason}。不抛异常。"""
    target = str(url or "").strip()
    if not target:
        return {
            "configured": False,
            "reachable": False,
            "url": "",
            "reason": "没有配置远程目录;这一档只用离线包安装",
        }
    try:
        from urllib.error import URLError
        from urllib.request import urlopen

        with urlopen(target, timeout=timeout_s) as response:  # noqa: S310 - 地址来自部署配置
            code = getattr(response, "status", 200)
        return {"configured": True, "reachable": True, "url": target, "reason": f"HTTP {code}"}
    except (URLError, OSError, ValueError) as exc:
        return {
            "configured": True,
            "reachable": False,
            "url": target,
            "reason": f"目录不可达:{type(exc).__name__}: {exc}"[:240],
        }


__all__ = ["catalog_status"]
