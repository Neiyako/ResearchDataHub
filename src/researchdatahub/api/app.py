"""本地应用入口：FastAPI 应用工厂与命令行启动。

启动方式
--------
```bash
rdh-api --port 8765          # 或：python -m researchdatahub.api.app
```

前端构建产物在 ``frontend/dist``；存在时由本服务直接托管（同源，无需 CORS），
不存在时返回一段安装说明，而不是空白页。
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from researchdatahub.api.context import AppContext, AppSettings, build_context
from researchdatahub.api.errors import install_error_handlers
from researchdatahub.api.local_auth import (
    LocalKeyMiddleware,
    RedactSecretsFilter,
    ensure_local_api_key,
)
from researchdatahub.api.routes_chat import router as chat_router
from researchdatahub.api.routes_core import router as core_router
from researchdatahub.api.routes_enablement import router as enablement_router
from researchdatahub.api.routes_integrations import router as integrations_router
from researchdatahub.api.routes_setup import router as setup_router
from researchdatahub.api.routes_studio import router as studio_router
from researchdatahub.api.runner import ExecutionManager
from researchdatahub.api.ws import router as ws_router
from researchdatahub.core.redaction import SECRET_ENV_VARS, install_secret_redaction

__all__ = ["create_app", "main"]

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _frontend_dist() -> Path:
    """仓库内 ``frontend/dist`` 优先；安装包内 ``researchdatahub/_frontend`` 兜底。"""
    repo = _REPO_ROOT / "frontend" / "dist"
    if (repo / "index.html").is_file():
        return repo
    return Path(__file__).resolve().parents[1] / "_frontend"


_FRONTEND_DIST = _frontend_dist()

_PLACEHOLDER = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>ResearchDataHub</title>
<style>body{{font-family:system-ui;margin:3rem auto;max-width:44rem;line-height:1.7;color:#222}}
code{{background:#f4f4f4;padding:.15rem .35rem;border-radius:4px}}</style></head>
<body><h1>ResearchDataHub 本地服务已启动</h1>
<p>后端 API 正常，但还没有前端构建产物。</p>
<pre><code>cd frontend
npm install
npm run build</code></pre>
<p>开发模式：<code>npm run dev</code>
（默认 http://localhost:5173，已代理 <code>/api</code> 与 <code>/ws</code>）。</p>
<p>API 文档：<a href="/docs">/docs</a></p>
</body></html>
"""


def _recover_stale_tasks(app_context: AppContext) -> None:
    """收敛上次进程崩溃遗留的 RUNNING/VERIFYING（心跳过期 → 可重试或失败）。

    没有这一步，僵尸任务会让下载中心永远停在「下载中」，并阻断文件清理。
    """
    try:
        from datetime import UTC, datetime

        from researchdatahub.scheduler.identity import owner_is_alive

        repo = app_context.repository()
        try:
            repo.release_expired(
                now=datetime.now(UTC),
                stale_timeout_seconds=(
                    app_context.app_config.defaults.integrity.stale_timeout_seconds
                ),
                lease_seconds=app_context.app_config.defaults.scheduler.lease_seconds,
                owner_alive=owner_is_alive,
            )
        finally:
            repo.close()
    except Exception:  # 恢复失败不阻止服务启动
        logging.getLogger(__name__).warning("startup recovery skipped", exc_info=True)


def create_app(
    settings: AppSettings | None = None,
    *,
    context: AppContext | None = None,
    require_local_key: bool = True,
    allow_remote: bool = False,
) -> FastAPI:
    """构造应用；``context`` 注入用于测试（不碰真实用户目录）。

    ``require_local_key`` 默认开启：启动时生成/读取 ``<storage.root>/local_api_key``，
    并对 ``/api/*``、``/ws/*`` 校验。回环 ``Host`` 上的浏览器同源请求可免密，
    外部 Agent 必须带 ``X-RDH-Key``；``allow_remote`` 时浏览器头不再放行。
    测试可显式关闭。
    """
    app_context = context or build_context(settings)
    install_secret_redaction(
        env_names=(
            *SECRET_ENV_VARS,
            *app_context.app_config.defaults.logging.redact_env,
        )
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # FastAPI 0.109+ 已弃用 on_event；启动恢复逻辑放进 lifespan。
        _recover_stale_tasks(app_context)
        yield

    app = FastAPI(
        title="ResearchDataHub Local API",
        version="2.0.0",
        description="AI plans. RDH executes. Human controls.",
        lifespan=lifespan,
    )
    app.state.context = app_context
    app.state.runner = ExecutionManager(app_context)
    app.state.local_api_key = None
    app.state.allow_remote = allow_remote
    if require_local_key:
        token = ensure_local_api_key(app_context.ai_home)
        app.state.local_api_key = token
        app.add_middleware(LocalKeyMiddleware, token=token, allow_browser=not allow_remote)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8765",
            "http://127.0.0.1:8765",
        ],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_error_handlers(app)
    app.include_router(core_router)
    app.include_router(studio_router)
    app.include_router(chat_router)
    app.include_router(enablement_router)
    app.include_router(setup_router)
    app.include_router(integrations_router)
    app.include_router(ws_router)

    if _FRONTEND_DIST.is_dir():
        assets = _FRONTEND_DIST / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
        index_file = _FRONTEND_DIST / "index.html"
        dist_root = _FRONTEND_DIST.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str) -> FileResponse:
            # 静态文件优先；其余路径交给 Vue Router（history 模式深链接）。
            # 必须解析后校验仍在 dist 内：`%2e%2e` 会在路由层被解码成 `..`，
            # 否则可读到 dist 之外的任意文件（包括密钥文件）。
            if full_path and "\x00" not in full_path:
                try:
                    candidate = (dist_root / full_path).resolve()
                except (OSError, RuntimeError):
                    candidate = dist_root / "__invalid__"
                if candidate.is_file() and candidate.is_relative_to(dist_root):
                    return FileResponse(candidate)
            return FileResponse(index_file)
    else:

        @app.get("/", response_class=HTMLResponse)
        def index() -> str:
            return _PLACEHOLDER

    return app


def main(argv: list[str] | None = None) -> None:
    """``rdh-api`` 命令行入口。"""
    parser = argparse.ArgumentParser(description="ResearchDataHub 本地应用服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    parser.add_argument("--config", type=Path, default=None, help="defaults.yaml 路径")
    parser.add_argument("--sources", type=Path, default=None, help="sources.yaml 路径")
    parser.add_argument("--root", default=None, help="覆盖 storage.root")
    parser.add_argument("--log-level", default="info")
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="允许监听非回环地址（API 无内置鉴权，仅在可信网络使用）",
    )
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.allow_remote:
        parser.error(
            "非回环地址需要显式 --allow-remote；本地 API 默认只监听本机。"
            "局域网暴露会让同网段的人尝试调用你的下载与本机文件能力"
        )
    if args.allow_remote:
        logging.getLogger(__name__).warning(
            "API 监听在 %s：已启用 Local API Key，但请确保网络边界可信", args.host
        )

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    redact = RedactSecretsFilter()
    for handler in logging.getLogger().handlers:
        handler.addFilter(redact)
    # 第二层：已知数据源凭证的值（含异常堆栈）在格式化阶段统一打码。
    install_secret_redaction()
    settings = AppSettings(
        config_path=args.config, sources_path=args.sources, storage_root=args.root
    )
    app = create_app(settings, allow_remote=args.allow_remote)

    import uvicorn

    # log_config=None：沿用上面的 root handler，脱敏 filter 才能覆盖 uvicorn 访问日志。
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level, log_config=None)


if __name__ == "__main__":  # pragma: no cover - 入口
    main()
