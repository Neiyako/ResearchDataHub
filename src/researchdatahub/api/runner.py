"""执行管理器：把"已确认的计划"变成真正的后台下载作业。

为什么单独一个线程而不是 ``asyncio``
------------------------------------
执行层是**阻塞同步**的（见 ``docs/architecture.md`` §4.1），内部再开线程池。把它包进
事件循环会让停止/心跳时序变得不可预测；因此这里为每个作业开一个守护线程，
HTTP 层只做控制面。

数据源隔离
----------
作业内部使用 :class:`~researchdatahub.scheduler.source_isolation.SourceIsolatedRunner`：
每个数据源有自己的线程组、自己的传输实例（独立连接池与代理）、自己的熔断与限流。
一个源的限流/断网/认证失败只会让该源的任务失败，其它源继续跑（第三轮 §3.4）。

崩溃/重启语义
-------------
* 入队是**数据库状态转换**，不是内存队列；进程重启后 ``release_expired`` + ``run``
  可以继续未完成任务。
* 作业记录（``studio_jobs``）只记录**这次运行**的控制面状态，不复制任务状态。
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from researchdatahub.api.context import AppContext
from researchdatahub.core.errors import RdhError
from researchdatahub.studio.bridge import to_dataset_request
from researchdatahub.studio.errors import PlanStateError
from researchdatahub.studio.models import PlanStatus

__all__ = ["ExecutionHandle", "ExecutionManager"]

_LOG = logging.getLogger(__name__)


@dataclass
class ExecutionHandle:
    """一次后台作业的运行时句柄。"""

    job_id: str
    plan_id: str
    acquisition_plan_id: str
    storage_root: str
    thread: threading.Thread | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    started_event: threading.Event = field(default_factory=threading.Event)
    error: str | None = None
    startup_error: str | None = None
    tracked: bool = True
    runner: Any = None

    @property
    def running(self) -> bool:
        """线程是否仍在运行。"""
        return self.thread is not None and self.thread.is_alive()

    def as_dict(self) -> dict[str, object]:
        """可安全返回给 CLI/Agent 的运行身份（不含任何凭据）。"""
        return {
            "job_id": self.job_id,
            "plan_id": self.plan_id,
            "acquisition_plan_id": self.acquisition_plan_id,
            "worker_id": f"rdh-api-{os.getpid()}",
            "pid": os.getpid(),
            "storage_root": self.storage_root,
            "running": self.running,
            "error": self.error,
            "startup_error": self.startup_error,
        }


class ExecutionManager:
    """作业生命周期管理（进程内单例）。"""

    def __init__(self, context: AppContext) -> None:
        self._context = context
        self._lock = threading.Lock()
        self._handles: dict[str, ExecutionHandle] = {}

    # -- 查询 ------------------------------------------------------------ #
    def handle(self, job_id: str) -> ExecutionHandle | None:
        """返回运行中的句柄；无则 ``None``。"""
        with self._lock:
            return self._handles.get(job_id)

    def running_jobs(self) -> list[str]:
        """当前仍在运行的作业 ID。"""
        with self._lock:
            return [job_id for job_id, handle in self._handles.items() if handle.running]

    # -- 启动 ------------------------------------------------------------ #
    def start(
        self,
        plan_id: str,
        *,
        run_now: bool = True,
        max_workers: int | None = None,
    ) -> ExecutionHandle:
        """为已确认计划生成执行计划并入队；``run_now`` 时立刻启动后台线程。

        Raises
        ------
        PlanStateError
            计划未确认。
        RdhError
            数据源不可用、规划失败。
        """
        context = self._context
        plan = context.studio.get(plan_id)
        if plan.status is not PlanStatus.CONFIRMED:
            raise PlanStateError(
                f"plan {plan_id!r} is {plan.status.value}; confirm it before execution"
            )

        request = to_dataset_request(plan)
        adapters = list(context.adapters())
        from researchdatahub.planner.planner import DefaultTaskPlanner

        planner = DefaultTaskPlanner(
            context.app_config.defaults.planner, retry=context.app_config.defaults.retry
        )
        acquisition_plan = planner.plan(request, adapters)

        repository = context.repository()
        try:
            repository.save_request(request)
            repository.save_plan(acquisition_plan)
        finally:
            repository.close()

        job = context.studio.create_job(plan_id)
        handle = ExecutionHandle(
            job_id=job.job_id,
            plan_id=plan_id,
            acquisition_plan_id=acquisition_plan.plan_id,
            storage_root=plan.storage.root,
        )
        context.studio.mark_job(
            job.job_id, state="RUNNING" if run_now else "PENDING",
            acquisition_plan_id=acquisition_plan.plan_id,
        )
        with self._lock:
            self._handles[job.job_id] = handle

        if run_now:
            self._launch(handle, acquisition_plan=acquisition_plan, max_workers=max_workers)
        return handle

    def start_acquisition_plan(
        self, plan_id: str, *, max_workers: int | None = None
    ) -> ExecutionHandle:
        """在**当前 rdh-api 进程**内后台执行一个 Manifest 采集计划。

        这是 CLI ``rdh task submit --detach`` 与 MCP ``submit_acquisition`` 的交接入口：
        调用方只需确认本方法返回（API 已通过健康检查、执行线程已启动），就可以结束
        本轮/关闭终端；下载由独立进程继续（issue #14）。

        Raises
        ------
        RdhError
            计划不存在、没有可执行任务、数据源配置不可用或执行线程启动失败。
        """
        from researchdatahub.core.errors import RdhError
        from researchdatahub.scheduler.submission import queue_plan

        repository = self._context.repository()
        try:
            plan = repository.load_plan(plan_id)
            queue_plan(repository, plan, via="api")
            plan = repository.load_plan(plan_id)
        finally:
            repository.close()

        if not plan.tasks:
            raise RdhError("plan has no tasks", detail={"plan_id": plan_id})
        from researchdatahub.core.state import TaskState

        executable = [
            task
            for task in plan.tasks
            if task.state
            in (TaskState.QUEUED, TaskState.RUNNING, TaskState.RETRY_WAIT, TaskState.VERIFYING)
        ]
        if not executable:
            raise RdhError(
                "plan has no executable tasks (all terminal or superseded)",
                detail={
                    "plan_id": plan_id,
                    "states": sorted({task.state.value for task in plan.tasks}),
                },
            )
        source_ids = sorted({task.asset.source_id for task in plan.tasks})
        if self._context.sources_config is None:
            raise RdhError(
                "data source configuration is unavailable; cannot start execution",
                detail={"plan_id": plan_id, "error": self._context.sources_error},
            )
        configured = set(self._context.sources_config.sources)
        missing = [source_id for source_id in source_ids if source_id not in configured]
        if missing:
            raise RdhError(
                "plan references unconfigured data sources",
                detail={"plan_id": plan_id, "missing_sources": missing},
            )

        job_id = f"job-{uuid.uuid4().hex[:12]}"
        handle = ExecutionHandle(
            job_id=job_id,
            plan_id=plan_id,
            acquisition_plan_id=plan_id,
            storage_root=str(self._context.storage_root),
            tracked=False,
        )
        with self._lock:
            self._handles[job_id] = handle
        self._launch(handle, acquisition_plan=plan, max_workers=max_workers)
        # 等待执行线程完成启动阶段（构造传输、提交任务）。启动失败必须显式返回，
        # 而不是让调用方以为"已派发成功、只是暂时没进度"。
        if not handle.started_event.wait(timeout=10.0):
            with self._lock:
                self._handles.pop(job_id, None)
            raise RdhError(
                "background execution did not start in time",
                detail={"plan_id": plan_id, "job_id": job_id},
            )
        if handle.startup_error is not None:
            with self._lock:
                self._handles.pop(job_id, None)
            raise RdhError(
                "background execution failed to start",
                detail={"plan_id": plan_id, "job_id": job_id, "error": handle.startup_error},
            )
        return handle

    def list_runs(self) -> list[dict[str, object]]:
        """当前进程内仍登记的执行作业（含已结束但等待清理的句柄）。"""
        with self._lock:
            handles = list(self._handles.values())
        return [handle.as_dict() for handle in handles]

    def resume(
        self, plan_id: str, *, max_workers: int | None = None
    ) -> ExecutionHandle:
        """继续已确认计划：复用**已落库的执行计划**，只执行还没完成的部分。

        用于"恢复暂停的数据源"与"重试失败文件"：新派生的重试任务与原任务共用同一个
        ``plan_id``，因此这里不需要重新做发现/规划（数据源离线时也能继续跑已入队的任务）。
        没有历史执行计划时退回 :meth:`start`。
        """
        context = self._context
        plan = context.studio.get(plan_id)
        if plan.status is not PlanStatus.CONFIRMED:
            raise PlanStateError(
                f"plan {plan_id!r} is {plan.status.value}; confirm it before execution"
            )
        acquisition_plan_id = None
        for job in context.studio.list_jobs(limit=200):
            if job.plan_id == plan_id and job.acquisition_plan_id:
                acquisition_plan_id = job.acquisition_plan_id
                break
        if acquisition_plan_id is None:
            return self.start(plan_id, run_now=True, max_workers=max_workers)

        repository = context.repository()
        try:
            acquisition_plan = repository.load_plan(acquisition_plan_id)
        finally:
            repository.close()
        if not acquisition_plan.tasks:
            return self.start(plan_id, run_now=True, max_workers=max_workers)

        job = context.studio.create_job(plan_id)
        handle = ExecutionHandle(
            job_id=job.job_id,
            plan_id=plan_id,
            acquisition_plan_id=acquisition_plan_id,
            storage_root=plan.storage.root,
        )
        context.studio.mark_job(
            job.job_id, state="RUNNING", acquisition_plan_id=acquisition_plan_id
        )
        with self._lock:
            self._handles[job.job_id] = handle
        self._launch(handle, acquisition_plan=acquisition_plan, max_workers=max_workers)
        return handle

    # -- 内部 ------------------------------------------------------------ #
    def _launch(
        self,
        handle: ExecutionHandle,
        *,
        acquisition_plan: Any,
        max_workers: int | None,
    ) -> None:
        thread = threading.Thread(
            target=self._run_job,
            args=(handle, acquisition_plan, max_workers),
            name=f"rdh-job-{handle.job_id}",
            daemon=True,
        )
        handle.thread = thread
        thread.start()

    def _run_job(
        self,
        handle: ExecutionHandle,
        acquisition_plan: Any,
        max_workers: int | None,
    ) -> None:
        context = self._context
        transports: dict[str, list[Any]] = {}
        from researchdatahub.platform.power import keep_awake

        # 作业运行期间阻止系统空闲休眠/挂起；多个作业共享一个系统级断言。
        keep_awake_lease = keep_awake(f"download job {handle.job_id}")
        try:
            from researchdatahub.integrity.checker import IntegrityChecker
            from researchdatahub.manifest.cli_service import open_manifest
            from researchdatahub.scheduler.source_isolation import SourceIsolatedRunner
            from researchdatahub.storage.local import LocalStorageBackend

            storage_config = context.app_config.defaults.storage.model_copy(
                update={"root": handle.storage_root}
            )
            storage = LocalStorageBackend(storage_config, create_dirs=True)
            integrity = IntegrityChecker(context.app_config.defaults.integrity)
            recorder = context.new_progress_recorder(job_id=handle.job_id)

            sources = sorted({task.asset.source_id for task in acquisition_plan.tasks})
            for source_id in sources:
                transports[source_id] = list(
                    context.transports_for_source(
                        source_id, on_progress=recorder.on_transfer
                    )
                )

            runner = SourceIsolatedRunner(
                repo_factory=lambda: open_manifest(context.db_target),
                storage=storage,
                integrity=integrity,
                transports=transports,
                config=context.app_config.defaults,
                registry=context.execution_registry(),
                progress=recorder,
            )
            handle.runner = runner
            runner.submit(acquisition_plan)
            handle.started_event.set()
            summary = runner.run(
                plan_id=acquisition_plan.plan_id,
                stop_event=handle.stop_event,
                workers_per_source=max_workers,
            )
            from researchdatahub.agent.workspace_memory import record_run_outcome

            record_run_outcome(
                context.storage_root,
                plan_id=handle.acquisition_plan_id,
                request_id=acquisition_plan.request_id,
                summary=summary.as_dict(),
            )
            if handle.tracked:
                if handle.stop_event.is_set() and summary.unfinished:
                    context.studio.mark_job(handle.job_id, state="PAUSED")
                elif summary.unfinished:
                    context.studio.mark_job(
                        handle.job_id,
                        state="FAILED",
                        error=f"{summary.unfinished} task(s) unfinished",
                    )
                else:
                    context.studio.mark_job(handle.job_id, state="COMPLETED")
                    self._auto_dbas_handoff(context, handle.plan_id)
        except RdhError as exc:
            handle.error = exc.message
            if not handle.started_event.is_set():
                handle.startup_error = exc.message
            _LOG.warning("job %s failed: %s", handle.job_id, exc)
            if handle.tracked:
                try:
                    context.studio.mark_job(handle.job_id, state="FAILED", error=exc.message)
                except Exception:  # pragma: no cover - 尽力记录
                    _LOG.exception("cannot mark job %s failed", handle.job_id)
        except Exception as exc:
            handle.error = f"{type(exc).__name__}: {exc}"
            if not handle.started_event.is_set():
                handle.startup_error = handle.error
            _LOG.exception("job %s crashed", handle.job_id)
            if handle.tracked:
                with contextlib.suppress(Exception):  # pragma: no cover - 尽力记录
                    context.studio.mark_job(handle.job_id, state="FAILED", error=handle.error)
        finally:
            keep_awake_lease.release()
            # 启动阶段无论成功/失败都要唤醒等待方；失败由 startup_error 区分。
            handle.started_event.set()
            for items in transports.values():
                context.close_transports(items)
            with self._lock:
                if self._handles.get(handle.job_id) is handle:
                    self._handles.pop(handle.job_id, None)

    # -- 控制 ------------------------------------------------------------ #
    def _auto_dbas_handoff(self, context: AppContext, plan_id: str) -> None:
        """可选：下载与校验全部通过后自动提交 DBAS；失败不影响作业结果。"""
        from researchdatahub.api.task_view import collect_views
        from researchdatahub.integrations.dbas import load_dbas_settings
        from researchdatahub.integrations.service import send_to_dbas

        try:
            settings = load_dbas_settings(context.ai_home)
            if not (settings.enabled and settings.auto_import):
                return
            views = collect_views(context, include_archived=False)
        except Exception as exc:  # pragma: no cover - 交接是旁路
            _LOG.debug("auto DBAS handoff skipped: %s", exc)
            return
        for view in views:
            if view.plan_id != plan_id or view.status != "COMPLETED":
                continue
            try:
                send_to_dbas(context, view.view_id)
            except Exception as exc:  # pragma: no cover - DBAS 故障不得反向影响下载
                _LOG.warning("auto DBAS handoff for %s failed: %s", view.view_id, exc)

    def stop(self, job_id: str) -> bool:
        """请求停止：不再领取新任务，在途任务自然结束。

        只对**仍在运行**的作业返回 ``True``；已结束的作业不允许被改成 PAUSED。
        """
        handle = self.handle(job_id)
        if handle is None or not handle.running:
            return False
        handle.stop_event.set()
        runner = handle.runner
        if runner is not None:
            with contextlib.suppress(Exception):
                runner.request_stop()
        return True

    def set_source_paused(self, source_id: str, paused: bool) -> dict[str, object]:
        """按数据源暂停/恢复（持久化到 ``source_runtime``，立即对该源生效）。"""
        repository = self._context.repository()
        try:
            repository.set_source_paused(source_id, paused=paused)
        finally:
            repository.close()
        from researchdatahub.scheduler.source_isolation import SourceExecutionRegistry

        registry: SourceExecutionRegistry = self._context.execution_registry()
        state = registry.set_paused(source_id, paused)
        return state.as_dict()

    def resume_for_source(self, source_id: str) -> list[str]:
        """恢复**仅涉及该数据源**的暂停作业，返回新作业 ID。

        只挑"暂停中且计划里确实有这个源"的作业：恢复一个源不应该重启别的源
        或与它无关的作业（第三轮 §3.4 场景 5）。
        """
        repository = self._context.repository()
        candidates: list[str] = []
        try:
            for job in self._context.studio.list_jobs(limit=200):
                if job.state != "PAUSED" or not job.acquisition_plan_id:
                    continue
                try:
                    plan = repository.load_plan(job.acquisition_plan_id)
                except RdhError:
                    continue
                if any(task.asset.source_id == source_id for task in plan.tasks):
                    candidates.append(job.plan_id)
        finally:
            repository.close()
        resumed: list[str] = []
        for plan_id in dict.fromkeys(candidates):
            try:
                resumed.append(self.resume(plan_id).job_id)
            except RdhError:
                continue
        return resumed
