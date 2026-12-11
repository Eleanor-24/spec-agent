"""应用入口：装配服务、跑迁移、挂路由。

启动顺序刻意如此：
  1. 配置校验（fail closed，配置错就别启动）
  2. 连接池（后面所有操作都依赖它）
  3. 迁移（表结构先就位，否则业务代码一查就炸）
  4. BM25 索引（从库加载，空库也允许启动，只是 ready 检查会返回 503）
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.supervisor import ReportDeps, build_report_graph
from app.api import admin as admin_api
from app.api import chat as chat_api
from app.api import health as health_api
from app.api import metrics as metrics_api
from app.api import report as report_api
from app.api import stats as stats_api
from app.config import get_settings
from app.cache import get_cache, init_cache
from app.db.migrate import migrate
from app.db.pool import close_pool, init_pool
from app.knowledge.bm25 import BM25Index
from app.knowledge.ingest import rebuild_bm25
from app.knowledge.retriever import Retriever
from app.llm.client import LLMClient
from app.obs.logging import setup_logging
from app.tools.builtin import register_all

logger = logging.getLogger(__name__)


@dataclass
class Services:
    settings: object
    llm: LLMClient
    retriever: Retriever
    registry: object
    report_graph: object = None
    checkpointer_cm: object = None
    bm25_docs: int = 0
    ingest_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    logger.info("启动中 %s", settings.masked())

    pool = await init_pool(settings)
    applied = await migrate(pool, settings.migrations_dir)
    if applied:
        logger.info("本次应用迁移: %s", ", ".join(applied))

    # 缓存是优化不是依赖：连不上就退化为不缓存，不影响启动
    await init_cache(settings).connect()

    llm = LLMClient(settings)
    try:
        bm25 = await rebuild_bm25(pool)
    except Exception as exc:  # noqa: BLE001 索引加载失败不阻塞启动，ready 会报 503
        logger.error("BM25 加载失败: %s", exc)
        bm25 = BM25Index()

    app.state.services = Services(
        settings=settings,
        llm=llm,
        retriever=Retriever(settings, llm, bm25),
        registry=register_all(),
        bm25_docs=bm25.doc_count,
    )

    # 月报链路依赖 checkpointer；初始化失败不影响主链路（qa/data 仍可用）
    services = app.state.services
    try:
        checkpointer_cm = AsyncPostgresSaver.from_conn_string(settings.pg_dsn)
        checkpointer = await checkpointer_cm.__aenter__()
        await checkpointer.setup()
        services.checkpointer_cm = checkpointer_cm
        services.report_graph = build_report_graph(
            ReportDeps(settings=settings, llm=llm,
                       retriever=services.retriever, registry=services.registry),
            checkpointer,
        )
        logger.info("月报多 Agent 链路已启用（checkpointer=postgres）")
    except Exception:  # noqa: BLE001
        logger.exception("checkpointer 初始化失败，月报链路关闭")
        services.report_graph = None

    logger.info("启动完成 bm25_chunks=%d tools=%d report=%s",
                bm25.doc_count, len(services.registry.tools),
                bool(services.report_graph))

    try:
        yield
    finally:
        if services.checkpointer_cm is not None:
            try:
                await services.checkpointer_cm.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                logger.warning("checkpointer 关闭异常")
        cache = get_cache()
        if cache is not None:
            await cache.close()
        await llm.close()
        await close_pool()
        logger.info("已关闭")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="spec-agent",
        version=settings.app_version,
        description="水利水电工程建设垂域 AI Agent：条文问答、数据查询、报告起草、四预",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173",
                       "http://localhost:8080"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Admin-Token"],
    )

    @app.middleware("http")
    async def guard(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    app.include_router(health_api.router)
    app.include_router(chat_api.router)
    app.include_router(admin_api.router)
    app.include_router(report_api.router)
    app.include_router(metrics_api.router)
    app.include_router(stats_api.router)

    # 前端是 Vite 构建的 Vue 3 应用：优先挂 dist。
    # 未构建时明确返回 503，避免把 Vite 源码当静态页发出去（浏览器会拿到裸 TS）。
    web_dir = Path(__file__).resolve().parents[1] / "web"
    dist_dir = web_dir / "dist"
    if (dist_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="web")
    else:
        @app.get("/", include_in_schema=False)
        async def frontend_not_built():
            return JSONResponse(
                status_code=503,
                content={
                    "code": "WEB_NOT_BUILT",
                    "message": "前端尚未构建，请在 web/ 目录执行 npm install && npm run build",
                },
            )
    return app


app = create_app()
