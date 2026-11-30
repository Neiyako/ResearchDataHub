"""AI Provider、规划对话、下载计划与下载任务控制的路由。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context, get_runner
from researchdatahub.api.runner import ExecutionManager
from researchdatahub.api.schemas import (
    ChatSendRequest,
    ChatStartRequest,
    CleanupRequest,
    DefaultProviderRequest,
    JobCreateRequest,
    PlanConfirmRequest,
    PlanDraftRequest,
    PlanValidateRequest,
    ProviderCreateRequest,
    ProviderDiscoverRequest,
    ProviderFromPresetRequest,
    ProviderUpdateRequest,
    QuickDownloadRequest,
    RouteQualifyRequest,
    SourcePauseRequest,
    TaskAction,
)
from researchdatahub.api.views import download_snapshot, task_rows
from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import Priority
from researchdatahub.scheduler.service import TaskControlService
from researchdatahub.studio.conversation import ConversationTurn, describe_turn
from researchdatahub.studio.errors import AIProviderError, StudioError
from researchdatahub.studio.models import DownloadPlan, ProviderProtocol
from researchdatahub.studio.providers import public_view

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["studio"])

Context = Annotated[AppContext, Depends(get_context)]
Runner = Annotated[ExecutionManager, Depends(get_runner)]


# --------------------------------------------------------------------------- #
# AI Providers
# --------------------------------------------------------------------------- #
@router.get("/providers")
def list_providers(ctx: Context) -> dict[str, object]:
    """列出 Provider（不含任何密钥，只返回是否已保存）。"""
    items = []
    for config in ctx.providers.list_all():
        items.append(public_view(config, has_secret=ctx.providers.has_secret(config.provider_id)))
    return {"providers": items, "default_provider_id": ctx.providers.get_default()}


@router.get("/providers/presets")
def list_provider_presets() -> dict[str, object]:
    """常见厂商预置：官方地址 + 模型发现方式（不含模型 ID、不含密钥）。"""
    from researchdatahub.studio.presets import load_presets

    try:
        presets = [preset.to_public() for preset in load_presets()]
    except StudioError as exc:
        return {"presets": [], "error": exc.message, "detail": exc.detail}
    return {"presets": presets}


@router.post("/providers/presets/discover")
def discover_preset_models(body: ProviderDiscoverRequest) -> dict[str, object]:
    """用未保存的 Key 拉模型列表；失败返回结构化原因，不落任何凭据。"""
    from datetime import UTC, datetime

    from researchdatahub.studio.llm import build_client
    from researchdatahub.studio.models import AIProviderConfig

    protocol = (
        ProviderProtocol.OPENAI_COMPATIBLE if body.protocol is None else body.protocol
    )
    base_url = (body.base_url or "https://api.openai.com/v1").rstrip("/")
    provisional = AIProviderConfig(
        provider_id="preset-discovery",
        label="preset discovery",
        protocol=protocol,
        base_url=base_url.rstrip("/"),
        default_model="unset",
        models=["unset"],
        timeout_seconds=30.0,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    client = build_client(provisional, body.api_key)
    try:
        models = client.list_models()
    except RdhError as exc:
        return {"ok": False, "error": exc.message, "detail": exc.detail}
    finally:
        client.close()
    return {"ok": True, "models": list(models), "count": len(models)}


@router.post("/providers/from-preset", status_code=201)
def create_provider_from_preset(
    body: ProviderFromPresetRequest, ctx: Context
) -> dict[str, object]:
    """按预置创建 Provider。首个 Provider 自动成为默认 Planner Provider。"""
    from researchdatahub.studio.presets import get_preset

    preset = get_preset(body.preset_id)
    config = ctx.providers.create(
        provider_id=preset.preset_id,
        label=body.label or preset.label,
        protocol=preset.protocol,
        base_url=body.base_url or preset.base_url,
        default_model=body.model,
        models=[body.model],
        api_key=body.api_key,
        timeout_seconds=body.timeout_seconds,
        max_output_tokens=body.max_output_tokens,
        temperature=body.temperature if body.supports_temperature else None,
        supports_temperature=body.supports_temperature,
    )
    if ctx.providers.get_default() is None:
        ctx.providers.set_default(preset.preset_id)
    return dict(public_view(config, has_secret=ctx.providers.has_secret(config.provider_id)))


@router.put("/providers/default")
def set_default_provider(body: DefaultProviderRequest, ctx: Context) -> dict[str, object]:
    """设置默认 Planner Provider。"""
    return {"default_provider_id": ctx.providers.set_default(body.provider_id)}


@router.post("/providers", status_code=201)
def create_provider(body: ProviderCreateRequest, ctx: Context) -> dict[str, object]:
    """新增 Provider；``api_key`` 只用于本次保存。"""
    config = ctx.providers.create(
        provider_id=body.provider_id,
        label=body.label,
        protocol=body.protocol,
        base_url=body.base_url,
        default_model=body.default_model,
        models=body.models or [body.default_model],
        api_key=body.api_key,
        timeout_seconds=body.timeout_seconds,
        max_output_tokens=body.max_output_tokens,
        temperature=body.temperature if body.supports_temperature else None,
        supports_temperature=body.supports_temperature,
    )
    return dict(public_view(config, has_secret=ctx.providers.has_secret(config.provider_id)))


@router.patch("/providers/{provider_id}")
def update_provider(
    provider_id: str, body: ProviderUpdateRequest, ctx: Context
) -> dict[str, object]:
    """修改 Provider；``api_key=""`` 表示清除密钥。"""
    config = ctx.providers.update(
        provider_id,
        label=body.label,
        base_url=body.base_url,
        default_model=body.default_model,
        models=body.models,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
        timeout_seconds=body.timeout_seconds,
        max_output_tokens=body.max_output_tokens,
        temperature=body.temperature,
        supports_temperature=body.supports_temperature,
        clear_temperature=body.supports_temperature is False,
    )
    return dict(public_view(config, has_secret=ctx.providers.has_secret(provider_id)))


@router.delete("/providers/{provider_id}", status_code=204)
def delete_provider(provider_id: str, ctx: Context) -> None:
    """删除 Provider 及其密钥。"""
    ctx.providers.delete(provider_id)


@router.post("/providers/{provider_id}/test")
def test_provider(provider_id: str, ctx: Context) -> dict[str, object]:
    """发送一条最小请求验证连通性与模型可用性（不在响应里回显密钥）。"""
    from researchdatahub.studio.llm import ChatMessage, build_client

    config = ctx.providers.get(provider_id)
    try:
        api_key = ctx.providers.resolve_secret(provider_id)
    except AIProviderError as exc:
        return {"ok": False, "error": exc.message, "provider_id": provider_id}
    client = build_client(config, api_key)
    try:
        response = client.complete(
            [ChatMessage(role="user", content="Reply with the single word: ok")],
            max_tokens=16,
            response_format="text",
        )
        return {
            "ok": True,
            "provider_id": provider_id,
            "model": response.model,
            "latency_ms": round(response.latency_ms, 1),
            "reply": response.text[:200],
        }
    except RdhError as exc:
        return {
            "ok": False,
            "provider_id": provider_id,
            "error": exc.message,
            "detail": getattr(exc, "detail", None),
        }
    finally:
        client.close()


@router.get("/providers/{provider_id}/models")
def list_models(provider_id: str, ctx: Context) -> dict[str, object]:
    """查询服务端模型列表（仅 OpenAI 兼容协议支持）。"""
    from researchdatahub.studio.llm import build_client

    config = ctx.providers.get(provider_id)
    api_key = ctx.providers.resolve_secret(provider_id)
    client = build_client(config, api_key)
    try:
        return {"models": list(client.list_models())}
    finally:
        client.close()


# --------------------------------------------------------------------------- #
# 规划对话
# --------------------------------------------------------------------------- #
@router.get("/conversations")
def list_conversations(ctx: Context, limit: int = 50) -> dict[str, object]:
    """列出最近的规划对话。"""
    items = []
    for record in ctx.store.list_conversations(limit=limit):
        items.append(
            {
                "conversation_id": record.conversation_id,
                "title": record.title,
                "provider_id": record.provider_id,
                "model": record.model,
                "message_count": len(record.messages),
                "has_draft": record.draft is not None,
                "updated_at": record.updated_at.isoformat(),
            }
        )
    return {"conversations": items}


@router.post("/conversations", status_code=201)
def create_conversation(body: ChatStartRequest, ctx: Context) -> dict[str, object]:
    """创建空对话。"""
    record = ctx.conversations.start(title=body.title, provider_id=body.provider_id)
    return {
        "conversation_id": record.conversation_id,
        "title": record.title,
        "provider_id": record.provider_id,
        "messages": list(record.messages),
    }


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, ctx: Context) -> dict[str, object]:
    """读取对话内容与草稿。"""
    record = ctx.store.get_conversation(conversation_id)
    return {
        "conversation_id": record.conversation_id,
        "title": record.title,
        "provider_id": record.provider_id,
        "model": record.model,
        "messages": list(record.messages),
        "draft": record.draft,
        "updated_at": record.updated_at.isoformat(),
    }


@router.post("/conversations/{conversation_id}/messages")
def send_message(
    conversation_id: str, body: ChatSendRequest, ctx: Context
) -> dict[str, object]:
    """发送一轮消息；``action=plan`` 时返回装配好的草稿计划（未校验、未保存）。"""
    turn = ctx.conversations.send(
        conversation_id,
        body.message,
        provider_id=body.provider_id,
        model=body.model,
        policy=body.policy,
        storage_root=body.storage_root,
    )
    return dict(describe_turn(turn))


@router.post("/conversations/{conversation_id}/messages/stream")
def send_message_stream(
    conversation_id: str, body: ChatSendRequest, ctx: Context
) -> StreamingResponse:
    """SSE 流式对话：``meta`` → ``delta``* → ``tool``* → ``final``。

    事件用标准 SSE 格式；``final`` 的 data 与非流式接口返回相同结构。
    """

    def events() -> Iterator[str]:
        try:
            for kind, payload in ctx.conversations.send_stream(
                conversation_id,
                body.message,
                provider_id=body.provider_id,
                model=body.model,
                policy=body.policy,
                storage_root=body.storage_root,
            ):
                data = (
                    dict(describe_turn(payload))
                    if kind == "final" and isinstance(payload, ConversationTurn)
                    else payload
                )
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        except RdhError as exc:
            envelope = {
                "code": getattr(exc, "code", "RDH_ERROR"),
                "message": exc.message,
            }
            yield f"event: error\ndata: {json.dumps(envelope, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


@router.post("/approvals/{approval_id}/confirm")
def confirm_approval(
    approval_id: str, ctx: Context, runner: Runner
) -> dict[str, object]:
    """执行模型提议、用户确认的动作（一次性；过期或已用返回 404）。"""
    from researchdatahub.network.proxy import describe_proxy, save_proxy_settings
    from researchdatahub.studio.models import PlanStatus

    approval = ctx.approvals.pop(approval_id)
    if approval is None:
        raise RdhError(
            "approval not found or expired",
            detail={"approval_id": approval_id, "hint": "重新向 AI 提出请求"},
        )

    if approval.action == "set_default_provider":
        provider_id = str(approval.params.get("provider_id") or "")
        ctx.providers.set_default(provider_id)
        return {"action": approval.action, "provider_id": provider_id}

    if approval.action == "set_proxy":
        save_proxy_settings(
            ctx.ai_home,
            mode=str(approval.params.get("mode") or "system"),  # type: ignore[arg-type]
            url=str(approval.params["url"]) if approval.params.get("url") else None,
        )
        return {"action": approval.action, "proxy": describe_proxy(ctx.ai_home)}

    if approval.action == "dispatch_download":
        plan_id = str(approval.params.get("plan_id") or "")
        plan = ctx.studio.get(plan_id)
        if plan.status is PlanStatus.DRAFT:
            report = ctx.studio.validate(plan_id, stage="confirm")
            if not report.passed:
                return {
                    "action": approval.action,
                    "started": False,
                    "plan_id": plan_id,
                    "findings": [
                        finding.to_json_dict()
                        for finding in report.findings
                        if finding.severity.value == "ERROR"
                    ],
                }
            plan = ctx.studio.get(plan_id)
        if plan.status is PlanStatus.VALIDATED:
            plan = ctx.studio.confirm(plan_id, confirmed_by="chat-approval")
        if plan.status is not PlanStatus.CONFIRMED:
            raise RdhError(
                "plan is not confirmable",
                detail={"plan_id": plan_id, "status": plan.status.value},
            )
        handle = runner.start(plan_id, run_now=True)
        return {
            "action": approval.action,
            "started": True,
            "plan_id": plan_id,
            "job_id": handle.job_id,
            "running": handle.running,
        }

    if approval.action == "retry_failed_files":
        from researchdatahub.api.downloads_service import retry_failed

        view_id = str(approval.params.get("view_id") or "")
        return {"action": approval.action, **retry_failed(ctx, view_id, runner=runner)}

    if approval.action == "pause_source":
        source_id = str(approval.params.get("source_id") or "")
        paused = bool(approval.params.get("paused", True))
        state = runner.set_source_paused(source_id, paused)
        resumed = [] if paused else runner.resume_for_source(source_id)
        return {
            "action": approval.action,
            "source_id": source_id,
            "paused": paused,
            "state": state,
            "resumed_jobs": resumed,
        }

    if approval.action == "set_storage_root":
        path = str(approval.params.get("path") or "")
        saved = ctx.save_storage_settings(default_root=path)
        return {
            "action": approval.action,
            "saved": saved.as_dict(),
            "default_data_root": ctx.default_data_root(),
        }

    if approval.action == "cleanup_task_files":
        from researchdatahub.api.downloads_service import cleanup_files

        view_id = str(approval.params.get("view_id") or "")
        return {
            "action": approval.action,
            **cleanup_files(ctx, view_id, confirm=True),
        }

    if approval.action == "archive_task_record":
        from researchdatahub.api.downloads_service import archive_view

        view_id = str(approval.params.get("view_id") or "")
        archived = bool(approval.params.get("archived", True))
        return {"action": approval.action, **archive_view(ctx, view_id, archived=archived)}

    raise RdhError(
        "unsupported approval action", detail={"action": approval.action}
    )


# --------------------------------------------------------------------------- #
# 下载计划
# --------------------------------------------------------------------------- #
@router.get("/plans")
def list_plans(ctx: Context, limit: int = 50, status: str | None = None) -> dict[str, object]:
    """列出计划摘要。"""
    from researchdatahub.studio.models import PlanStatus

    parsed = PlanStatus(status) if status else None
    return {
        "plans": [
            {
                "plan_id": item.plan_id,
                "title": item.title,
                "dataset_id": item.dataset_id,
                "status": item.status.value,
                "version": item.current_version,
                "updated_at": item.updated_at.isoformat(),
            }
            for item in ctx.studio.list_plans(limit=limit, status=parsed)
        ]
    }


@router.post("/plans/drafts", status_code=201)
def save_draft(body: PlanDraftRequest, ctx: Context) -> dict[str, object]:
    """保存一份草稿（来自对话结果或用户手工编辑）。"""
    plan = DownloadPlan.model_validate(body.plan)
    saved = ctx.studio.save_draft(plan)
    return saved.to_json_dict() | {"version": saved.version, "status": saved.status.value}


@router.get("/plans/{plan_id}")
def get_plan(plan_id: str, ctx: Context) -> dict[str, object]:
    """读取计划当前版本。"""
    return ctx.studio.get(plan_id).to_json_dict()


@router.put("/plans/{plan_id}")
def edit_plan(plan_id: str, body: PlanDraftRequest, ctx: Context) -> dict[str, object]:
    """编辑计划（产生新版本）；已确认的计划拒绝原地编辑。"""
    payload = dict(body.plan)
    if payload.get("plan_id") != plan_id:
        payload["plan_id"] = plan_id
    plan = DownloadPlan.model_validate(payload)
    saved = ctx.studio.save_draft(plan)
    return saved.to_json_dict() | {"version": saved.version, "status": saved.status.value}


@router.post("/plans/{plan_id}/validate")
def validate_plan(
    plan_id: str, body: PlanValidateRequest, ctx: Context
) -> dict[str, object]:
    """执行本地校验；返回完整结论列表。"""
    report = ctx.studio.validate(plan_id, stage=body.stage)
    return report.to_json_dict()


@router.post("/plans/{plan_id}/routes/probe")
def probe_plan_routes(plan_id: str, ctx: Context) -> dict[str, object]:
    """对计划执行本地路线能力检查与低字节量探活（不下载科研数据）。"""
    from researchdatahub.api.routing_service import probe_plan_routes as run_probe

    return {"decisions": run_probe(ctx, plan_id)}


@router.post("/plans/{plan_id}/routes/qualify")
def qualify_plan_route(
    plan_id: str, body: RouteQualifyRequest, ctx: Context
) -> dict[str, object]:
    """对指定路线写入一次真实资格探活结果（可能仍不授予 QUALIFIED）。"""
    from researchdatahub.api.routing_service import qualify_plan_route as run_qualify
    from researchdatahub.studio.models import PlanStatus

    result = run_qualify(
        ctx,
        plan_id,
        body.route_id,
        benchmark_url=body.benchmark_url,
        max_bytes=body.max_bytes,
    )
    # 把刚写入的本地证据同步回计划草稿，避免"资格已升级但计划还写着 UNKNOWN"的
    # 假性 claim_mismatch。已确认的计划不修改（内容冻结）。
    plan = ctx.studio.get(plan_id)
    experience = ctx.route_registry.get(body.route_id) if ctx.route_registry else None
    if plan.status is PlanStatus.DRAFT and experience is not None:
        updated = [
            route.model_copy(
                update={
                    "qualification": experience.route.qualification.value,
                    "capability_status": experience.route.capability_summary.value,
                }
            )
            if route.route_id == body.route_id
            else route
            for route in plan.routes
        ]
        refreshed = ctx.studio.save_draft(plan.model_copy(update={"routes": updated}))
        result["plan_version"] = refreshed.version
    return result


@router.post("/plans/{plan_id}/confirm")
def confirm_plan(plan_id: str, body: PlanConfirmRequest, ctx: Context) -> dict[str, object]:
    """人工确认：再次校验 → 生成不可变 CONFIRMED 版本 → 固化存储目标。"""
    plan = ctx.studio.confirm(plan_id, confirmed_by=body.confirmed_by, note=body.note)
    return plan.to_json_dict()


@router.post("/plans/{plan_id}/reject")
def reject_plan(plan_id: str, body: PlanConfirmRequest, ctx: Context) -> dict[str, object]:
    """拒绝计划。"""
    plan = ctx.studio.reject(
        plan_id, confirmed_by=body.confirmed_by, reason=body.note or "用户拒绝"
    )
    return plan.to_json_dict()


@router.get("/plans/{plan_id}/versions")
def list_versions(plan_id: str, ctx: Context) -> dict[str, object]:
    """列出不可变版本快照。"""
    return {
        "versions": [
            {
                "version_id": version.version_id,
                "version": version.version,
                "status": version.status.value,
                "digest": version.digest,
                "created_at": version.created_at.isoformat(),
                "confirmed_at": version.confirmed_at.isoformat()
                if version.confirmed_at
                else None,
                "confirmed_by": version.confirmed_by,
                "note": version.note,
            }
            for version in ctx.studio.versions(plan_id)
        ]
    }


@router.get("/plans/{plan_id}/validations")
def list_validations(plan_id: str, ctx: Context) -> dict[str, object]:
    """列出校验历史。"""
    return {
        "validations": [report.to_json_dict() for report in ctx.studio.validations(plan_id)]
    }


@router.get("/plans/{plan_id}/storage-preview")
def storage_preview(plan_id: str, ctx: Context) -> dict[str, object]:
    """目录规划预览（确认前即可查看）。"""
    plan = ctx.studio.get(plan_id)
    return {
        "root": plan.storage.root,
        "dataset_dir_template": plan.storage.dataset_dir_template,
        "file_name_template": plan.storage.file_name_template,
        "estimated_bytes": plan.storage.estimated_bytes,
        "free_space_floor_bytes": plan.storage.free_space_floor_bytes,
        "targets": [
            {
                "target_id": target.target_id,
                "request_key": target.request_key,
                "relative_dir": target.relative_dir,
                "file_name": target.file_name,
                "expected_bytes": target.expected_bytes,
                "full_path": (
                    f"{plan.storage.root.rstrip('/')}/"
                    f"{target.relative_dir}/{target.file_name}"
                ),
            }
            for target in plan.storage.targets
        ],
    }


# --------------------------------------------------------------------------- #
# 作业与下载任务
# --------------------------------------------------------------------------- #
@router.post("/jobs", status_code=201)
def create_job(body: JobCreateRequest, ctx: Context, runner: Runner) -> dict[str, object]:
    """为已确认计划创建作业；``run_now`` 时立即后台执行。"""
    handle = runner.start(
        body.plan_id, run_now=body.run_now, max_workers=body.max_workers
    )
    job = ctx.studio.get_job(handle.job_id)
    return {
        "job_id": job.job_id,
        "plan_id": job.plan_id,
        "plan_version": job.plan_version,
        "state": job.state,
        "acquisition_plan_id": job.acquisition_plan_id,
        "running": handle.running,
    }


@router.get("/jobs")
def list_jobs(ctx: Context, limit: int = 100) -> dict[str, object]:
    """列出作业及其运行状态。"""
    return {
        "jobs": [
            {
                "job_id": job.job_id,
                "plan_id": job.plan_id,
                "plan_version": job.plan_version,
                "state": job.state,
                "error": job.error,
                "acquisition_plan_id": job.acquisition_plan_id,
                "created_at": job.created_at.isoformat(),
                "updated_at": job.updated_at.isoformat(),
            }
            for job in ctx.studio.list_jobs(limit=limit)
        ]
    }


@router.get("/jobs/{job_id}")
def get_job(job_id: str, ctx: Context) -> dict[str, object]:
    """读取作业。"""
    job = ctx.studio.get_job(job_id)
    return {
        "job_id": job.job_id,
        "plan_id": job.plan_id,
        "plan_version": job.plan_version,
        "state": job.state,
        "error": job.error,
        "acquisition_plan_id": job.acquisition_plan_id,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: str, ctx: Context, runner: Runner) -> dict[str, object]:
    """请求停止作业：不再领取新任务，在途任务自然结束。"""
    found = runner.stop(job_id)
    if found:
        ctx.studio.mark_job(job_id, state="PAUSED")
    return {"job_id": job_id, "stop_requested": found}


@router.post("/downloads/quick", status_code=202)
def quick_download(body: QuickDownloadRequest, ctx: Context) -> dict[str, object]:
    """把一个显式 URL 作为完整采集任务派发（计划→调度→传输→校验→提交）。"""
    from researchdatahub.api.quick_download import start_quick_download

    return start_quick_download(
        ctx,
        url=body.url,
        size_bytes=body.size_bytes,
        name=body.name,
        title=body.title,
        source_id=body.source_id,
    )


@router.get("/downloads/snapshot")
def downloads_snapshot(ctx: Context, plan_id: str | None = None) -> dict[str, object]:
    """下载中心快照（计数、速度、ETA、Worker）。"""
    return download_snapshot(ctx, plan_id=plan_id)


@router.get("/downloads/tasks")
def downloads_tasks(
    ctx: Context, plan_id: str | None = None, limit: int = 500
) -> dict[str, object]:
    """任务明细列表。"""
    return {"tasks": task_rows(ctx, plan_id=plan_id, limit=limit)}


def _task_action(
    ctx: AppContext, task_id: str, action: str, reason: str | None
) -> dict[str, object]:
    repository = ctx.repository()
    try:
        service = TaskControlService(repository)
        task = getattr(service, action)(task_id, reason or f"用户{action}")
        return {
            "task_id": task.task_id,
            "state": task.state.value,
            "attempt": task.attempt,
            "worker_id": task.worker_id,
        }
    finally:
        repository.close()


@router.get("/downloads/tasks/{task_id}/events")
def task_events(task_id: str, ctx: Context, limit: int = 50) -> dict[str, object]:
    """单个任务的状态/传输事件（排障用）。"""
    repository = ctx.repository()
    try:
        task = repository.load_task(task_id)
        events = repository.list_events(task_id, limit=limit)
        files = list(repository.list_file_records(task_id=task_id))
        return {
            "task_id": task_id,
            "state": task.state.value,
            "attempt": task.attempt,
            "max_attempts": task.max_attempts,
            "last_error": task.last_error,
            "worker_id": task.worker_id,
            "asset": {
                "file_name": task.asset.file_name,
                "size_bytes": task.asset.size_bytes,
                "source_id": task.asset.source_id,
                "origin_uri": task.asset.origin_uri,
            },
            "events": [
                {
                    "event_type": event.event_type,
                    "message": event.message,
                    "bytes_transferred": event.bytes_transferred,
                    "timestamp": event.timestamp.isoformat(),
                }
                for event in events
            ],
            "files": [
                {"file_id": record.file_id, "local_path": record.local_path}
                for record in files
            ],
        }
    finally:
        repository.close()


@router.post("/downloads/tasks/{task_id}/{action}")
def task_action(
    task_id: str, action: str, body: TaskAction, ctx: Context
) -> dict[str, object]:
    """暂停/恢复/取消/重试任务（动作白名单，非法动作 404）。"""
    if action not in ("pause", "resume", "cancel", "retry"):
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail=f"unknown action {action!r}")
    return _task_action(ctx, task_id, action, body.reason)


@router.patch("/downloads/tasks/{task_id}/priority")
def set_priority(task_id: str, body: TaskAction, ctx: Context) -> dict[str, object]:
    """调整任务优先级（仅影响尚未完成的任务）。"""
    if body.priority is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail="priority is required")
    repository = ctx.repository()
    try:
        task = repository.load_task(task_id)
        updated = task.model_copy(update={"priority": Priority(body.priority)})
        repository.save_task(updated, expected_state=task.state)
        return {"task_id": task_id, "priority": body.priority}
    finally:
        repository.close()


@router.get("/validation/{request_id}")
def validation_report(request_id: str, ctx: Context) -> dict[str, Any]:
    """需求级验证报告（文件、完整性、失败清单）。"""
    from researchdatahub.api.views import validation_report as build_report

    return build_report(ctx, request_id=request_id)


# --------------------------------------------------------------------------- #
# 用户级下载视图（第三轮：任务可读性与层级管理）
# --------------------------------------------------------------------------- #
@router.get("/downloads/views")
def download_views(ctx: Context, include_archived: bool = False) -> dict[str, object]:
    """用户级任务列表：一份计划一个入口，而不是一堆文件级任务。"""
    from researchdatahub.api.task_view import collect_views

    return {
        "views": [
            item.as_dict()
            for item in collect_views(ctx, include_archived=include_archived)
        ]
    }


@router.get("/downloads/views/{view_id}")
def download_view_detail(view_id: str, ctx: Context) -> dict[str, object]:
    """任务详情：需求、计划、存储目标、文件、验证、重试、事件、底层任务。"""
    from researchdatahub.api.downloads_service import DownloadViewNotFoundError
    from researchdatahub.api.task_view import view_detail

    detail = view_detail(ctx, view_id)
    if detail is None:
        raise DownloadViewNotFoundError(
            "download view not found", detail={"view_id": view_id}
        )
    return detail


@router.post("/downloads/views/{view_id}/revalidate")
def revalidate_download(view_id: str, ctx: Context) -> dict[str, object]:
    """对已落盘文件重新验证（追加新报告，不删历史）。"""
    from researchdatahub.api.downloads_service import revalidate_view

    return revalidate_view(ctx, view_id)


@router.post("/downloads/views/{view_id}/retry-failed")
def retry_failed_download(view_id: str, ctx: Context, runner: Runner) -> dict[str, object]:
    """重试失败/隔离文件：派生新任务并继续执行。"""
    from researchdatahub.api.downloads_service import retry_failed

    return retry_failed(ctx, view_id, runner=runner)


@router.post("/downloads/views/{view_id}/archive")
def archive_download(view_id: str, ctx: Context) -> dict[str, object]:
    """从下载中心移除记录（软删除，文件保留，可恢复）。"""
    from researchdatahub.api.downloads_service import archive_view

    return archive_view(ctx, view_id, archived=True)


@router.post("/downloads/views/{view_id}/unarchive")
def unarchive_download(view_id: str, ctx: Context) -> dict[str, object]:
    """恢复被移除的记录。"""
    from researchdatahub.api.downloads_service import archive_view

    return archive_view(ctx, view_id, archived=False)


@router.post("/downloads/views/{view_id}/reveal")
def reveal_download_folder(view_id: str, ctx: Context) -> dict[str, object]:
    """在文件管理器中显示该任务的存储目录（只显示，不打开/不执行文件）。"""
    from researchdatahub.api.downloads_service import reveal_view

    return reveal_view(ctx, view_id)


@router.post("/downloads/views/{view_id}/cleanup-files")
def cleanup_download_files(
    view_id: str, body: CleanupRequest, ctx: Context
) -> dict[str, object]:
    """清理本地文件（``confirm=false`` 只预演）。与"移除记录"是两个动作。"""
    from researchdatahub.api.downloads_service import cleanup_files

    return cleanup_files(ctx, view_id, confirm=body.confirm)


@router.post("/downloads/views/{view_id}/rename-files")
def rename_download_files(
    view_id: str, body: CleanupRequest, ctx: Context
) -> dict[str, object]:
    """按任务标题重命名已完成文件（``confirm=false`` 只预演）。"""
    from researchdatahub.api.downloads_service import rename_files

    return rename_files(ctx, view_id, confirm=body.confirm)


# --------------------------------------------------------------------------- #
# 数据源隔离执行状态（第三轮 §3.4）
# --------------------------------------------------------------------------- #
@router.get("/sources/status")
def sources_status(ctx: Context) -> dict[str, object]:
    """每个数据源的独立状态：暂停、健康、熔断、指标。"""
    from researchdatahub.api.source_status import describe_source_status

    return describe_source_status(ctx)


@router.post("/sources/{source_id}/pause")
def pause_source(
    source_id: str, body: SourcePauseRequest, ctx: Context, runner: Runner
) -> dict[str, object]:
    """暂停单个数据源：该源不再领取新任务，其他源继续。"""
    state = runner.set_source_paused(source_id, True)
    return {"source_id": source_id, "paused": True, "state": state, "reason": body.reason}


@router.post("/sources/{source_id}/resume")
def resume_source(
    source_id: str, body: SourcePauseRequest, ctx: Context, runner: Runner
) -> dict[str, object]:
    """恢复单个数据源；若存在已确认计划，重新入队其未完成任务。"""
    state = runner.set_source_paused(source_id, False)
    resumed_jobs = runner.resume_for_source(source_id)
    return {
        "source_id": source_id,
        "paused": False,
        "state": state,
        "resumed_jobs": resumed_jobs,
        "reason": body.reason,
    }
