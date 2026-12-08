"""Prometheus 抓取端点。

放在 /metrics（而不是 /api/metrics），是 Prometheus 的默认约定；
同时不加鉴权——它只暴露聚合数字，不含问题、会话、密钥。
如果部署在公网，应该在网关层限制来源 IP。
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import Response

from app.obs import metrics

router = APIRouter()


@router.get("/metrics")
async def prometheus_metrics() -> Response:
    return Response(content=metrics.render(), media_type=metrics.CONTENT_TYPE)
