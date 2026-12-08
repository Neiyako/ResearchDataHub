"""Worker owner 身份：可解析、截断不伤尾部、跨机不误判。"""

from __future__ import annotations

import os

from researchdatahub.scheduler.identity import (
    build_worker_id,
    owner_is_alive,
    owner_process_identity,
)


def test_worker_id_is_parseable_and_alive() -> None:
    owner = build_worker_id("rdh-src-ncar", 3)
    assert len(owner) <= 64
    identity = owner_process_identity(owner)
    assert identity is not None
    host, pid = identity
    assert pid == os.getpid()
    assert host
    assert owner_is_alive(owner) is True


def test_long_prefix_does_not_truncate_host_pid_or_index() -> None:
    owner = build_worker_id("x" * 200, 17)
    assert len(owner) <= 64
    identity = owner_process_identity(owner)
    assert identity is not None
    assert identity[1] == os.getpid()
    # index 是最后一段
    assert owner.rsplit("-", 1)[-1] == "17"


def test_foreign_host_owner_is_unknown() -> None:
    assert owner_is_alive("rdh-worker-otherhost-12345-0") is None


def test_third_party_owner_format_is_unknown() -> None:
    for owner in ("crashed-worker", "rdh-src-ncar-0", "", None):
        assert owner_is_alive(owner) is None
