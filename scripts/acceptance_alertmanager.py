# scripts/acceptance_alertmanager.py
"""对正在运行的真实 Alertmanager 验收环境做只读断言与一次重复投递。"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(url: str, *, token: str = "", payload: dict | None = None) -> tuple[int, object]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Gwei-Token"] = token
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with LOCAL.open(request, timeout=5) as response:
        body = response.read().decode("utf-8")
        return response.status, json.loads(body) if body else None


def wait_for(fn, timeout_s: float = 120):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception as exc:  # 启动期间连接拒绝,继续到 deadline
            last = exc
        time.sleep(2)
    raise TimeoutError(f"验收等待超时:{last or '没有满足条件的数据'}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", default="http://127.0.0.1:8000")
    parser.add_argument("--alertmanager", default="http://127.0.0.1:9093")
    parser.add_argument("--console-token", default="console-operate-token-2026")
    parser.add_argument("--webhook-token", default="gwei-alert-acceptance-token")
    args = parser.parse_args()
    engine = args.engine.rstrip("/")
    alertmanager = args.alertmanager.rstrip("/")
    wait_for(lambda: call(engine + "/api/health")[1])

    alerts = wait_for(
        lambda: [
            row
            for row in call(alertmanager + "/api/v2/alerts")[1]
            if row.get("labels", {}).get("alertname") == "GweiAcceptanceHighMemory"
        ]
    )
    alert = alerts[0]
    incident = wait_for(
        lambda: next(
            (
                row
                for row in call(engine + "/api/incidents", token=args.console_token)[1]["items"]
                if row.get("signal_source") == "alertmanager"
            ),
            None,
        )
    )
    changes = wait_for(
        lambda: [
            row
            for row in call(
                engine + "/api/changes?incident=" + incident["id"], token=args.console_token
            )[1]["items"]
            if (row.get("effect") or {}).get("capability") == "scan.todos"
                and row.get("verdict") == "kept"
        ]
    )
    unit = changes[0]
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": alert["labels"],
                "annotations": alert["annotations"],
                "startsAt": alert["startsAt"],
                "fingerprint": alert["fingerprint"],
            }
        ]
    }
    status, duplicate = call(
        engine + "/webhook/alertmanager", token=args.webhook_token, payload=payload
    )
    assert status == 200 and duplicate.get("status") == "duplicate", duplicate
    print(
        json.dumps(
            {
                "incident": incident["id"],
                "unit": unit["id"],
                "verdict": unit["verdict"],
                "fingerprint": alert["fingerprint"],
                "duplicate": duplicate,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
