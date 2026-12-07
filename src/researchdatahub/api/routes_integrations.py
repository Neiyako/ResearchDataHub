"""RDH ↔ DBAS 交接路由：配置、健康、清单导出、导入、重试与同步。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context
from researchdatahub.integrations.service import (
    dbas_status,
    export_manifest,
    list_imports,
    retry_import,
    save_dbas_config,
    send_to_dbas,
    sync_pending,
)

__all__ = ["router"]

router = APIRouter(prefix="/api/integrations/dbas", tags=["dbas"])

Context = Annotated[AppContext, Depends(get_context)]


class _Body(BaseModel):
    """本模块请求体基类：拒绝未知字段，避免拼写错误的配置被静默忽略。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DbasSettingsRequest(_Body):
    """DBAS 连接配置（不含任何凭据字段）。"""

    enabled: bool | None = None
    python: str | None = Field(default=None, max_length=1024)
    project_root: str | None = Field(default=None, max_length=1024)
    dataset_id: str | None = Field(default=None, max_length=256)
    volume_id: str | None = Field(default=None, max_length=256)
    mode: str | None = Field(default=None, pattern="^(reference|copy)$")
    target_dir: str | None = Field(default=None, max_length=1024)
    auto_import: bool | None = None
    timeout_seconds: float | None = Field(default=None, ge=10, le=86400)


class DbasHandoffRequest(_Body):
    """导出/发送时可覆盖的导入参数。"""

    mode: str | None = Field(default=None, pattern="^(reference|copy)$")
    dataset_id: str | None = Field(default=None, max_length=256)
    volume_id: str | None = Field(default=None, max_length=256)
    target_dir: str | None = Field(default=None, max_length=1024)
    allow_incomplete: bool = False


class DbasSyncRequest(_Body):
    """一次性重试多少条待处理交接。"""

    limit: int = Field(default=10, ge=1, le=100)


@router.get("/status")
def status(ctx: Context) -> dict[str, object]:
    """DBAS 是否可连接、当前配置、交接队列与最近记录（不执行子进程）。"""
    return dbas_status(ctx, probe=False)


@router.post("/probe")
def probe_status(ctx: Context) -> dict[str, object]:
    """显式探活：真实执行 ``python -m dbas status``（POST 避免被 GET/图片触发）。"""
    return dbas_status(ctx, probe=True)


@router.put("/settings")
def update_settings(body: DbasSettingsRequest, ctx: Context) -> dict[str, object]:
    """保存 DBAS 连接配置（路径/模式/自动导入；不读取凭据）。"""
    payload = {key: value for key, value in body.model_dump().items() if value is not None}
    saved = save_dbas_config(ctx, payload)
    return {"saved": saved, "status": dbas_status(ctx, probe=False)}


@router.post("/export/{view_id}")
def export_view(view_id: str, body: DbasHandoffRequest, ctx: Context) -> dict[str, object]:
    """只生成并落盘 ``RDH Dataset Export Manifest``，不联系 DBAS。"""
    return export_manifest(
        ctx,
        view_id,
        mode=body.mode or "reference",
        dataset_id=body.dataset_id,
        volume_id=body.volume_id,
        target_dir=body.target_dir,
        allow_incomplete=body.allow_incomplete,
    )


@router.post("/send/{view_id}")
def send_view(view_id: str, body: DbasHandoffRequest, ctx: Context) -> dict[str, object]:
    """发送到 DBAS；不可用时请求留在持久化队列，不影响下载。"""
    return send_to_dbas(
        ctx,
        view_id,
        mode=body.mode,
        dataset_id=body.dataset_id,
        volume_id=body.volume_id,
        target_dir=body.target_dir,
        allow_incomplete=body.allow_incomplete,
    )


@router.get("/imports")
def imports(ctx: Context, view_id: str | None = None, limit: int = 50) -> dict[str, object]:
    """交接记录列表（可按视图过滤）。"""
    return {"imports": list_imports(ctx, view_id=view_id, limit=limit)}


@router.post("/imports/{import_id}/retry")
def retry(import_id: str, ctx: Context) -> dict[str, object]:
    """重试一条导入；已登记的不重复导入。"""
    return retry_import(ctx, import_id)


@router.post("/sync")
def sync(body: DbasSyncRequest, ctx: Context) -> dict[str, object]:
    """DBAS 恢复后批量重试待处理交接。"""
    return sync_pending(ctx, limit=body.limit)
