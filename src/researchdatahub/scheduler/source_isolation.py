"""数据源隔离执行架构：每个数据源一个独立执行域。

为什么不是"给任务加个 source 过滤"
----------------------------------
既有 ``DefaultTaskScheduler`` 是**一个全局线程池**：所有数据源的 worker 线程共享。
``per_source_limit`` 只限制了"同一源同时在跑几个任务"，但一个源的慢请求/卡死会
**占住池里的线程**，其它源就领不到活。这是故障传播，不是并发参数问题。

本模块把执行域切成三块：

* **领取边界**：每个源的线程只领该源的任务（``claim_tasks(source_id=...)``）。
* **资源边界**：线程数、连接池、并发额度、限流按源独立；共享的只有 SQLite 与文件系统。
* **故障边界**：每源独立的连续失败计数与熔断器；一个源进入 ``OPEN`` 只停自己。

刻意**不**做的事：不复制数据库、不复制事件系统、不复制任务生命周期接口。隔离靠接口和
资源边界，不靠复制整个应用（第三轮 §3.5）。
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import AcquisitionPlan, RecoveryResult
from researchdatahub.core.ports import IntegrityChecker, ManifestRepository
from researchdatahub.core.state import TaskState
from researchdatahub.progress.events import EventType
from researchdatahub.scheduler.backoff import BackoffPolicy
from researchdatahub.scheduler.cancellation import cancellations
from researchdatahub.scheduler.heartbeat import HeartbeatMonitor, LeaseGuard
from researchdatahub.scheduler.identity import build_worker_id
from researchdatahub.scheduler.models import (
    ExecutionRecord,
    RunSummary,
    SchedulerStorage,
    TaskOutcome,
    TransferExecutor,
)
from researchdatahub.scheduler.recovery import RecoveryService
from researchdatahub.scheduler.transport_pool import TransportPool
from researchdatahub.scheduler.worker import TaskExecutor

__all__ = [
    "DEFAULT_CIRCUIT_COOLDOWN_SECONDS",
    "DEFAULT_CIRCUIT_FAILURE_THRESHOLD",
    "SourceExecutionRegistry",
    "SourceExecutionState",
    "SourceIsolatedRunner",
]

DEFAULT_CIRCUIT_FAILURE_THRESHOLD = 5
"""连续失败多少次后熔断该源（只影响该源，不影响其他源）。"""

DEFAULT_CIRCUIT_COOLDOWN_SECONDS = 60.0
"""熔断冷却时长（秒）。冷却结束后放行一次，成功则闭合，失败则重新计时。"""

_MAX_RATE_LIMIT_DEFERRALS = 600
"""限流等待的最大轮数（约 ``600 × poll_interval``），避免线程永久空转。"""

_MAX_RETRY_PASSES = 3
"""同一作业内最多追加的执行轮数（只为等待退避到期的任务，不是无限重试）。"""

_MAX_RETRY_WAIT_SECONDS = 60.0
"""单次等待退避到期的上限；超过就结束本轮，由下一次 run 继续。"""


@dataclass
class SourceMetrics:
    """单个数据源的运行时计数（进程内事实，不落库）。"""

    claimed: int = 0
    completed: int = 0
    failed: int = 0
    quarantined: int = 0
    retried: int = 0
    bytes_transferred: int = 0
    rate_limit_deferrals: int = 0
    last_error: str | None = None
    last_activity_at: str | None = None

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图。"""
        return {
            "claimed": self.claimed,
            "completed": self.completed,
            "failed": self.failed,
            "quarantined": self.quarantined,
            "retried": self.retried,
            "bytes_transferred": self.bytes_transferred,
            "rate_limit_deferrals": self.rate_limit_deferrals,
            "last_error": self.last_error,
            "last_activity_at": self.last_activity_at,
        }


@dataclass
class SourceExecutionState:
    """一个数据源的执行域状态。

    ``paused`` 会持久化到 ``source_runtime`` 表；``circuit_open_until`` 只在进程内有效
    ——熔断是"此刻别打它"，重启后重新观察即可，不需要跨进程记忆。
    """

    source_id: str
    paused: bool = False
    consecutive_failures: int = 0
    circuit_open_until: float | None = None
    health: str = "UNKNOWN"
    configured_rate_per_minute: int | None = None
    metrics: SourceMetrics = field(default_factory=SourceMetrics)
    recent_claims: deque[float] = field(default_factory=deque)

    @property
    def circuit_open(self) -> bool:
        """熔断是否仍然生效。"""
        return self.circuit_open_until is not None and time.monotonic() < self.circuit_open_until

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图。"""
        return {
            "source_id": self.source_id,
            "paused": self.paused,
            "health": self.health,
            "circuit_open": self.circuit_open,
            "consecutive_failures": self.consecutive_failures,
            "rate_limit_per_minute": self.configured_rate_per_minute,
            "metrics": self.metrics.as_dict(),
        }


class SourceExecutionRegistry:
    """全部数据源执行域的线程安全注册表（进程内单例）。"""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_CIRCUIT_FAILURE_THRESHOLD,
        cooldown_seconds: float = DEFAULT_CIRCUIT_COOLDOWN_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")
        self._states: dict[str, SourceExecutionState] = {}
        self._lock = threading.Lock()
        self._failure_threshold = failure_threshold
        self._cooldown = cooldown_seconds
        self._clock = clock or time.monotonic

    # -- 状态读写 -------------------------------------------------------- #
    def state(self, source_id: str) -> SourceExecutionState:
        """取得（必要时创建）某数据源的执行域状态。"""
        with self._lock:
            state = self._states.get(source_id)
            if state is None:
                state = SourceExecutionState(source_id=source_id)
                self._states[source_id] = state
            return state

    def ensure(self, source_id: str, *, rate_limit_per_minute: int | None = None) -> None:
        """登记一个数据源（可在启动时批量调用以固定顺序）。"""
        state = self.state(source_id)
        with self._lock:
            state.configured_rate_per_minute = rate_limit_per_minute

    def set_paused(self, source_id: str, paused: bool) -> SourceExecutionState:
        """设置暂停开关（只影响该源的领取）。"""
        state = self.state(source_id)
        with self._lock:
            state.paused = paused
        return state

    def hydrate(self, rows: Mapping[str, Mapping[str, object]]) -> None:
        """用 ``source_runtime`` 表的持久化状态初始化（重启后仍生效）。"""
        with self._lock:
            for source_id, row in rows.items():
                state = self._states.get(source_id)
                if state is None:
                    state = SourceExecutionState(source_id=source_id)
                    self._states[source_id] = state
                state.paused = bool(row.get("paused"))
                health = row.get("health")
                if isinstance(health, str) and health:
                    state.health = health

    # -- 熔断与指标 ------------------------------------------------------ #
    def await_claim_slot(self, source_id: str) -> bool:
        """判断此刻是否允许领取：暂停 / 熔断 / 限流都不允许。

        ``False`` 只是"此刻不行"，调用方决定是短暂等待还是结束本轮。
        """
        state = self.state(source_id)
        if state.paused:
            return False
        if state.circuit_open:
            return False
        limit = state.configured_rate_per_minute
        if limit:
            now = self._clock()
            with self._lock:
                while state.recent_claims and now - state.recent_claims[0] > 60.0:
                    state.recent_claims.popleft()
                if len(state.recent_claims) >= limit:
                    state.metrics.rate_limit_deferrals += 1
                    return False
        return True

    def note_claim(self, source_id: str) -> None:
        """记录一次成功领取（用于每分钟限流窗口）。"""
        state = self.state(source_id)
        with self._lock:
            state.recent_claims.append(self._clock())
            state.metrics.claimed += 1
            state.metrics.last_activity_at = datetime.now(UTC).isoformat()

    def note_outcome(
        self,
        source_id: str,
        record: ExecutionRecord,
        *,
        bytes_transferred: int = 0,
    ) -> None:
        """记录一次执行结果并推进熔断器。

        熔断只作用于**本数据源**：``circuit_open_until`` 是每源字段，
        其他源的 :meth:`await_claim_slot` 完全不受影响。
        """
        state = self.state(source_id)
        with self._lock:
            state.metrics.last_activity_at = datetime.now(UTC).isoformat()
            state.metrics.bytes_transferred += max(0, int(bytes_transferred))
            if record.outcome is TaskOutcome.COMPLETED:
                state.metrics.completed += 1
                state.consecutive_failures = 0
                state.circuit_open_until = None
                state.health = "HEALTHY"
                return
            if record.outcome is TaskOutcome.QUARANTINED:
                state.metrics.quarantined += 1
                state.metrics.last_error = record.detail
                # 校验失败是**数据问题**，不是链路问题：不推进熔断计数器，
                # 否则一批坏文件会把整个数据源误判为不可用。
                state.health = "DEGRADED"
                return
            if record.outcome is TaskOutcome.RETRY_WAIT:
                state.metrics.retried += 1
                state.metrics.last_error = record.detail
                state.health = "DEGRADED"
                return
            if record.outcome is not TaskOutcome.FAILED:
                return
            state.metrics.failed += 1
            state.metrics.last_error = record.detail
            state.consecutive_failures += 1
            state.health = "DEGRADED"
            if state.consecutive_failures >= self._failure_threshold:
                state.circuit_open_until = self._clock() + self._cooldown
                state.health = "OPEN"

    def snapshot(self) -> list[dict[str, object]]:
        """全部数据源的状态快照（按 source_id 排序）。"""
        with self._lock:
            items = [self._states[key].as_dict() for key in sorted(self._states)]
        return items


class _RunCounters:
    """多执行域共享的结果收集器（线程安全；只统计事实）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.claimed = 0
        self.records: list[ExecutionRecord] = []
        self.errors: list[str] = []

    def claim(self) -> None:
        with self._lock:
            self.claimed += 1

    def record(self, record: ExecutionRecord) -> None:
        with self._lock:
            self.records.append(record)

    def error(self, message: str) -> None:
        with self._lock:
            self.errors.append(message)

    def snapshot(self) -> tuple[int, tuple[ExecutionRecord, ...], tuple[str, ...]]:
        with self._lock:
            return self.claimed, tuple(self.records), tuple(self.errors)


class SourceIsolatedRunner:
    """按数据源切分 worker 的执行器（替代全局线程池）。

    与 :class:`~researchdatahub.scheduler.scheduler.DefaultTaskScheduler` 的关系：
    二者都复用 :class:`TaskExecutor` / 心跳 / 恢复 / 状态机，区别只在**线程如何归属**。
    CLI 的 ``rdh task run`` 仍可用全局池（单用户单源场景更省线程）；本地应用（多源）
    使用本类。
    """

    def __init__(
        self,
        *,
        repo_factory: Callable[[], ManifestRepository],
        storage: SchedulerStorage,
        integrity: IntegrityChecker,
        transports: Mapping[str, Sequence[TransferExecutor]] | Sequence[TransferExecutor],
        config: DefaultsConfig | None = None,
        registry: SourceExecutionRegistry | None = None,
        clock: Callable[[], datetime] | None = None,
        random_source: Callable[[], float] | None = None,
        worker_prefix: str = "rdh-src",
        heartbeat_interval_seconds: float | None = None,
        lease_seconds: int | None = None,
        poll_interval_seconds: float = 0.25,
        progress: Any | None = None,
    ) -> None:
        self._repo_factory = repo_factory
        self._storage = storage
        self._integrity = integrity
        self._config = config or DefaultsConfig()
        self._clock = clock or _utc_now
        self._registry = registry or SourceExecutionRegistry()
        self._transports = transports
        self._progress = progress
        self._worker_prefix = worker_prefix
        self._poll_interval = max(0.0, poll_interval_seconds)
        self._heartbeat_interval = (
            self._config.scheduler.heartbeat_interval_seconds
            if heartbeat_interval_seconds is None
            else float(heartbeat_interval_seconds)
        )
        self._lease_seconds = (
            self._config.scheduler.lease_seconds if lease_seconds is None else int(lease_seconds)
        )
        if self._heartbeat_interval * 3 > self._lease_seconds:
            raise RdhError(
                "invalid lease configuration: heartbeat_interval * 3 must be <= lease_seconds"
            )
        self._run_lock = threading.Lock()
        self._running = False
        self._stop = threading.Event()
        self._backoff = BackoffPolicy(self._config.retry, random_source=random_source)

    # -- 属性 ------------------------------------------------------------ #
    @property
    def registry(self) -> SourceExecutionRegistry:
        """暴露执行域注册表（API / AI 工具读取指标）。"""
        return self._registry

    def paused_sources(self) -> dict[str, bool]:
        """各数据源的暂停状态（从持久层读，供 UI 显示与校验）。"""
        repo = self._repo_factory()
        try:
            rows = repo.source_runtime()
        except RdhError:
            rows = {}
        finally:
            repo.close()
        self._registry.hydrate(rows)
        return {source_id: bool(row.get("paused")) for source_id, row in rows.items()}

    def set_source_paused(self, source_id: str, paused: bool) -> dict[str, object]:
        """持久化并立即生效的按源暂停/恢复。"""
        repo = self._repo_factory()
        try:
            repo.set_source_paused(source_id, paused=paused)
        finally:
            repo.close()
        state = self._registry.set_paused(source_id, paused)
        return state.as_dict()

    # -- 执行 ------------------------------------------------------------ #
    def submit(self, plan: AcquisitionPlan) -> int:
        """把计划里的 ``PLANNED`` 任务推进到 ``QUEUED``（与全局调度器同语义，幂等）。"""
        repo = self._repo_factory()
        try:
            try:
                repo.load_plan(plan.plan_id)
            except RdhError:
                repo.save_plan(plan)
            from researchdatahub.core.state import transition

            submitted = 0
            for task in plan.tasks:
                current = repo.load_task(task.task_id)
                if current.state is not TaskState.PLANNED:
                    continue
                queued = transition(
                    current,
                    TaskState.QUEUED,
                    reason=f"submitted for plan {plan.plan_id}",
                    now=self._clock(),
                )
                repo.save_task_and_event(
                    queued,
                    expected_state=TaskState.PLANNED,
                    event="task_queued",
                    payload={"plan_id": plan.plan_id, "request_id": plan.request_id},
                )
                self._notify("task_queued", queued)
                submitted += 1
            return submitted
        finally:
            repo.close()

    def run(
        self,
        *,
        plan_id: str | None = None,
        request_id: str | None = None,
        source_ids: Sequence[str] | None = None,
        max_tasks: int | None = None,
        stop_event: threading.Event | None = None,
        workers_per_source: int | None = None,
    ) -> RunSummary:
        """并发执行各数据源的任务，直到没有可领取任务或收到停止信号。

        ``source_ids`` 为 ``None`` 时自动发现"该计划下出现过的全部数据源"，
        保证执行域覆盖所有源，而不是只跑第一个。
        """
        with self._run_lock:
            if self._running:
                raise RdhError("source-isolated runner is already running")
            self._running = True
        self._stop = stop_event or threading.Event()
        try:
            return self._run_locked(
                plan_id=plan_id,
                request_id=request_id,
                source_ids=source_ids,
                max_tasks=max_tasks,
                workers_per_source=workers_per_source,
            )
        finally:
            with self._run_lock:
                self._running = False

    def request_stop(self) -> None:
        """请求停止（所有执行域停止领取新任务）。"""
        self._stop.set()

    # -- 内部 ------------------------------------------------------------ #
    def _run_locked(
        self,
        *,
        plan_id: str | None,
        request_id: str | None,
        source_ids: Sequence[str] | None,
        max_tasks: int | None,
        workers_per_source: int | None,
    ) -> RunSummary:
        started_at = self._clock()
        sources = list(source_ids) if source_ids else self._discover_sources(plan_id, request_id)
        for source_id in sources:
            self._registry.ensure(source_id)
        self._hydrate_paused(sources)

        try:
            recovered = self._release_expired()
        except RdhError:
            recovered = ()
        per_source = self._workers_per_source(len(sources), workers_per_source)
        counters = _RunCounters()
        guard = LeaseGuard()
        heartbeat = HeartbeatMonitor(
            self._repo_factory,
            guard,
            interval_seconds=self._heartbeat_interval,
            lease_seconds=self._lease_seconds,
            clock=self._clock,
        )
        workers = 0
        heartbeat.start()
        try:
            for pass_index in range(_MAX_RETRY_PASSES + 1):
                threads = self._spawn(
                    sources, per_source, guard, counters, plan_id, request_id, max_tasks
                )
                workers = max(workers, len(threads))
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                if self._stop.is_set():
                    break
                if self._count_unfinished(request_id, plan_id) == 0:
                    break
                # 只剩退避中的任务时，等它到期再跑一轮（有界）；否则交给下一次 run。
                delay = self._next_retry_delay(request_id, plan_id)
                if (
                    delay is None
                    or delay > _MAX_RETRY_WAIT_SECONDS
                    or pass_index >= _MAX_RETRY_PASSES
                ):
                    break
                if self._stop.wait(max(0.0, delay)):
                    break
        finally:
            heartbeat.request_stop()
            heartbeat.join(timeout=max(5.0, self._heartbeat_interval * 2))
        fatal = heartbeat.fatal
        if fatal is not None:
            raise RdhError(f"heartbeat thread crashed: {fatal!r}")
        _, records, errors = counters.snapshot()
        heartbeat_errors = heartbeat.errors
        unfinished = self._count_unfinished(request_id, plan_id)
        return RunSummary(
            started_at=started_at,
            finished_at=self._clock(),
            workers=max(1, workers),
            records=records,
            recovered=tuple(recovered) if isinstance(recovered, tuple) else (),
            errors=(*errors, *heartbeat_errors),
            unfinished=unfinished,
        )

    def _spawn(
        self,
        sources: Sequence[str],
        per_source: int,
        guard: LeaseGuard,
        counters: _RunCounters,
        plan_id: str | None,
        request_id: str | None,
        max_tasks: int | None,
    ) -> list[threading.Thread]:
        """为一轮执行创建各数据源的 worker 线程（尚未 start）。"""
        threads: list[threading.Thread] = []
        for source_id in sources:
            for index in range(per_source):
                threads.append(
                    threading.Thread(
                        target=self._source_loop,
                        args=(source_id, index, guard, counters, plan_id, request_id, max_tasks),
                        name=f"{self._worker_prefix}-{source_id}-{index}",
                        daemon=True,
                    )
                )
        return threads

    def _next_retry_delay(self, request_id: str | None, plan_id: str | None) -> float | None:
        """最早的 ``RETRY_WAIT`` 到期还有多少秒；没有退避任务时返回 ``None``。"""
        repo = self._repo_factory()
        try:
            now = self._clock()
            delays: list[float] = []
            for task in repo.list_tasks(request_id=request_id, plan_id=plan_id):
                if task.state is not TaskState.RETRY_WAIT:
                    continue
                if task.scheduled_at is None:
                    return None
                delays.append((task.scheduled_at - now).total_seconds())
            if not delays:
                return None
            return max(0.0, min(delays))
        finally:
            repo.close()

    def _workers_per_source(self, source_count: int, requested: int | None) -> int:
        limit = self._config.concurrency.per_source_limit
        if requested is not None and requested >= 1:
            return min(requested, limit)
        budget = max(1, self._config.scheduler.max_workers)
        share = max(1, budget // max(1, source_count))
        return min(limit, share)

    def _discover_sources(self, plan_id: str | None, request_id: str | None) -> list[str]:
        """列出该计划下真正用到的数据源（按 source_id 排序）。"""
        repo = self._repo_factory()
        try:
            found: set[str] = set()
            for task in repo.list_tasks(request_id=request_id, plan_id=plan_id):
                found.add(task.asset.source_id)
            return sorted(found)
        finally:
            repo.close()

    def _hydrate_paused(self, sources: Sequence[str]) -> None:
        repo = self._repo_factory()
        try:
            rows = repo.source_runtime()
        except RdhError:
            rows = {}
        finally:
            repo.close()
        self._registry.hydrate(rows)
        for source_id in sources:
            self._registry.ensure(source_id)

    def _release_expired(self) -> tuple[RecoveryResult, ...]:
        recovery = RecoveryService(
            repo_factory=self._repo_factory,
            storage=self._storage,
            integrity=self._integrity,
            config=self._config,
            clock=self._clock,
        )
        return recovery.release_expired()

    def _source_loop(
        self,
        source_id: str,
        index: int,
        guard: LeaseGuard,
        counters: _RunCounters,
        plan_id: str | None,
        request_id: str | None,
        max_tasks: int | None,
    ) -> None:
        """一个数据源的一个 worker：只领该源的任务。"""
        # owner 必须与 build_worker_id 的格式一致，恢复流程才能解析 host/pid，
        # 对同机已崩溃的 worker 立即回收租约，而不是干等 stale 超时。
        owner = build_worker_id(f"{self._worker_prefix}-{source_id}", index)
        repo: ManifestRepository | None = None
        executor: TaskExecutor | None = None
        deferrals = 0
        try:
            repo = self._repo_factory()
            try:
                pool = TransportPool(self._for_source(source_id))
            except RdhError as exc:
                counters.error(f"{source_id}: no usable transport: {exc}")
                return
            executor = TaskExecutor(
                storage=self._storage,
                integrity=self._integrity,
                transports=pool,
                backoff=self._backoff,
                config=self._config,
                clock=self._clock,
                progress=self._progress,
            )
            while not self._stop.is_set():
                if max_tasks is not None and counters.snapshot()[0] >= max_tasks:
                    return
                state = self._registry.state(source_id)
                if state.paused or state.circuit_open:
                    # 暂停是用户意图、熔断是保护动作：两者都让**该源**本轮结束，
                    # 其他源的线程继续跑。恢复/冷却后由下一次 run 继续领取。
                    self._source_event(
                        EventType.SOURCE_WORKER_UPDATED,
                        source_id,
                        {"active_workers": 0, **state.as_dict()},
                    )
                    return
                if not self._registry.await_claim_slot(source_id):
                    # 仅剩"限流窗口已满"：短暂等待再试，但不无限空转。
                    deferrals += 1
                    self._source_event(
                        EventType.SOURCE_RATE_LIMITED,
                        source_id,
                        {"deferrals": deferrals},
                    )
                    if deferrals > _MAX_RATE_LIMIT_DEFERRALS:
                        return
                    if self._stop.wait(self._poll_interval or 0.25):
                        return
                    continue
                deferrals = 0
                try:
                    claimed = repo.claim_tasks(
                        owner=owner,
                        limit=1,
                        now=self._clock(),
                        lease_seconds=self._lease_seconds,
                        request_id=request_id,
                        plan_id=plan_id,
                        per_source_limit=self._config.concurrency.per_source_limit,
                        source_id=source_id,
                    )
                except RdhError as exc:
                    counters.error(f"{source_id}: claim failed: {exc}")
                    return
                if not claimed:
                    return
                task = claimed[0]
                counters.claim()
                self._registry.note_claim(source_id)
                self._source_event(
                    EventType.SOURCE_QUEUE_UPDATED,
                    source_id,
                    {
                        "claimed": counters.snapshot()[0],
                        **self._registry.state(source_id).as_dict(),
                        **self._source_progress(source_id),
                    },
                )
                lease_lost = guard.register(task.task_id, owner)
                cancellations.register(task.task_id, lease_lost)
                try:
                    record = executor.execute(
                        repo=repo, task=task, owner=owner, lease_lost=lease_lost
                    )
                except RdhError as exc:
                    counters.error(f"{source_id}: worker error: {exc}")
                    record = ExecutionRecord(
                        task_id=task.task_id,
                        outcome=TaskOutcome.ERROR,
                        state=TaskState.RUNNING,
                        detail=f"worker error: {exc}",
                    )
                finally:
                    cancellations.unregister(task.task_id, lease_lost)
                    guard.unregister(task.task_id)
                counters.record(record)
                self._registry.note_outcome(
                    source_id, record, bytes_transferred=record.bytes_transferred
                )
                self._source_event(
                    EventType.SOURCE_SPEED_UPDATED,
                    source_id,
                    {
                        "bytes_transferred": int(record.bytes_transferred or 0),
                        "outcome": str(getattr(record.outcome, "value", record.outcome)),
                        **self._source_progress(source_id),
                    },
                )
                self._source_event(
                    EventType.SOURCE_HEALTH_UPDATED,
                    source_id,
                    self._registry.state(source_id).as_dict(),
                )
        finally:
            if repo is not None:
                repo.close()

    def _for_source(self, source_id: str) -> Sequence[TransferExecutor]:
        """取该数据源专属的传输实例（独立连接池 / 独立代理）。"""
        if isinstance(self._transports, Mapping):
            return self._transports.get(source_id) or self._transports.get("*") or ()
        return self._transports

    def _notify(self, method: str, *args: Any, **kwargs: Any) -> None:
        """调用进度记录器的生命周期方法；旁路故障不影响执行。"""
        if self._progress is None:
            return
        with contextlib.suppress(Exception):
            getattr(self._progress, method)(*args, **kwargs)

    def _source_event(self, event_type: EventType, source_id: str, payload: dict[str, Any]) -> None:
        if self._progress is None:
            return
        with contextlib.suppress(Exception):
            self._progress.source_event(event_type, source_id, payload)

    def _source_progress(self, source_id: str) -> dict[str, Any]:
        if self._progress is None:
            return {}
        with contextlib.suppress(Exception):
            return dict(self._progress.source_snapshot(source_id))
        return {}

    def _count_unfinished(self, request_id: str | None, plan_id: str | None) -> int:
        repo = self._repo_factory()
        try:
            from researchdatahub.core.state import TERMINAL_STATES

            return sum(
                1
                for task in repo.list_tasks(request_id=request_id, plan_id=plan_id)
                if task.state not in TERMINAL_STATES
            )
        finally:
            repo.close()


def _utc_now() -> datetime:
    return datetime.now(UTC)
