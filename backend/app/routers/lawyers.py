"""GET /api/lawyers：返回律师人设配置（不含任何密钥字段）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.models import Lawyer
from app.services import routing

router = APIRouter(prefix="/api", tags=["lawyers"])


@router.get("/lawyers", response_model=list[Lawyer], summary="律师人设列表")
def list_lawyers() -> list[Lawyer]:
    """读取 config/lawyers.yaml 并返回律师列表。"""
    lawyers = routing.load_lawyers()
    if not lawyers:
        raise HTTPException(status_code=500, detail="律师配置缺失或为空，请检查 config/lawyers.yaml")
    return lawyers
