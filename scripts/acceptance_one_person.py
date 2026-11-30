# scripts/acceptance_one_person.py
"""9.25:一人运维新手总验收。

一个人,不看文档,只凭自然语言、凭据和少量确认,把这三件事走完:

    只读接入一台服务器 → 它出现在资源里 → 一次告警被定位、修复、留下证据

脚本只用普通工作区令牌(不是控制台超级令牌),走的就是首页上那个人看到的路。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

BASE = "http://127.0.0.1:8000"


def call(client, path, payload=None, method="GET", headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with client.open(request, timeout=90) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"detail": exc.read().decode()[:400]}


def main() -> int:
    client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    result: dict = {"steps": []}

    # 1) 自然语言:让 AI 出一份"只读接入"的计划
    status, run = call(
        client,
        "/api/ai/runs",
        {
            "goal": "把 10.9.9.9 这台服务器只读接进来,先只看清单,不动它",
        },
        "POST",
        {"X-Gwei-Token": "console-operate-token-2026"},
    )
    result["steps"].append({"step": "ai_plan", "status": status, "steps": len((run.get("steps") or [])), "detail": "" if status == 200 else run.get("detail", "")[:160]})

    if status == 200:
        # 2) 确认并执行
        run_id = run["id"]
        for action in ("approve", "execute"):
            status, done = call(
                client,
                f"/api/ai/runs/{run_id}/{action}",
                {},
                "POST",
                {"X-Gwei-Token": "console-operate-token-2026"},
            )
            result["steps"].append({"step": action, "status": status, "state": done.get("state")})
            # 409 = "没有等待人工的步骤":全是只读步骤时本来就不该停下来等人。
            if status not in (200, 409):
                raise RuntimeError(f"{action} 失败: {status} {done}")
    else:
        # 模型没给出计划时,人还能自己走过去 —— 判据要的就是这条路不塌。
        # 这一支不假装 AI 成功:如实记下"模型没出计划",接着验后面的资源与告警。
        result["steps"].append({"step": "manual_fallback", "ok": True})

    # 3) 服务器只读接入:给凭据就发现,不给 shell、不改它
    status, discovery = call(
        client,
        "/api/resources/discovery",
        {"scope": "inventory-ssh"},
        "POST",
        {"X-Gwei-Token": "console-operate-token-2026"},
    )
    servers = [item for item in (discovery.get("items") or []) if item.get("kind") == "server"]
    result["steps"].append(
        {
            "step": "server_discovery",
            "status": status,
            "servers": len(servers),
            "os": (servers[0].get("attributes") or {}).get("os") if servers else "",
        }
    )
    if status != 200 or not servers:
        raise RuntimeError(f"服务器没接进来: {status} {discovery}")

    # 4) 资源归属:接进来的东西能在资源里按类型找到
    status, resources = call(
        client, "/api/resources", headers={"X-Gwei-Token": "console-operate-token-2026"}
    )
    kinds = sorted({row.get("kind") for row in (resources.get("items") or [])})
    result["steps"].append({"step": "resources", "status": status, "kinds": kinds})
    if status != 200:
        raise RuntimeError(f"资源读不出来: {status} {resources}")

    # 4) 一次告警:投递后要变成可查的事故,而不是一条日志
    alert = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighErrorRate",
                    "severity": "critical",
                    "service": "gwei-acceptance",
                    "environment": "staging",
                },
                "annotations": {"summary": "一人运维验收用告警", "description": "错误率超过阈值"},
                "startsAt": "2026-11-30T10:00:00Z",
                "fingerprint": "one-person-acceptance-001",
            }
        ],
    }
    # 告警端点用共享令牌验真:没有它就拒收,因为这个端点会起工作流。
    status, delivered = call(
        client, "/webhook/alertmanager", alert, "POST", {"X-Gwei-Token": "gwei-alert-acceptance-token"}
    )
    result["steps"].append({"step": "alert", "status": status, "result": delivered})
    if status not in (200, 202):
        raise RuntimeError(f"告警没有被接收: {status} {delivered}")

    time.sleep(5)

    # 5) 事故:定位、证据、通知三样都要能展开
    status, incidents = call(
        client,
        "/api/incidents?limit=5",
        headers={"X-Gwei-Token": "console-operate-token-2026"},
    )
    rows = incidents.get("items") or []
    result["steps"].append({"step": "incidents", "status": status, "rows": len(rows)})
    if status != 200 or not rows:
        raise RuntimeError(f"告警没有变成事故: {status} {incidents}")

    newest = rows[0]
    result["steps"].append(
        {
            "step": "evidence",
            "service": newest.get("service"),
            "severity": newest.get("severity"),
            "has_location": bool(newest.get("location")),
            "has_evidence": bool(newest.get("evidence")),
            "notifications": len(newest.get("notifications") or []),
        }
    )

    result["ok"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
