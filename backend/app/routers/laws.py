"""GET /api/laws/search：BM25 原始检索，用于调试与联调。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models import SearchResponse
from app.services import retrieval

router = APIRouter(prefix="/api", tags=["laws"])


@router.get("/laws/search", response_model=SearchResponse, summary="法条 BM25 检索")
def search_laws(
    q: str = Query(default="", description="查询关键词，不能为空"),
    domain: str | None = Query(default=None, description="领域提示，阶段一不参与打分"),
    top_k: int = Query(default=15, ge=1, le=50, description="返回条数"),
) -> SearchResponse:
    """不做重排，直接返回 BM25 命中结果，便于观察召回质量。"""
    query = (q or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="查询关键词 q 不能为空")
    results = retrieval.search(query, top_k=top_k, domain=domain)
    return SearchResponse(query=query, count=len(results), results=results)
