"""仅按资源表确定源站路径。语音与宣传图共用下载限流、校验和原子发布。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import io
import logging
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import quote
import wave

from PIL import Image

from src.app.cache_permissions import atomic_cache_write
from src.app.context import AppContext
from src.app.remote_download_manager import RemoteDownloadRequest, get_context_download_manager
from src.app.services.operator_skin_assets import PRTS_ASSET_HOSTS, SKIN_CONTENT_TYPES
from src.data.models.bundle import DataBundle
from src.data.models.operator_catalog import OperatorEntry

log = logging.getLogger(__name__)
AUDIO_HOST = "torappu.prts.wiki"
AUDIO_TYPES = frozenset({"audio/wav", "audio/wave", "audio/x-wav", "application/octet-stream"})
AUDIO_DIRS = {"JP": "voice", "CN_MANDARIN": "voice_cn", "EN": "voice_en", "KR": "voice_kr",
              "CN_TOPOLECT": "voice_custom", "ITA": "voice_custom", "GER": "voice_custom",
              "RUS": "voice_custom", "FRE": "voice_custom", "SPA": "voice_custom"}
_LOCKS = [asyncio.Lock() for _ in range(64)]


@dataclass(frozen=True)
class VoiceLine:
    key: str
    form_id: str
    skin_id: str | None
    language_id: str
    language: str
    actors: list[str]
    word: dict
    voice_path: str | None

    @property
    def source(self) -> str | None:
        asset = self.word.get("voiceAsset") or ""
        if not re.fullmatch(r"char_[a-zA-Z0-9_#]+/CN_[0-9]+", asset):
            return None
        folder = AUDIO_DIRS.get(self.language_id)
        if self.language_id == "LINKAGE":
            folder = {"Audio/Sound_Beta_2/Voice/": "voice",
                      "Audio/Sound_Beta_2/Voice_CN/": "voice_cn"}.get(self.voice_path)
        if not folder:
            return None
        return f"https://{AUDIO_HOST}/assets/audio/{folder}/{quote(asset.lower(), safe='/')}.wav"


def voice_lines(bundle: DataBundle, entry: OperatorEntry, language_id: str | None,
                skin_id: str | None, voice_id: str | None):
    index = bundle.operator_catalog
    game = bundle.tables["gamedata"]
    voices = game["charword_table"]
    skins = {s.voice_id: s.skin_id for s in bundle.operators[entry.base_id].skins() if s.voice_id}
    for key in index.voice_packs.get(entry.base_id, ()):
        skin = skins.get(key)
        if skin_id and skin != skin_id:
            continue
        form = game["skin_table"]["charSkins"][skin].get("tmplId") if skin else key
        if entry.kind == "form" and form != entry.op.id:
            continue
        for lang, info in voices["voiceLangDict"][key]["dict"].items():
            if language_id and language_id != lang:
                continue
            language = voices["voiceLangTypeDict"].get(lang, {}).get("name", lang)
            for wid, word in index.voice_words.get(info["wordkey"], ()):
                if voice_id and wid != voice_id:
                    continue
                allowed = voices.get("extraVoiceConfigData", {}).get(word["voiceId"], {}).get("validVoiceLang")
                if allowed is not None and lang not in allowed:
                    continue
                yield VoiceLine(wid, form or entry.base_id, skin, lang, language, info.get("cvName") or [],
                                word, info.get("voicePath"))


def audio_file(root: Path, line: VoiceLine) -> Path | None:
    if not line.source:
        return None
    # 文本修订时重新获取，不随无关的游戏版本切换重复下载。
    key = hashlib.sha256(f"{line.source}\n{line.word.get('voiceText')}".encode()).hexdigest()
    group = hashlib.sha256(line.word["charId"].encode()).hexdigest()[:16]
    return root / "cache" / "voices" / group / f"{key}.wav"


def _duration(source) -> float:
    with wave.open(source, "rb") as wav:
        frames = wav.getnframes()
        if not frames or not wav.getframerate() or frames > 300 * wav.getframerate():
            raise ValueError("无效 WAV 时长")
        wav.setpos(frames - 1)
        if len(wav.readframes(1)) != wav.getnchannels() * wav.getsampwidth():
            raise ValueError("不完整的 WAV 文件")
        return round(frames / wav.getframerate(), 3)


def cached_duration(path: Path) -> float | None:
    try:
        if not path.is_symlink():
            return _duration(str(path))
    except (OSError, EOFError, ValueError, RuntimeError, wave.Error):
        pass
    return None


async def _fetch(context: AppContext, request: RemoteDownloadRequest):
    try:
        return (await get_context_download_manager(context).download(request)).payload
    except HTTPError as exc:
        if exc.code == 404:
            log.debug("素材源缺失 %s", request.url)
            raise FileNotFoundError("上游缺少该素材") from exc
        raise


async def fetch_audio(context: AppContext, line: VoiceLine) -> tuple[Path, float]:
    path = audio_file(context.cfg.ResourcePath, line)
    if path is None:
        raise FileNotFoundError("无此语音资源")
    async with _LOCKS[hash(path) % len(_LOCKS)]:
        duration = await asyncio.to_thread(cached_duration, path)
        if duration is None:
            payload = await _fetch(context, RemoteDownloadRequest(
                url=line.source, timeout_seconds=15, max_bytes=12 * 1024 * 1024, allow_redirects=False,
                allowed_hosts=frozenset({AUDIO_HOST}), allowed_content_types=AUDIO_TYPES,
            ))
            duration = _duration(io.BytesIO(payload))
            await asyncio.to_thread(atomic_cache_write, path, payload)
        return path, duration


def _save_banner(path: Path, payload: bytes) -> Path:
    with Image.open(io.BytesIO(payload), formats=["PNG", "JPEG", "WEBP"]) as image:
        image.verify()
        target = path.with_suffix({"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[image.format])
    atomic_cache_write(target, payload)
    return target


async def fetch_banner(context: AppContext, source: str) -> Path:
    path = context.cfg.ResourcePath / "cache" / "gacha" / hashlib.sha256(source.encode()).hexdigest()
    async with _LOCKS[hash(path) % len(_LOCKS)]:
        for suffix in (".jpg", ".png", ".webp"):
            cached = path.with_suffix(suffix)
            if cached.is_file() and not cached.is_symlink():
                return cached
        payload = await _fetch(context, RemoteDownloadRequest(
            url=source, timeout_seconds=15, max_bytes=16 * 1024 * 1024, allow_redirects=False,
            allowed_hosts=PRTS_ASSET_HOSTS, allowed_content_types=SKIN_CONTENT_TYPES,
        ))
        return await asyncio.to_thread(_save_banner, path, payload)
