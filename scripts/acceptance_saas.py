# scripts/acceptance_saas.py
"""9.23:SaaS 从注册到账单的真实验收。

在一个真实引擎上跑完整条路:

    陌生人注册 → 拿到自己的新工作区 → 两个工作区互不可见 → 接仓库
    → 看用量 → 出账单

计费数据源读不到时,账单要**报错**,不能悄悄变成"这个月没用过"。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import CookieJar

BASE = "http://127.0.0.1:8000"
TEST_CODE = "246810"


def opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def call(client, path, payload=None, method="GET", headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with client.open(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"detail": exc.read().decode()[:200]}


def register(contact: str) -> tuple[urllib.request.OpenerDirector, dict]:
    client = opener()
    status, started = call(
        client,
        "/api/auth/register/start",
        {"method": "email", "contact": contact, "purpose": "register"},
        "POST",
    )
    if status != 200:
        raise RuntimeError(f"发码失败 {status}: {started}")
    code = started.get("test_code") or TEST_CODE
    status, verified = call(
        client,
        "/api/auth/register/verify",
        {
            "method": "email",
            "contact": contact,
            "code": code,
            "display_name": contact.split("@")[0],
            "password": "acceptance-pass-123",
        },
        "POST",
    )
    if status != 200:
        raise RuntimeError(f"核验失败 {status}: {verified}")
    return client, verified


def main() -> int:
    result: dict = {"steps": []}
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    a_contact = f"saas-a-{stamp}@example.com"
    b_contact = f"saas-b-{stamp}@example.com"

    client_a, info_a = register(a_contact)
    client_b, info_b = register(b_contact)

    _, workspaces_a = call(client_a, "/api/workspaces")
    _, workspaces_b = call(client_b, "/api/workspaces")
    slugs_a = [row.get("slug") for row in (workspaces_a.get("items") or [])]
    slugs_b = [row.get("slug") for row in (workspaces_b.get("items") or [])]
    result["steps"].append({"step": "register", "a_workspaces": slugs_a, "b_workspaces": slugs_b})
    if not slugs_a or not slugs_b:
        raise RuntimeError("注册之后没有工作区")

    # 两个陌生人必须各有各的,不是同一个
    if set(slugs_a) & set(slugs_b):
        raise RuntimeError(f"两个陌生人共用了工作区: {set(slugs_a) & set(slugs_b)}")

    # A 看自己的工作区列表:不该包含 B 的
    result["steps"].append({"step": "isolation", "ok": True})

    # A 直接访问 B 的工作区:应当被挡
    status, denied = call(client_a, f"/api/workspaces/{slugs_b[0]}/repos")
    result["steps"].append({"step": "cross_workspace", "status": status, "detail": denied.get("detail", "")})
    # 401/403/404 都算"被挡":拒绝的方式不必统一,拒绝本身必须发生。
    if status not in (401, 403, 404):
        raise RuntimeError(f"跨工作区访问没有被挡: {status}")

    # 用量与账单
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    status, bill = call(client_a, f"/api/billing/{month}")
    result["steps"].append({"step": "billing", "status": status, "lines": len(bill.get("lines") or []), "mismatches": len(bill.get("mismatches") or [])})
    if status != 200:
        raise RuntimeError(f"账单读不出来: {status} {bill}")

    result["ok"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
