"""工作区记忆：把每次任务的失败与最优路径沉淀到本地，供下一次任务检索。

设计约束
--------
* **只写事实**：失败记录错误码/现象/规避方式；成功记录达成结果的最短路径与证据。
* **不含凭据**：写入前不做凭据展开，调用方也不得传入密钥。
* **按工作区隔离**：记忆文件位于 ``<storage.root>/agent/workspace-memory.jsonl``。
* **自动 + 显式两条路**：调度器/执行器在每次运行结束后自动记录运行结果；Agent 仍可用
  工具补充"为什么失败、怎么绕开"的经验。
* **追加式**：不原地改写历史；按签名去重，保留首次出现时间与次数。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "MEMORY_KINDS",
    "MEMORY_POLICY",
    "MemoryEntry",
    "WorkspaceMemoryStore",
    "record_run_outcome",
]

MEMORY_KINDS: tuple[str, ...] = ("failure", "success", "best_path", "warning")

MEMORY_POLICY = (
    "工作区记忆（强制）：开始任务前先检索同类任务的失败与最优路径；"
    "任务结束后（无论成功或失败）必须记录一条记忆——失败写错误现象、原因与规避方式，"
    "成功写达成结果的最短路径与验证证据。不要把 API Key、Cookie 或任何凭据写进记忆。"
)

_MAX_TEXT = 2000
_MAX_ENTRIES_READ = 5000
_WORD = re.compile(r"[A-Za-z0-9_]+|[一-鿿]{1,2}")


@dataclass(frozen=True)
class MemoryEntry:
    """一条工作区记忆。"""

    entry_id: str
    kind: str
    task: str
    summary: str
    details: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)
    plan_id: str | None = None
    request_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    signature: str = ""

    def as_dict(self) -> dict[str, Any]:
        """JSON 友好表示。"""
        return {
            "entry_id": self.entry_id,
            "kind": self.kind,
            "task": self.task,
            "summary": self.summary,
            "details": self.details,
            "tags": list(self.tags),
            "plan_id": self.plan_id,
            "request_id": self.request_id,
            "created_at": self.created_at.isoformat(),
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> MemoryEntry:
        """从落盘 JSON 还原；未知/损坏字段尽力降级。"""
        return cls(
            entry_id=str(payload.get("entry_id") or ""),
            kind=str(payload.get("kind") or "warning"),
            task=str(payload.get("task") or ""),
            summary=str(payload.get("summary") or ""),
            details=str(payload.get("details") or ""),
            tags=tuple(str(item) for item in payload.get("tags") or () if str(item)),
            plan_id=None if payload.get("plan_id") is None else str(payload["plan_id"]),
            request_id=(None if payload.get("request_id") is None else str(payload["request_id"])),
            created_at=_parse_time(payload.get("created_at")),
            signature=str(payload.get("signature") or ""),
        )


class WorkspaceMemoryStore:
    """按存储根隔离的 JSONL 记忆库（追加写入、容错读取）。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser()
        self.path = self.root / "agent" / "workspace-memory.jsonl"

    # -- 写 -------------------------------------------------------------- #
    def record(
        self,
        *,
        kind: str,
        task: str,
        summary: str,
        details: str = "",
        tags: Iterable[str] = (),
        plan_id: str | None = None,
        request_id: str | None = None,
    ) -> MemoryEntry:
        """追加一条记忆；完全相同的签名不重复写入。"""
        normalized_kind = kind.strip().lower()
        if normalized_kind not in MEMORY_KINDS:
            raise ValueError(f"unknown memory kind {kind!r}; expected one of {MEMORY_KINDS}")
        text = _clean(summary)
        if not text:
            raise ValueError("memory summary must not be empty")
        normalized_details = _clean(details)
        normalized_tags = tuple(_clean(str(tag))[:64] for tag in tags if str(tag).strip())
        signature = _signature(
            normalized_kind,
            task,
            text,
            details=normalized_details,
            tags=normalized_tags,
            plan_id=plan_id,
            request_id=request_id,
        )
        existing = self._read_entries()
        if any(item.signature == signature for item in existing):
            return next(item for item in existing if item.signature == signature)
        entry = MemoryEntry(
            entry_id=f"mem-{hashlib.sha256(signature.encode('utf-8')).hexdigest()[:12]}",
            kind=normalized_kind,
            task=_clean(task)[:200],
            summary=text,
            details=normalized_details,
            tags=normalized_tags,
            plan_id=plan_id,
            request_id=request_id,
            signature=signature,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.as_dict(), ensure_ascii=False) + "\n")
        return entry

    # -- 读 -------------------------------------------------------------- #
    def recall(
        self,
        query: str | None = None,
        *,
        kind: str | None = None,
        limit: int = 10,
    ) -> list[MemoryEntry]:
        """检索记忆：按关键词命中数排序，再按时间倒序；同签名只保留最近一条。"""
        entries = self._read_entries()
        normalized_kind = None if kind is None else kind.strip().lower()
        if normalized_kind is not None and normalized_kind not in MEMORY_KINDS:
            raise ValueError(f"unknown memory kind {kind!r}")
        deduped: dict[str, MemoryEntry] = {}
        for entry in entries:
            if normalized_kind is not None and entry.kind != normalized_kind:
                continue
            deduped[entry.signature or entry.entry_id] = entry
        pool = list(deduped.values())
        terms = _terms(query)
        if terms:
            scored = [
                (sum(1 for term in terms if term in _haystack(entry)), entry) for entry in pool
            ]
            scored = [item for item in scored if item[0] > 0]
            scored.sort(key=lambda item: (-item[0], _sort_time(item[1])))
            pool = [entry for _, entry in scored]
        else:
            pool.sort(key=_sort_time, reverse=True)
        return pool[: max(1, min(limit, 50))]

    def recent(self, limit: int = 10) -> list[MemoryEntry]:
        """最近记忆。"""
        return self.recall(limit=limit)

    def as_prompt_block(self, query: str | None = None, limit: int = 8) -> str:
        """给模型检索结果的可读摘要（没有记忆时返回空串）。"""
        entries = self.recall(query, limit=limit)
        if not entries:
            return ""
        lines = ["工作区记忆（历史经验，先验证再套用）："]
        for entry in entries:
            lines.append(f"- [{entry.kind}] {entry.summary}")
        return "\n".join(lines)

    # -- 内部 ------------------------------------------------------------ #
    def _read_entries(self) -> list[MemoryEntry]:
        if not self.path.is_file():
            return []
        entries: list[MemoryEntry] = []
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(payload, dict):
                        entries.append(MemoryEntry.from_dict(payload))
                    if len(entries) >= _MAX_ENTRIES_READ:
                        break
        except OSError:
            return []
        return entries


def record_run_outcome(
    root: str | Path,
    *,
    plan_id: str | None,
    request_id: str | None,
    summary: Mapping[str, Any],
) -> list[MemoryEntry]:
    """把一个运行汇总自动写成工作区记忆（失败 + 成功/最优路径）。

    ``summary`` 接受 ``RunSummary.as_dict()`` 形状；缺字段时降级为最小记录，不抛异常，
    因为记忆是旁路，不能反向影响下载结果。
    """
    try:
        store = WorkspaceMemoryStore(root)
        entries: list[MemoryEntry] = []
        raw_counts = summary.get("counts")
        counts: Mapping[str, Any] = raw_counts if isinstance(raw_counts, Mapping) else {}
        unfinished = int(summary.get("unfinished") or 0)
        raw_records = summary.get("records")
        records: list[Mapping[str, Any]] = (
            [record for record in raw_records if isinstance(record, Mapping)]
            if isinstance(raw_records, list)
            else []
        )
        failures = [
            record
            for record in records
            if isinstance(record, Mapping)
            and str(record.get("outcome") or "") not in {"completed", "skipped_identical"}
        ]
        failed_count = len(failures) + unfinished
        if failed_count:
            grouped: dict[str, list[Mapping[str, Any]]] = {}
            for record in failures[:50]:
                code = str(record.get("error_code") or record.get("outcome") or "unknown")
                grouped.setdefault(code, []).append(record)
            for code, items in grouped.items():
                examples = "; ".join(
                    f"{item.get('task_id')}: {str(item.get('detail') or '')[:200]}"
                    for item in items[:3]
                )
                entries.append(
                    store.record(
                        kind="failure",
                        task=f"plan {plan_id or '-'}",
                        summary=(
                            f"{failed_count} 个任务未成功（{code}），最近示例：{examples[:600]}"
                        ),
                        details=json.dumps(
                            {
                                "counts": counts,
                                "unfinished": unfinished,
                                "error_code": code,
                                "samples": [
                                    {
                                        "task_id": item.get("task_id"),
                                        "state": item.get("state"),
                                        "detail": item.get("detail"),
                                    }
                                    for item in items[:10]
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        tags=("failure", code),
                        plan_id=plan_id,
                        request_id=request_id,
                    )
                )
        if records and failed_count == 0:
            raw_recovered = summary.get("recovered")
            recovered: list[Any] = raw_recovered if isinstance(raw_recovered, list) else []
            entries.append(
                store.record(
                    kind="best_path",
                    task=f"plan {plan_id or '-'}",
                    summary=(
                        f"计划 {plan_id or '-'} 全部完成："
                        f"{len(records)} 个任务，{summary.get('workers', '?')} 并发，"
                        f"恢复 {len(recovered)} 个失联租约"
                    ),
                    details=json.dumps(
                        {
                            "counts": counts,
                            "started_at": summary.get("started_at"),
                            "finished_at": summary.get("finished_at"),
                            "recovered": recovered[:20],
                        },
                        ensure_ascii=False,
                    ),
                    tags=("success", "best_path"),
                    plan_id=plan_id,
                    request_id=request_id,
                )
            )
        return entries
    except Exception:
        return []


def _clean(value: object) -> str:
    text = str(value or "").strip()
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + "…"


def _signature(
    kind: str,
    task: str,
    summary: str,
    *,
    details: str = "",
    tags: Iterable[str] = (),
    plan_id: str | None = None,
    request_id: str | None = None,
) -> str:
    payload = "\x1f".join(
        (
            kind,
            task.strip().casefold(),
            summary.strip().casefold(),
            details.strip().casefold(),
            "\x1e".join(str(tag).strip().casefold() for tag in tags),
            (plan_id or "").strip(),
            (request_id or "").strip(),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _parse_time(value: object) -> datetime:
    text = str(value or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _sort_time(entry: MemoryEntry) -> str:
    return entry.created_at.isoformat()


def _terms(query: str | None) -> list[str]:
    if not query:
        return []
    return [match.group(0).casefold() for match in _WORD.finditer(query)]


def _haystack(entry: MemoryEntry) -> str:
    return " ".join(
        (entry.kind, entry.task, entry.summary, entry.details, " ".join(entry.tags))
    ).casefold()
