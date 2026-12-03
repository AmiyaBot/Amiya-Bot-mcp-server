"""干员卡片共用的游戏图片读取。"""
from __future__ import annotations

import base64
import logging
from pathlib import Path

from src.helpers.bundle import get_table

logger = logging.getLogger(__name__)


def _build_png_data_uri(path: Path) -> str | None:
    """读取 PNG 资源并转为 data uri；不存在返回 None（模板侧隐藏图片）"""
    if not path or not path.exists():
        return None
    try:
        payload = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{payload}"
    except Exception:
        logger.warning("读取图片资源失败: path=%s", path, exc_info=True)
        return None


def _build_token_avatar_data_uri(
    resource_root: Path, token_id: str, tables: dict | None = None
) -> str | None:
    """优先按精英阶段读取头像，最后从该召唤物的时装里回退。"""
    if not resource_root:
        return None
    skin_table = get_table(tables or {}, "skin_table", default={}) or {}
    skin_entries = skin_table.get("charSkins") or {}
    evolve = (skin_table.get("buildinEvolveMap") or {}).get(token_id) or {}
    base_ids = dict.fromkeys([*(evolve.get(phase) for phase in ("2", "1", "0")), f"{token_id}#1"])
    avatar_root = resource_root / "assets" / "avatar"

    def read_avatar(skin_id: str) -> str | None:
        avatar_id = (skin_entries.get(skin_id) or {}).get("avatarId")
        return _build_png_data_uri(avatar_root / f"{skin_id}.png") or (
            _build_png_data_uri(avatar_root / f"{avatar_id}.png") if avatar_id else None
        )

    for skin_id in base_ids:
        if skin_id and (avatar := read_avatar(skin_id)):
            return avatar
    for skin_id, skin in skin_entries.items():
        if skin.get("charId") == token_id and skin_id not in base_ids:
            if avatar := read_avatar(skin_id):
                return avatar
    return None


def _build_skill_icon_data_uri(resource_root: Path, icon_id: str) -> str | None:
    """读取技能图标并转为 data uri；图标缺失返回 None（模板侧隐藏图片）"""
    if not resource_root or not icon_id:
        return None
    icon_path = resource_root / "assets" / "skill" / icon_id
    if not icon_path.suffix:
        icon_path = icon_path.with_suffix(".png")
    return _build_png_data_uri(icon_path)


def _build_skin_portrait_data_uri(resource_root: Path, skin_id: str) -> str | None:
    """读取 180×360 皮肤半身像作为选择卡预览；缺失时由调用方回退到立绘。"""
    if not resource_root or not skin_id:
        return None
    return _build_png_data_uri(resource_root / "assets" / "portrait" / f"{skin_id}.png")
