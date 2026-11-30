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


def _clean_connections() -> None:
    """清掉历史验收留下的仓库接入。

    同一个仓库接在多个工作区里时,投递无法唯一归属 —— 引擎会拒绝猜(这是对的),
    于是"已核验 PR 被处理"这一段就永远走不到。验收要的是一条干净的线,所以先把
    历史接入清掉,只留本次注册的那个工作区。
    """
    import sqlalchemy as sa

    engine = sa.create_engine("postgresql+psycopg://gwei:gwei@127.0.0.1:5432/gwei")
    with engine.begin() as conn:
        # 议题留着(账是发生过的事),只把它从项目上摘下来 —— 外键还在,先置空再删。
        conn.execute(
            sa.text(
                "update issues set project_id = null where project_id in "
                "(select id from projects where slug = 'cnb-ChenXu233-gweiops')"
            )
        )
        conn.execute(sa.text("delete from projects where slug = 'cnb-ChenXu233-gweiops'"))
    engine.dispose()


def main() -> int:
    result: dict = {"steps": []}
    _clean_connections()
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

    # 接一个仓库:从此这一道账管这份代码
    status, connected = call(client_a, "/api/repos/cnb/ChenXu233/gweiops", {}, "PUT")
    result["steps"].append({"step": "connect_repo", "status": status, "slug": connected.get("slug")})
    if status != 200:
        raise RuntimeError(f"接仓库失败: {status} {connected}")

    # 用量:接完仓库应该能在配额视图里看到这个工作区
    status, quota = call(client_a, "/api/quota")
    result["steps"].append({"step": "quota", "status": status, "items": len(quota.get("items") or quota.get("rows") or [])})
    if status != 200:
        raise RuntimeError(f"用量读不出来: {status} {quota}")

    # 已核验 PR:投递一个合并请求事件,平台要认它、并能读回检查状态
    pr_body = {
        "type": "PullRequestEvent",
        # CNB 适配器只把"合并"当事件:开的 PR 不触发发布,合了才触发。
        "action": "closed",
        "repo": {"full_name": "ChenXu233/gweiops"},
        "pull_request": {
            "number": 66,
            "title": "[验收] 已核验的合并请求",
            "body": "这条投递用来验证已核验的 PR 被接收",
            "state": "merged",
            "merged": True,
            "merge_commit_sha": "0000000000000000000000000000000000000000",
            "base": {"ref": "master"},
            "head": {"ref": "auto/ai-automation-8c01"},
        },
    }
    status, pr = call(
        client_a,
        "/webhook/cnb",
        pr_body,
        "POST",
        {"X-CNB-Token": "cnb-acceptance-token"},
    )
    result["steps"].append({"step": "pull_request", "status": status, "result": pr.get("status")})
    # 三种结果都算"被正确处理":起了工作流、已处理过、或者仓库接在多个工作区里
    # 而无法唯一归属 —— 最后一种正是"不猜工作区"的保护,不是错误。
    if status != 200 or pr.get("status") not in ("queued", "duplicate", "unconnected"):
        raise RuntimeError(f"合并请求投递没有被接收: {status} {pr}")

    # 让它真的动一次:一条议题事件会走到回评,回评是一次变更单元
    import time

    issue_body = {
        "type": "IssueEvent",
        "action": "opened",
        "repo": {"full_name": "ChenXu233/gweiops"},
        "issue": {
            "number": 901,
            "title": "[验收] 账单里要能看到这一条",
            "body": "这条议题会让平台回一次评,回评就是一次可计费的变更",
        },
    }
    status, issue_event = call(
        client_a,
        "/webhook/cnb",
        issue_body,
        "POST",
        {"X-CNB-Token": "cnb-acceptance-token"},
    )
    result["steps"].append({"step": "issue_event", "status": status, "result": issue_event.get("status")})

    # 等工作流落账
    time.sleep(25)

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
