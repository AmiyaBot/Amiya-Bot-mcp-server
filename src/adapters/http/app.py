from fastapi import FastAPI, Response
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse

from src.adapters.http.catalog import API_VERSION, router as catalog_router
from src.adapters.http.gacha import router as gacha_router
from src.adapters.http.media import router as media_router
from src.adapters.http.operators import router as operator_router
from src.adapters.http.queries import router as query_router
from src.adapters.http.raw import router as raw_router


catalog_router.include_router(operator_router)
catalog_router.include_router(gacha_router)
catalog_router.include_router(media_router)


def register_public_api(app: FastAPI) -> None:
    """在 MCP 根挂载之前注册，只将数据接口写入面向第三方的规范。"""
    app.include_router(raw_router)
    app.include_router(catalog_router)
    app.include_router(query_router)
    schema = get_openapi(
        title="AmiyaBot 明日方舟数据 API",
        version=API_VERSION,
        routes=[*raw_router.routes, *catalog_router.routes, *query_router.routes],
        description="固定地址提供当前数据。原始文件见 /manifest.json，结构化查询见 /api/v1。",
    )
    body = JSONResponse(schema).body

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def public_schema() -> Response:
        return Response(body, media_type="application/json", headers={"Cache-Control": "public, no-cache"})
