# engine/api/routes/billing.py
"""月度用量账单:每一行都能回到变更账本或 LLM 持久化计量。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from engine.api.auth import require, workspace_access
from engine.billing.service import build_bill

router = APIRouter()


class BillingLineDTO(BaseModel):
    id: str
    kind: str
    resource: str
    quantity: int
    unit: str
    occurred_at: str
    evidence: dict[str, Any]


class BillingMismatchDTO(BaseModel):
    kind: str
    resource: str
    expected: int
    actual: int
    difference: int
    reason: str


class BillingDTO(BaseModel):
    tenant: str
    month: str
    lines: list[BillingLineDTO]
    mismatches: list[BillingMismatchDTO]
    totals: dict[str, int]


@router.get("/api/billing/{month}", response_model=BillingDTO)
async def monthly_bill(month: str, request: Request) -> BillingDTO:
    require(request, "settings.read")
    tenant = workspace_access(request) or ""
    try:
        return BillingDTO(**await build_bill(tenant, month))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


__all__ = ["router"]
