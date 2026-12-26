"""语音台词可独立查询。仅在明确访问一份素材时允许访问受控上游。"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.adapters.http.catalog import CachedJSONRoute, Selected, url
from src.adapters.http.common import Current, Snapshot, error
from src.adapters.http.gacha import SelectedPool
from src.adapters.http.queries import Result
from src.app.services.game_media import (
    VoiceLine, audio_file, cached_duration, fetch_audio, fetch_banner, voice_lines,
)
from src.app.services.operator_skin_assets import resolve_skin_artifact_by_id

log = logging.getLogger(__name__)
router = APIRouter(tags=["素材"], route_class=CachedJSONRoute)
BINARY = {"type": "string", "format": "binary"}
IMAGES = {200: {"content": {"image/*": {"schema": BINARY}}}, 502: {"description": "上游图片获取失败"}}


class Voice(BaseModel):
    voice_id: str
    line_id: str
    operator_id: str
    form_id: str
    title: str
    text: str
    language: str
    language_id: str
    voice_actor: list[str]
    skin_id: str | None
    audio_available: bool
    audio_status: Literal["cached", "on_demand", "missing", "failed", "text_only"]
    audio_url: str | None
    audio_fetch_url: str | None
    mime_type: str | None
    duration: float | None


class Voices(BaseModel):
    items: list[Voice]


def _voice_data(snapshot: Snapshot, operator_id: str, lines: list[VoiceLine]) -> list[Voice]:
    items = []
    cached = {}
    for line in lines:
        path = audio_file(snapshot.context.cfg.ResourcePath, line)
        duration, endpoint = None, None
        if path:
            if path.parent not in cached:
                # 不为每一条未下载的语音向网络文件系统发送一次 stat。
                cached[path.parent] = set(path.parent.glob("*.wav"))
            if path in cached[path.parent]:
                duration = cached_duration(path)
            endpoint = url(snapshot, "/api/v1/operators", f"{operator_id}/voices/{line.key}/audio")
            endpoint += "?" + urlencode({"language_id": line.language_id})
        items.append(Voice(
            voice_id=line.key, line_id=line.word["voiceId"], operator_id=operator_id,
            form_id=line.form_id, title=line.word.get("voiceTitle") or "", text=line.word.get("voiceText") or "",
            language=line.language, language_id=line.language_id, voice_actor=line.actors, skin_id=line.skin_id,
            audio_available=duration is not None, audio_fetch_url=endpoint, audio_url=endpoint if duration else None,
            audio_status="cached" if duration else "on_demand" if endpoint else "text_only",
            duration=duration, mime_type="audio/wav" if duration else None,
        ))
    return items


@router.get("/operators/{operator_id}/voices", summary="语音文本和本地可用性，指定单条后可按需获取音频")
async def voices(snapshot: Current, entry: Selected, language_id: str | None = None,
                 skin_id: str | None = None, voice_id: str | None = None,
                 resolve_audio: bool = False) -> Result[Voices]:
    lines = list(voice_lines(snapshot.bundle, entry, language_id, skin_id, voice_id))
    if resolve_audio and not (voice_id and language_id and len(lines) == 1):
        raise error(422, "仅能对一条匹配的 voice_id 和 language_id 解析音频")
    items = await asyncio.to_thread(_voice_data, snapshot, entry.op.id, lines)
    if resolve_audio and items[0].audio_status == "on_demand":
        item = items[0]
        try:
            _, item.duration = await fetch_audio(snapshot.context, lines[0])
            item.audio_status, item.audio_available = "cached", True
            item.mime_type, item.audio_url = "audio/wav", item.audio_fetch_url
        except FileNotFoundError:
            item.audio_status = "missing"
        except Exception:
            log.warning("语音下载失败 %s %s", voice_id, language_id, exc_info=True)
            item.audio_status = "failed"
    return Result(version=snapshot.version, data=Voices(items=items))


async def _serve(request: Request, path: Path, files: StaticFiles | None = None) -> Response:
    files = files or StaticFiles(directory=path.parent, check_dir=False)
    response = await files.get_response(path.name, request.scope)
    if path.suffix == ".wav" and response.status_code == 200:
        response.headers["Content-Type"] = "audio/wav"
        response.media_type = "audio/wav"
    response.headers.setdefault("Cache-Control", "public, no-cache")
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/operators/{operator_id}/voices/{voice_id}/audio", response_class=Response,
            responses={200: {"content": {"audio/wav": {"schema": BINARY}}},
                       206: {"description": "音频字节范围"}, 502: {"description": "上游音频获取失败"}},
            summary="按游戏语音 ID 和语言下载已校验的 WAV")
async def audio(request: Request, snapshot: Current, entry: Selected, voice_id: str, language_id: str) -> Response:
    lines = list(voice_lines(snapshot.bundle, entry, language_id, None, voice_id))
    if len(lines) != 1:
        raise error(404, "无此语音")
    try:
        path, _ = await fetch_audio(snapshot.context, lines[0])
    except FileNotFoundError:
        raise error(404, "缺少音频") from None
    except Exception:
        log.warning("获取语音失败 %s %s", voice_id, language_id, exc_info=True)
        raise error(502, "音频获取失败") from None
    return await _serve(request, path)


@router.get("/illustrations/{skin_id}", response_class=Response, responses=IMAGES,
            summary="按完整皮肤 ID 获取立绘，支持 w 和 q 缩放参数")
async def illustration(request: Request, snapshot: Current, skin_id: str,
                       w: int | None = None, q: int | None = None) -> Response:
    if skin_id not in snapshot.bundle.skins:
        raise error(404, "无此皮肤")
    try:
        artifact = await resolve_skin_artifact_by_id(snapshot.context, skin_id, resource_root=snapshot.bundle.resource_root)
    except Exception:
        log.warning("获取立绘失败 %s", skin_id, exc_info=True)
        raise error(502, "立绘获取失败") from None
    if artifact is None:
        raise error(404, "缺少立绘")
    return await _serve(request, artifact.path, getattr(request.app.state, "skin_files", None))


@router.get("/gacha/pools/{pool_id}/banner", response_class=Response, responses=IMAGES,
            summary="获取模拟卡池宣传图")
async def banner(request: Request, snapshot: Current, pool: SelectedPool) -> Response:
    if not pool.source.pool_image:
        raise error(404, "缺少宣传图")
    try:
        path = await fetch_banner(snapshot.context, pool.source.pool_image)
    except FileNotFoundError:
        raise error(404, "缺少宣传图") from None
    except Exception:
        log.warning("获取卡池宣传图失败 %s", pool.source.id, exc_info=True)
        raise error(502, "宣传图获取失败") from None
    return await _serve(request, path)
