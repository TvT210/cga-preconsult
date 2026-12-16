"""FastAPI 应用入口。

启动：`python -m uvicorn app.main:app --reload --port 8000`（在 backend/ 目录下执行）
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.api import (
    EnvelopeRoute,
    admin,
    alerts,
    assessments,
    auth,
    dialogue,
    elder,
    evidence,
    followups,
    knowledge,
    matching,
    patients,
    quality,
    realtime,
    reports,
    reviews,
    scales,
    system_info,
)
from app.core.config import settings
from app.db.init_db import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时建表并播种（幂等），并记录事件循环供实时通知投递。"""
    init_db(seed=True)
    # 采集质量的阈值变了就留一条审计（A-14）。失败不能挡住启动：
    # 这是「事后可追溯」的附加信息，不是服务能不能起来的条件。
    try:
        from app.db.base import SessionLocal
        from app.services.audit import record_threshold_snapshot
        from app.services.collection_quality import (
            normalize_scale_overrides,
            thresholds_from_settings,
        )

        with SessionLocal() as db:
            # 全局阈值与按量表分档表（A-16）一起留痕：只改分档表也要写新快照。
            record_threshold_snapshot(
                db,
                thresholds_from_settings(settings),
                scale_overrides=normalize_scale_overrides(
                    getattr(settings, "quality_scale_overrides", None)
                ),
            )
    except Exception:  # noqa: BLE001 - 启动审计失败不影响主流程
        pass
    # 同步路由在线程池里执行，广播任务需要投递回主事件循环
    realtime.manager.bind_loop(asyncio.get_running_loop())
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="老年人就医前预问诊与老年综合评估系统 API（依据 WS/T 888—2026 附录 B）",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    # 放行局域网私有网段来源：手机扫码访问时 Origin 是 http://192.168.x.x:3000，
    # 不在固定白名单里，不放行会被浏览器拦掉所有请求。
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"code": exc.status_code, "message": str(exc.detail), "data": None})


@app.get("/health")
def health():
    return {"status": "ok", "app": settings.app_name, "version": "0.1.0"}


# FastAPI 0.16x 的 include_router 不会传递子路由的自定义 route_class，
# 这里用中间件统一封装响应信封 {code, message, data}，与版本无关。
app.router.route_class = EnvelopeRoute


@app.middleware("http")
async def envelope_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if not path.startswith(settings.api_prefix) or response.status_code != 200:
        return response
    media_type = response.headers.get("content-type", "")
    if not media_type.startswith("application/json"):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    try:
        payload = json.loads(body)
    except ValueError:
        return Response(content=body, status_code=response.status_code, media_type=media_type)
    if isinstance(payload, dict) and "code" in payload and "data" in payload:
        return JSONResponse(status_code=response.status_code, content=payload, headers=headers)
    payload = {"code": 0, "message": "ok", "data": payload}
    headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
    return JSONResponse(status_code=response.status_code, content=payload, headers=headers)


for module in (
    auth,
    patients,
    scales,
    assessments,
    reviews,
    dialogue,
    elder,
    evidence,
    followups,
    alerts,
    reports,
    matching,
    knowledge,
    admin,
    system_info,
    realtime,
    quality,
):
    app.include_router(module.router, prefix=settings.api_prefix)


@app.get("/")
def index():
    return {
        "app": settings.app_name,
        "api_prefix": settings.api_prefix,
        "docs": "/docs",
        "health": "/health",
    }
