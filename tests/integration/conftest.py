"""集成测试共享夹具：复用 scheduler 的真实 SQLite / HTTP / 存储装配。"""

from __future__ import annotations

from tests.unit.test_scheduler.conftest import (  # noqa: F401 - pytest 通过模块命名空间收集
    config,
    db_path,
    factory,
    integrity,
    repo,
    repo_factory,
    server,
    storage,
)
