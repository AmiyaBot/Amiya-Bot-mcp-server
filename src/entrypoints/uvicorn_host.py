# src/entrypoints/uvicorn_host.py
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from contextlib import asynccontextmanager
from time import perf_counter
import uvicorn

import asyncio
import logging

from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.app.bootstrap_disk import build_context_from_disk
from src.app.logging import setup_logging
from src.app.memory_log_handler import get_memory_handler
from src.adapters.cmd.web_client import compute_service_code_revision
from src.adapters.cmd.web_client import resolve_service_git_sha
from src.adapters.mcp.app import register_asgi
from src.adapters.http.app import register_public_api
from src.adapters.cmd.app import execute_registered_command
from src.app.card_fileservier import register_cardserver_asgi
from src.app.static_media import StaticCacheControlMiddleware
from src.app.context import AppContext
from src.app.services.gacha import GachaRepository
from src.app.config import Config, load_from_disk
from src.app.runtime_state import resource_update_status_path
from src.app.services.resource_update import read_resource_update_status
from src.app.services.resource_update import resource_update_in_progress
from src.app.services.resource_update import wait_for_resource_update
from src.app.services.search_aliases import SEARCH_ALIAS_SYNC_INTERVAL_SECONDS
from src.app.services.operator_queries import search
from src.app.transformers.html_to_png_transformer import probe_playwright_chromium

log = logging.getLogger("asset")
LOCAL_REQUEST_HOSTS = {"127.0.0.1", "::1", "localhost"}


class CommandExecuteRequest(BaseModel):
    command: str
    args: str = ""
    output_format: Literal["markdown", "json"] = "markdown"


def _normalize_operator_check_queries(raw_items: list[str] | None) -> list[str]:
    default_queries = ["阿米娅", "凯尔希", "陈"]
    if not raw_items:
        return default_queries

    queries: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        normalized = str(raw or "").replace("，", ",").replace("、", ",")
        for item in normalized.split(","):
            query = item.strip()
            if not query or query in seen:
                continue
            seen.add(query)
            queries.append(query)

    return queries or default_queries


def _build_path_summary(path: Path) -> dict[str, Any]:
    exists = path.exists()
    is_file = path.is_file() if exists else False
    is_dir = path.is_dir() if exists else False
    size = None
    if is_file:
        try:
            size = path.stat().st_size
        except OSError:
            size = None

    return {
        "path": str(path),
        "exists": exists,
        "is_file": is_file,
        "is_dir": is_dir,
        "size": size,
    }


def build_resource_check_payload(
    app: FastAPI,
    *,
    cfg,
    operator_names: list[str] | None = None,
) -> dict[str, Any]:
    ctx = getattr(app.state, "ctx", None)
    repository = getattr(ctx, "data_repository", None) if isinstance(ctx, AppContext) else None
    update_status = read_resource_update_status(cfg)
    queries = _normalize_operator_check_queries(operator_names)
    resource_root = repository.get_resource_root() if repository else cfg.ResourcePath

    payload: dict[str, Any] = {
        "status": "ok",
        "code_revision": getattr(app.state, "code_revision", "unknown"),
        "git_sha": getattr(app.state, "git_sha", "unknown"),
        "resource_initialized": bool(repository and repository.has_local_resources()),
        "paths": {
            "project_root": str(cfg.ProjectRoot),
            "resource_root": _build_path_summary(cfg.ResourcePath),
            "runtime_state_root": _build_path_summary(cfg.ResourcePath / "runtime"),
            "active_resource_root": _build_path_summary(resource_root),
            "character_table": _build_path_summary(resource_root / "gamedata" / "excel" / "character_table.json"),
            "resource_update_status": _build_path_summary(resource_update_status_path(cfg)),
        },
        "bundle": {
            "ready": bool(repository and repository.is_ready()),
            "version": None,
            "version_date": repository.get_bundle_version_date() if repository else None,
            "operators_count": 0,
            "tokens_count": 0,
            "operator_name_index_count": 0,
            "operator_index_count": 0,
        },
        "operator_checks": [],
        "update_status": {
            "current_state": update_status.current_state,
            "last_result": update_status.last_result,
            "last_started_at": update_status.last_started_at,
            "last_finished_at": update_status.last_finished_at,
            "message": update_status.message,
            "version": update_status.version,
            "version_date": update_status.version_date,
        },
        "maintenance": repository.maintenance_state() if repository else None,
    }

    if not repository or not repository.is_ready():
        payload["operator_checks"] = [
            {
                "query": query,
                "exact_id": None,
                "search_message": "context_not_ready",
                "search_matches": [],
            }
            for query in queries
        ]
        return payload

    bundle = repository.get_bundle()
    payload["bundle"] = {
        "ready": True,
        "version": getattr(bundle, "version", None),
        "version_date": repository.get_bundle_version_date(),
        "operators_count": len(getattr(bundle, "operators", {}) or {}),
        "tokens_count": len(getattr(bundle, "tokens", {}) or {}),
        "operator_name_index_count": len(getattr(bundle, "operator_name_to_id", {}) or {}),
        "operator_index_count": len(getattr(bundle, "operator_index_to_id", {}) or {}),
        "enemies_count": len(getattr(bundle, "enemies", {}) or {}),
        "enemy_alias_index_count": len(getattr(bundle, "enemy_alias_to_ids", {}) or {}),
    }

    operator_checks: list[dict[str, Any]] = []
    for query in queries:
        exact_id = (getattr(bundle, "operator_name_to_id", {}) or {}).get(query)
        search_message = None
        search_matches: list[dict[str, str]] = []

        try:
            search_result = search(ctx, query, limit=5)
            search_payload = search_result.to_response()
            search_message = search_payload.get("message")
            search_data = search_payload.get("data") or {}
            if isinstance(search_data, dict):
                search_matches = list(search_data.get("items") or [])
        except Exception as exc:
            search_message = f"search_error: {exc}"

        operator_checks.append(
            {
                "query": query,
                "exact_id": exact_id,
                "search_message": search_message,
                "search_matches": search_matches,
            }
        )

    payload["operator_checks"] = operator_checks

    # 附加最近搜索相关日志，便于远端诊断
    memory_handler = get_memory_handler()
    if memory_handler is not None:
        # 只取搜索链路相关的日志关键字
        search_keywords = "search|build_sources|search_source_spec|get_bundle|DataBundle|DataRepository|operator_name"
        payload["recent_search_logs"] = memory_handler.query(
            keyword=search_keywords,
            lines=30,
        )

    return payload


async def _periodic_update_loop(
    app: FastAPI,
    interval_seconds: int = 15 * 60,
    health_check_interval_seconds: int = 60,
):
    log.info(
        "后台资源维护循环已启动: update_interval_seconds=%s health_check_interval_seconds=%s",
        interval_seconds,
        health_check_interval_seconds,
    )
    next_update_at = asyncio.get_running_loop().time() + interval_seconds
    while True:
        ctx = getattr(app.state, "ctx", None)
        if not isinstance(ctx, AppContext):
            log.warning("跳过后台资源刷新: reason=context_not_ready")
            await asyncio.sleep(health_check_interval_seconds)
            continue
        if not ctx.data_repository:
            log.warning("跳过后台资源刷新: reason=data_repository_missing")
            await asyncio.sleep(health_check_interval_seconds)
            continue

        try:
            started_at = perf_counter()
            try:
                await ctx.data_repository.ensure_bundle_fresh_from_disk()
            except Exception:
                log.warning("活动资源重新加载失败，交给自动恢复处理", exc_info=True)
            if not ctx.data_repository.is_ready():
                log.warning("资源健康检查失败，开始自动恢复")
                changed = await ctx.data_repository.recover_if_needed()
            elif asyncio.get_running_loop().time() >= next_update_at:
                log.info("开始执行后台资源更新检查")
                next_update_at = asyncio.get_running_loop().time() + interval_seconds
                changed = await ctx.data_repository.update_and_refresh()
            else:
                changed = False
            elapsed_ms = int((perf_counter() - started_at) * 1000)
            log.info(
                "后台资源维护完成: changed=%s ready=%s elapsed_ms=%s",
                changed,
                ctx.data_repository.is_ready(),
                elapsed_ms,
            )
        except asyncio.CancelledError:
            log.info("后台资源刷新循环收到取消信号")
            raise
        except Exception:
            log.exception("data_repository.update failed")
        await asyncio.sleep(health_check_interval_seconds)


async def _periodic_gacha_sync_loop(ctx: AppContext):
    restored = False
    while True:
        if ctx.data_repository.is_ready():
            catalog = ctx.data_repository.get_bundle().operator_catalog
            if catalog is not None:
                if not restored:
                    await asyncio.to_thread(ctx.gacha_repository.restore, catalog)
                    restored = True
                synced = await ctx.gacha_repository.sync(ctx.download_manager, catalog)
                await asyncio.sleep(3600 if synced else 300)
                continue
        await asyncio.sleep(10)


async def _periodic_alias_sync_loop(
    app: FastAPI,
    interval_seconds: int = SEARCH_ALIAS_SYNC_INTERVAL_SECONDS,
):
    """启动后立即同步一次，之后按固定间隔刷新统一搜索别名。"""
    log.info("后台别名同步循环已启动: interval_seconds=%s", interval_seconds)
    while True:
        ctx = getattr(app.state, "ctx", None)
        repository = (
            getattr(ctx, "search_alias_repository", None)
            if isinstance(ctx, AppContext)
            else None
        )
        if repository is None:
            log.warning("跳过后台别名同步: reason=repository_missing")
        else:
            try:
                started_at = perf_counter()
                result = await repository.sync()
                elapsed_ms = int((perf_counter() - started_at) * 1000)
                log.info(
                    "后台别名同步完成: ok=%s aliases=%s source_records=%s elapsed_ms=%s",
                    result.ok,
                    result.alias_count,
                    result.source_record_count,
                    elapsed_ms,
                )
            except asyncio.CancelledError:
                log.info("后台别名同步循环收到取消信号")
                raise
            except Exception:
                # repository.sync 已自行保留上一版；这里防止循环因意外异常退出。
                log.exception("search_alias_repository.sync failed")

        await asyncio.sleep(interval_seconds)


def uvicorn_main():
    # 初始化日志系统（从环境变量 LOG_LEVEL 读取级别，默认 DEBUG）
    import os as _os
    _log_level_str = _os.getenv("LOG_LEVEL", "DEBUG").upper()
    _log_level = getattr(logging, _log_level_str, logging.DEBUG)
    setup_logging(
        log_file="resources/logs/app.log",
        level=_log_level,
    )
    log.info("日志系统已初始化: level=%s", _log_level_str)

    cfg = load_from_disk()
    app = create_app(cfg)
    log.info("开始监听 HTTP 服务: host=0.0.0.0 port=9000")
    uvicorn.run(app, host="0.0.0.0", port=9000)


def create_app(cfg: Config) -> FastAPI:
    """创建与命令行、容器启动时相同的 HTTP 应用，监听地址由宿主提供。"""
    log.info(
        "准备启动 Web 服务: project_root=%s resource_path=%s base_url=%s dns_rebinding_protection=%s",
        cfg.ProjectRoot,
        cfg.ResourcePath,
        cfg.BaseUrl,
        cfg.McpDnsRebindingProtectionEnabled,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            log.info("开始初始化应用上下文")
            ctx = await build_context_from_disk(cfg, include_public_data=True)
            app.state.ctx = ctx
            app.state.code_revision = compute_service_code_revision(cfg.ProjectRoot)
            app.state.git_sha = resolve_service_git_sha(cfg.ProjectRoot)
            app.state.playwright_ready = None
            app.state.playwright_message = None

            resource_initialized = bool(
                ctx.data_repository and ctx.data_repository.has_local_resources()
            )
            log.info(
                "应用上下文初始化完成: resource_initialized=%s code_revision=%s git_sha=%s",
                resource_initialized,
                app.state.code_revision,
                app.state.git_sha,
            )

            playwright_ready, playwright_message = await probe_playwright_chromium()
            app.state.playwright_ready = playwright_ready
            app.state.playwright_message = playwright_message
            if playwright_ready:
                log.info("Playwright Chromium 运行时自检通过")
            else:
                log.warning(
                    "Playwright Chromium 运行时自检失败: %s",
                    playwright_message,
                )
        except Exception:
            log.exception("应用上下文初始化失败")
            raise

        session_manager = getattr(app.state, "mcp_session_manager", None)
        if session_manager is None:
            raise RuntimeError("MCP Streamable HTTP session manager 未注册")

        log.info("正在启动 MCP Streamable HTTP session manager")
        async with session_manager.run():
            resource_task = asyncio.create_task(
                _periodic_update_loop(app, interval_seconds=15 * 60)
            )
            alias_task = asyncio.create_task(
                _periodic_alias_sync_loop(
                    app,
                    interval_seconds=SEARCH_ALIAS_SYNC_INTERVAL_SECONDS,
                )
            )
            log.info("后台资源刷新与别名同步任务已创建")
            ctx.gacha_repository = GachaRepository(cfg.ResourcePath)
            gacha_task = asyncio.create_task(_periodic_gacha_sync_loop(ctx))

            try:
                yield
            finally:
                log.info("Web 服务进入关闭流程")
                resource_task.cancel()
                alias_task.cancel()
                gacha_task.cancel()
                await asyncio.gather(
                    gacha_task,
                    resource_task,
                    alias_task,
                    return_exceptions=True,
                )
                log.info("后台资源刷新与别名同步任务已停止")
                if ctx.data_repository:
                    await ctx.data_repository.close()
                    log.info("后台资源刷新子进程池已关闭")
        log.info("MCP Streamable HTTP session manager 已停止")

    app = FastAPI(lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,  # 用 "*" 时必须 False
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Length", "Content-Type", "Mcp-Session-Id", "ETag", "X-Data-Version"],
        max_age=86400,
    )

    # REQ-mcp-image-serving P0-3：静态媒体响应补 Cache-Control（StaticFiles 自身不设置）。
    app.add_middleware(StaticCacheControlMiddleware)

    register_cardserver_asgi(app, cfg=cfg)
    register_public_api(app)

    @app.get("/health/live", include_in_schema=False)
    async def health_live():
        """只验证 HTTP 事件循环存活，不触碰磁盘或外部依赖。"""
        # AI-CORRECTION 2026-09-04: 恢复耗尽后会读取一次事务锁状态；仅在未更新时请求重启。
        ctx = getattr(app.state, "ctx", None)
        repository = getattr(ctx, "data_repository", None)
        if repository is not None and repository.should_restart():
            updating = await asyncio.to_thread(resource_update_in_progress, cfg)
            if not updating:
                raise HTTPException(
                    status_code=503,
                    detail="Resource recovery exhausted; restart requested",
                )
        return {
            "status": "ok",
            "maintenance": repository.maintenance_state() if repository else None,
        }

    @app.get("/health/ready", include_in_schema=False)
    async def health_ready():
        """旧 bundle 在后台更新期间仍可用，因此继续就绪。"""
        # AI-CORRECTION 2026-09-04: 无可用 Bundle 或活动版本文件不可读时返回 503。
        ctx = getattr(app.state, "ctx", None)
        repository = getattr(ctx, "data_repository", None)
        if repository is None or not repository.is_ready():
            raise HTTPException(status_code=503, detail="Game data bundle is not ready")
        bundle = repository.get_bundle()
        return {
            "status": "ready",
            "bundle_version": getattr(bundle, "version", None),
            "maintenance": repository.maintenance_state(),
        }

    @app.get("/health/prestop", include_in_schema=False)
    async def health_prestop():
        released = await asyncio.to_thread(wait_for_resource_update, cfg, 840)
        if not released:
            raise HTTPException(
                status_code=503,
                detail="Timed out waiting for resource transaction",
            )
        return {"status": "safe-to-stop"}

    @app.get("/rest/status")
    async def status():
        update_status = read_resource_update_status(cfg)
        return {
            "status": "ok",
            "code_revision": getattr(app.state, "code_revision", "unknown"),
            "git_sha": getattr(app.state, "git_sha", "unknown"),
            "resource_initialized": bool(getattr(getattr(app.state, "ctx", None), "data_repository", None) and app.state.ctx.data_repository.has_local_resources()),
            "playwright": {
                "ready": getattr(app.state, "playwright_ready", None),
                "message": getattr(app.state, "playwright_message", None),
            },
            "update_status": {
                "current_state": update_status.current_state,
                "last_result": update_status.last_result,
                "last_started_at": update_status.last_started_at,
                "last_finished_at": update_status.last_finished_at,
                "message": update_status.message,
                "version": update_status.version,
                "version_date": update_status.version_date,
            },
            "maintenance": (
                app.state.ctx.data_repository.maintenance_state()
                if isinstance(getattr(app.state, "ctx", None), AppContext)
                else None
            ),
        }

    @app.get("/rest/resource-check")
    async def resource_check(operator_name: list[str] | None = Query(default=None)):
        return build_resource_check_payload(
            app,
            cfg=cfg,
            operator_names=operator_name,
        )

    @app.get("/rest/logs")
    async def query_logs(
        level: str | None = Query(default=None, description="按级别过滤: DEBUG/INFO/WARNING/ERROR"),
        keyword: str | None = Query(default=None, description="按消息或 logger 名关键字过滤"),
        lines: int = Query(default=100, ge=1, le=2000, description="返回的最大条数"),
        since: str | None = Query(default=None, description="ISO 时间戳，只返回此时间之后的日志"),
    ):
        """获取内存中的日志。"""
        handler = get_memory_handler()
        if handler is None:
            return {
                "total": 0,
                "returned": 0,
                "buffer_capacity": 0,
                "logs": [],
                "message": "内存日志处理器未初始化",
            }
        return handler.query(level=level, keyword=keyword, lines=lines, since=since)

    @app.get("/rest/logs/levels")
    async def log_level_counts():
        """获取各级别日志计数。"""
        handler = get_memory_handler()
        if handler is None:
            return {"levels": {}, "message": "内存日志处理器未初始化"}
        return {"levels": handler.level_counts()}

    @app.delete("/rest/logs")
    async def clear_logs():
        """清空内存日志缓冲区。"""
        handler = get_memory_handler()
        if handler is None:
            return {"ok": False, "message": "内存日志处理器未初始化"}
        handler.clear()
        return {"ok": True}

    @app.post("/rest/commands/execute")
    async def execute_command(request: Request, payload: CommandExecuteRequest):
        started_at = perf_counter()
        ctx = getattr(app.state, "ctx", None)
        if payload.command not in {"help", "exit", "config-path"} and not isinstance(ctx, AppContext):
            log.warning(
                "命令执行失败: command=%s reason=context_not_ready client=%s",
                payload.command,
                request.client.host if request.client else "unknown",
            )
            raise HTTPException(status_code=503, detail="应用上下文未就绪")

        request_ctx = ctx
        if isinstance(ctx, AppContext):
            request_ctx = replace(
                ctx,
                prefer_local_artifact_path=(request.client is not None and request.client.host in LOCAL_REQUEST_HOSTS),
                output_format=payload.output_format,
            )

        log.info(
            "开始执行远程命令: command=%s output_format=%s prefer_local_artifact_path=%s client=%s",
            payload.command,
            payload.output_format,
            getattr(request_ctx, "prefer_local_artifact_path", False) if request_ctx is not None else False,
            request.client.host if request.client else "unknown",
        )

        try:
            result = await execute_registered_command(request_ctx, payload.command, payload.args)
        except Exception:
            elapsed_ms = int((perf_counter() - started_at) * 1000)
            log.exception(
                "远程命令执行异常: command=%s elapsed_ms=%s client=%s",
                payload.command,
                elapsed_ms,
                request.client.host if request.client else "unknown",
            )
            raise

        elapsed_ms = int((perf_counter() - started_at) * 1000)
        response_payload = result.to_response()
        log.info(
            "远程命令执行完成: command=%s elapsed_ms=%s response_keys=%s",
            payload.command,
            elapsed_ms,
            sorted(response_payload.keys()),
        )
        return response_payload

    # Mount("/") 是兜底路由，必须在 REST 和静态资源路由之后注册。
    register_asgi(app, cfg=cfg)
    log.info("ASGI 路由注册完成")

    return app
