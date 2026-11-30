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
import threading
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
    error: str | None = None
    runner: Any = None

    @property
    def running(self) -> bool:
        """线程是否仍在运行。"""
        return self.thread is not None and self.thread.is_alive()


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
            summary = runner.run(
                plan_id=acquisition_plan.plan_id,
                stop_event=handle.stop_event,
                workers_per_source=max_workers,
            )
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
            _LOG.warning("job %s failed: %s", handle.job_id, exc)
            try:
                context.studio.mark_job(handle.job_id, state="FAILED", error=exc.message)
            except Exception:  # pragma: no cover - 尽力记录
                _LOG.exception("cannot mark job %s failed", handle.job_id)
        except Exception as exc:
            handle.error = f"{type(exc).__name__}: {exc}"
            _LOG.exception("job %s crashed", handle.job_id)
            with contextlib.suppress(Exception):  # pragma: no cover - 尽力记录
                context.studio.mark_job(handle.job_id, state="FAILED", error=handle.error)
        finally:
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
