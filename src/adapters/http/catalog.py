"""插件 API 共享的请求上下文、能力与版本发现。"""
from __future__ import annotations

import asyncio
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel

from src.adapters.http.common import Current, Snapshot, error
from src.adapters.http.queries import Result
from src.adapters.http.raw import json_file_response
from src.app.services.gacha import GachaSnapshot
from src.app.services.search_aliases import SearchAliasSnapshot
from src.data.models.operator_catalog import OperatorCatalog, OperatorEntry
from src.data.models.public_data import PublicFile
from src.helpers.card_urls import build_static_url

API_VERSION = "1.1.0"


class CachedJSONRoute(APIRoute):
    """先执行 FastAPI 的契约校验和序列化，再对实际返回内容进行协商和验证。"""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def respond(request: Request) -> Response:
            response = await handle(request)
            if response.status_code != 200 or response.media_type != "application/json":
                return response
            file = await asyncio.to_thread(PublicFile.from_bytes, response.body)
            return json_file_response(request, response.headers["X-Data-Version"], file, response.body)

        return respond


router = APIRouter(prefix="/api/v1", route_class=CachedJSONRoute, tags=["插件数据"], responses={
    304: {"description": "本次表示未改变"},
    404: {"description": "当前数据中无此 ID"},
    406: {"description": "仅支持 gzip 或 identity"},
    503: {"description": "所需数据尚未就绪"},
})


def catalog(snapshot: Current) -> OperatorCatalog:
    result = snapshot.bundle.operator_catalog
    if result is None:
        raise error(503, "干员索引尚未就绪")
    return result


def operator(snapshot: Current, operator_id: str) -> OperatorEntry:
    entry = catalog(snapshot).entries.get(operator_id)
    if not entry:
        raise error(404, "当前数据中无此干员或职业形态")
    return entry


Selected = Annotated[OperatorEntry, Depends(operator)]


def gacha_snapshot(snapshot: Snapshot) -> GachaSnapshot | None:
    repository = getattr(snapshot.context, "gacha_repository", None)
    return repository.get(catalog(snapshot)) if repository is not None else None


def require_gacha(snapshot: Current) -> GachaSnapshot:
    gacha = gacha_snapshot(snapshot)
    if gacha is None:
        raise error(503, "暂无有效的模拟卡池配置")
    return gacha


Gacha = Annotated[GachaSnapshot, Depends(require_gacha)]


def aliases(snapshot: Snapshot) -> SearchAliasSnapshot:
    repository = getattr(snapshot.context, "search_alias_repository", None)
    return repository.get_snapshot() if repository else SearchAliasSnapshot.empty()


def url(snapshot: Snapshot, mount: str, path: str) -> str:
    cfg = snapshot.context.cfg
    if getattr(cfg, "BaseUrl", None):
        return build_static_url(cfg=cfg, mount_path=mount, relative_path=path)
    return f"{snapshot.root_path}{mount}/{quote(path, safe='/')}"


class Versions(BaseModel):
    api_version: str
    game_version: str
    assets_version: str
    gacha_version: str | None
    alias_version: str | None


class Capabilities(BaseModel):
    api_version: str
    capabilities: dict[str, bool]
    voice_languages: dict[str, str]


@router.get("/version", summary="获取当前快照及独立配置的版本")
def version(snapshot: Current) -> Result[Versions]:
    gacha = gacha_snapshot(snapshot)
    return Result(version=snapshot.version, data=Versions(
        api_version=API_VERSION, game_version=snapshot.version, assets_version=snapshot.version,
        gacha_version=gacha.version if gacha else None, alias_version=aliases(snapshot).version,
    ))


@router.get("/capabilities", summary="发现插件接口、数据就绪状态和语音语言")
def capabilities(snapshot: Current) -> Result[Capabilities]:
    languages = snapshot.bundle.tables["gamedata"]["charword_table"].get("voiceLangTypeDict", {})
    return Result(version=snapshot.version, data=Capabilities(
        api_version=API_VERSION, capabilities={
            "operators": True, "operator_summary": True, "operator_assets": True,
            "operator_stories": True, "operator_voices": True, "voice_audio": True,
            "gacha_pools": gacha_snapshot(snapshot) is not None, "alias_resolution": True,
            "aliases_ready": aliases(snapshot).version is not None,
        }, voice_languages={k: v["name"] for k, v in languages.items()},
    ))
