# engine/api/routes/incidents.py
"""事故报告 API —— 这一场到底怎么了。

它与账本是两件事:账本说哪几处被改了,事故说整场的结论。一次事故的变更
用 `GET /api/changes?incident=` 捞;整场的经过与结论从这里看。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from engine.api.auth import workspace_access
from engine.api.schemas import IncidentDTO, IncidentListDTO
from engine.incidents import create_incident_store

def _need_changes_read(request: Request) -> None:
    from engine.api.auth import require

    require(request, "changes.read")


router = APIRouter(dependencies=[Depends(_need_changes_read)])


@router.get("/api/incidents")
async def list_incidents(
    request: Request,
    limit: int = 50,
    status: str = "",
    service: str = "",
    resource: str = "",
    severity: str = "",
    owner: str = "",
    environment: str = "",
) -> IncidentListDTO:
    """最近的在前。status 停在 open 的那几行,就是开了没收口的事故。

    三个筛选都作用在同一批行上:状态看事故本身,服务与资源看它落在哪儿
    (`location.ref` / `location.name`)。筛完才截断,不然"筛出 3 条"可能
    只是"最近 50 条里筛出 3 条"。
    """
    tenant = workspace_access(request)
    rows = await create_incident_store().list(tenant=tenant, limit=limit)

    def matches(row: dict) -> bool:
        if status and str(row.get("status") or "") != status:
            return False
        location = row.get("location") or {}
        ref = str(location.get("ref") or "")
        name = str(location.get("name") or "")
        if service and service not in (ref, name):
            return False
        if resource and resource not in (ref, name):
            return False
        if severity and str(row.get("severity") or "") != severity:
            return False
        if owner and str(row.get("owner") or "") != owner:
            return False
        if environment and str(row.get("environment") or "") != environment:
            return False
        return True

    kept = [row for row in rows if matches(row)]
    return IncidentListDTO(items=kept, total=len(kept))


@router.get("/api/incidents/{incident_id}")
async def get_incident(
    incident_id: str, request: Request
) -> IncidentDTO:
    tenant = workspace_access(request)
    row = await create_incident_store().get(incident_id, tenant=tenant)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown incident")
    return IncidentDTO(**row)
