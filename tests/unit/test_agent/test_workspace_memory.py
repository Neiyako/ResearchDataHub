"""工作区记忆：失败与最优路径可写入、检索并自动复盘。"""

from __future__ import annotations

from pathlib import Path

from researchdatahub.agent.workspace_memory import (
    WorkspaceMemoryStore,
    record_run_outcome,
)


def test_record_and_recall_failure_and_best_path(tmp_path: Path) -> None:
    store = WorkspaceMemoryStore(tmp_path)
    store.record(
        kind="failure",
        task="ncar-ncss",
        summary="NCSS 单变量文件被请求级变量集合误判为缺失",
        details="按资产声明的变量校验，不要用整个请求的变量集合。",
        tags=("ncar", "variable_present"),
    )
    store.record(
        kind="best_path",
        task="ncar-ncss",
        summary="6 小时窗口 + 并发 2 是稳定的最短路径",
        tags=("ncar", "throughput"),
    )

    failures = store.recall("ncar 变量", kind="failure")
    assert len(failures) == 1
    assert "单变量" in failures[0].summary
    assert store.recall("并发", kind="best_path")[0].summary.startswith("6 小时")


def test_duplicate_signature_is_not_written_twice(tmp_path: Path) -> None:
    store = WorkspaceMemoryStore(tmp_path)
    first = store.record(kind="failure", task="t", summary="same")
    second = store.record(kind="failure", task="t", summary="same")
    assert first.entry_id == second.entry_id
    assert len(store.recent()) == 1


def test_record_run_outcome_captures_failures_and_success(tmp_path: Path) -> None:
    failure_summary = {
        "workers": 2,
        "counts": {"failed": 1},
        "unfinished": 1,
        "records": [
            {
                "task_id": "task-1",
                "outcome": "failed",
                "state": "FAILED",
                "error_code": "protocol_error",
                "detail": "remote size changed",
            }
        ],
        "recovered": [],
    }
    entries = record_run_outcome(
        tmp_path, plan_id="plan-1", request_id="req-1", summary=failure_summary
    )
    assert any(entry.kind == "failure" for entry in entries)

    success_summary = {
        "workers": 2,
        "counts": {"completed": 3},
        "unfinished": 0,
        "records": [
            {"task_id": f"task-{index}", "outcome": "completed", "state": "COMPLETED"}
            for index in range(3)
        ],
        "recovered": [],
    }
    entries = record_run_outcome(
        tmp_path, plan_id="plan-2", request_id="req-2", summary=success_summary
    )
    assert any(entry.kind == "best_path" for entry in entries)
    assert any("全部完成" in entry.summary for entry in entries)
