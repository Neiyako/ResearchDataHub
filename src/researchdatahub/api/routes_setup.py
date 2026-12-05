"""首次启动与「凭据与连接」总览。

把四类凭据分开呈现，绝不合并在一个"API Key"输入框里：

A. AI Provider 凭据   → 用户在自己厂商平台申请，由 ProviderStore 管理
B. 科研数据源凭据     → NCAR / CDS / GEE，各自认证方式不同
C. RDH Local API Key  → RDH 自己生成，保护本机 REST / MCP 入口
D. 可选集成           → DBAS 等，未部署时不影响使用

本模块只读状态，不写任何凭据；``/complete`` 只记录"首次向导已完成"。
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context
from researchdatahub.api.local_auth import key_path, load_local_api_key
from researchdatahub.api.source_setup import (
    SOURCE_PRESETS,
    preset_status,
    source_credentials_ready,
)
from researchdatahub.chat.service import ChatService

__all__ = ["router"]

router = APIRouter(prefix="/api/setup", tags=["setup"])

Context = Depends(get_context)

_MARKER_NAME = "setup.json"


def _marker(home: Path) -> Path:
    return Path(home) / _MARKER_NAME


@router.get("/status")
def setup_status(ctx: AppContext = Context) -> dict[str, object]:
    """首次向导与配置中心共用的状态快照。"""
    chat = ChatService(ctx)
    ai = chat.status()
    configured_ids = set(ctx.sources_config.sources) if ctx.sources_config else set()
    sources = [
        preset_status(
            preset,
            configured=ctx.sources_config is not None,
            configured_ids=configured_ids,
            error=ctx.sources_error,
            credentials_ready=source_credentials_ready(
                preset,
                (
                    ctx.sources_config.sources.get(preset.source_id)
                    if ctx.sources_config is not None
                    else None
                ),
            ),
        )
        for preset in SOURCE_PRESETS
    ]
    usage = shutil.disk_usage(ctx.storage_root)
    local_key = None
    try:
        local_key = load_local_api_key(ctx.ai_home)
    except Exception:  # 密钥文件损坏时不影响总览页
        local_key = None
    marker = _marker(ctx.ai_home)
    completed_at = None
    if marker.is_file():
        try:
            completed_at = json.loads(marker.read_text(encoding="utf-8")).get("completed_at")
        except (OSError, json.JSONDecodeError):
            completed_at = None

    dbas: dict[str, object]
    try:
        from researchdatahub.integrations.service import dbas_status

        dbas = dict(dbas_status(ctx, probe=False))
    except Exception as exc:  # DBAS 是可选集成，任何失败都不应让总览页 500
        dbas = {"available": False, "error": type(exc).__name__}

    return {
        "first_run_completed": completed_at is not None,
        "completed_at": completed_at,
        "ai": {
            "configured": ai["configured"],
            "provider": ai["provider"],
            "capabilities": ai["capabilities"],
            "secret_backend": ai["secret_backend"],
            "preset": ai["preset"],
        },
        "sources": sources,
        "storage": {
            "root": str(ctx.storage_root),
            "free_gib": round(usage.free / 1024**3, 1),
            "total_gib": round(usage.total / 1024**3, 1),
            "writable": os.access(ctx.storage_root, os.W_OK),
        },
        "local_api": {
            "key_path": str(key_path(ctx.ai_home)),
            "exists": key_path(ctx.ai_home).is_file(),
            "masked": (local_key[:8] + "…" + local_key[-4:]) if local_key else None,
            "scope": "127.0.0.1 only",
        },
        "dbas": dbas,
    }


@router.post("/complete")
def complete_setup(ctx: AppContext = Context) -> dict[str, object]:
    """记录首次向导已完成（幂等）；之后只影响是否自动弹出向导。"""
    marker = _marker(ctx.ai_home)
    payload = {"completed_at": datetime.now(UTC).isoformat(), "version": 1}
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, marker)
    return payload
