"""FastAPI 应用入口。

启动时加载法条索引；法条库为空也允许启动，但 `/api/chat` 会返回 503 中文提示。
日志只输出元信息（路径、条数、耗时、token 数），不输出用户正文与任何密钥。
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import APP_NAME, ROOT_DIR, __version__

# 必须在导入 services 之前加载 .env：法条索引单例在导入时就会读取 LAW_DIR。
try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - 未安装时降级为只读系统环境变量
    load_dotenv = None  # type: ignore[assignment]

if load_dotenv is not None:
    load_dotenv(ROOT_DIR / ".env")

from app.models import HealthResponse
from app.routers import chat as chat_router
from app.routers import laws as laws_router
from app.routers import lawyers as lawyers_router
from app.routers import review as review_router
from app.services import retrieval

logger = logging.getLogger(__name__)

DEFAULT_CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def _configure_logging() -> None:
    """统一日志格式；级别 INFO，只打印元信息。"""
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _cors_origins() -> list[str]:
    """从 CORS_ORIGINS 读取允许的前端地址。"""
    raw = os.getenv("CORS_ORIGINS", "")
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时构建 BM25 索引，关闭时无事可做（无状态、无连接池需要释放）。"""
    _configure_logging()
    logger.info("%s v%s 启动中", APP_NAME, __version__)
    retrieval.reload()
    stats = retrieval.article_count()
    logger.info(
        "法条库加载完成：目录=%s 条数=%s 法律部数=%s",
        retrieval.service.directory,
        stats.get("total"),
        stats.get("laws"),
    )
    yield
    logger.info("%s 已停止", APP_NAME)


app = FastAPI(
    title=f"{APP_NAME}（阶段一）",
    version=__version__,
    description="多律师人设的中文法律咨询系统：BM25 法条检索 + 用户自带模型的 OpenAI 兼容转发。",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(chat_router.router)
app.include_router(laws_router.router)
app.include_router(lawyers_router.router)
app.include_router(review_router.router)

# 阶段一不实现领域分类，`POST /api/classify` 故意不注册（详见 docs/问题清单.md 第 4 条）。


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """把 pydantic 校验错误转成中文 detail，避免前端弹出英文报错。"""
    first_field = "请求体"
    errors = exc.errors()
    if errors:
        location = [str(part) for part in errors[0].get("loc", []) if str(part) != "body"]
        if location:
            first_field = ".".join(location)
    logger.info("请求参数校验失败：path=%s field=%s", request.url.path, first_field)
    return JSONResponse(
        status_code=422,
        content={"detail": f"请求参数不合法：{first_field}"},
    )


@app.get("/api/health", response_model=HealthResponse, tags=["meta"], summary="健康检查")
def health() -> HealthResponse:
    """返回服务状态与法条库规模（空库时 articles=0）。"""
    stats = retrieval.article_count()
    return HealthResponse(
        status="ok",
        articles=int(stats.get("total", 0)),
        laws=int(stats.get("laws", 0)),
        version=__version__,
    )


@app.get("/", tags=["meta"], summary="服务信息")
def index() -> dict[str, str]:
    """根路径返回极简服务信息，方便确认服务已启动。"""
    return {"name": APP_NAME, "version": __version__, "docs": "/docs", "health": "/api/health"}
