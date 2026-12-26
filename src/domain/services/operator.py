from __future__ import annotations
import base64
import logging
from pathlib import Path
import re

from src.helpers.gamedata.search import build_sources, search_source_spec

from src.helpers.bundle import get_table, html_tag_format

from src.app.context import AppContext, get_bundle_resource_root
from src.data.models.bundle import DataBundle
from src.domain.models.operator import Operator
from src.domain.types import QueryResult
from src.domain.services.operator_autochess import build_operator_autochess
from src.helpers.glossary import mark_glossary_used_terms

logger = logging.getLogger(__name__)
SKILL_ASSET_PATH = Path("assets") / "skill"
BUILDING_SKILL_ASSET_PATH = Path("assets") / "building_skill"
OPERATOR_TEMPLATE_ASSET_PATH = Path("data") / "templates" / "operator_info" / "assets"
OPERATOR_TEMPLATE_BG_PATH = OPERATOR_TEMPLATE_ASSET_PATH / "operator_bg.png"
OPERATOR_TEMPLATE_FONT_PATH = OPERATOR_TEMPLATE_ASSET_PATH / "HarmonyOS_Sans_SC.ttf"
ITEM_ASSET_PATH = Path("assets") / "item"
MODULE_ATTR_KEY_MAP = {
    "max_hp": "maxHp",
    "atk": "atk",
    "def": "def",
    "defense": "def",
    "magic_resistance": "magicResistance",
    "attack_speed": "attackSpeed",
    "base_attack_time": "baseAttackTime",
    "block_cnt": "blockCnt",
    "cost": "cost",
    "respawn_time": "respawnTime",
}
CLASS_ICON_ASSET_MAP = {
    "近卫": "tier6_guard.png",
    "先锋": "tier6_pioneer.png",
    "狙击": "tier6_sniper.png",
    "重装": "tier6_tank.png",
    "医疗": "tier6_medic.png",
    "术师": "tier6_caster.png",
    "辅助": "tier6_supporter.png",
    "特种": "tier6_special.png",
}

class OperatorNotFoundError(ValueError):
    pass


def build_potential_list(op, tables) -> list[dict]:
    character_table = get_table(tables, "character_table", source="gamedata", default={})
    raw_list = (character_table.get(op.id) or {}).get("potentialRanks") or []
    result = []
    for index, item in enumerate(raw_list):
        description = str(item.get("description") or "").strip()
        if not description:
            continue
        result.append(
            {
                "potential_rank": index,
                "potential_desc": description,
            }
        )
    return result


def build_building_skills(op, tables) -> list[dict]:
    building_data = get_table(tables, "building_data", source="gamedata", default={})
    char_entry = (building_data.get("chars") or {}).get(op.id) or {}
    buff_table = building_data.get("buffs") or {}

    result = []
    for buff_group in char_entry.get("buffChar") or []:
        for buff in buff_group.get("buffData") or []:
            buff_id = buff.get("buffId")
            detail = buff_table.get(buff_id) or {}
            name = str(detail.get("buffName") or "").strip()
            desc = html_tag_format(str(detail.get("description") or "")).replace("\\n", "\n").strip()
            if not name and not desc:
                continue

            cond = buff.get("cond") or {}
            phase_raw = str(cond.get("phase") or "")
            match = re.search(r"(\d+)$", phase_raw)
            phase_num = int(match.group(1)) if match else 0

            result.append(
                {
                    "bs_unlocked": phase_num,
                    "bs_name": name,
                    "bs_desc": desc,
                    "bs_icon": str(detail.get("skillIcon") or ""),
                    "bs_room_type": str(detail.get("roomType") or ""),
                }
            )
    return result

def build_base_attr(op) -> dict:
    """
    返回模板使用的基础属性 dict（key 与旧模板一致）
    """
    if not op.phases:
        return {}

    last_phase = op.phases[-1]
    frame = last_phase.max_frame
    if not frame:
        return {}

    a = frame.data  # OperatorAttributes

    return {
        "maxHp": a.max_hp,
        "atk": a.atk,
        "def": a.defense,
        "magicResistance": a.magic_resistance,
        "attackSpeed": a.attack_speed,
        "baseAttackTime": a.base_attack_time,
        "blockCnt": a.block_cnt,
        "cost": a.cost,
        "respawnTime": a.respawn_time,
    }


def build_trust_attr(op) -> dict:
    """
    信赖满级（50）的加成
    """
    frames = getattr(op, "favorKeyFrames", None)
    if not frames:
        return {}

    # 找 level=50 的
    f = next((x for x in frames if x["level"] == 50), None)
    if not f:
        return {}

    d = f.get("data", {})
    return {
        "maxHp": d.get("maxHp", 0),
        "atk": d.get("atk", 0),
        "def": d.get("def", 0),
    }


def _normalize_attr_value(value: object) -> int | float | object:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value

    if number.is_integer():
        return int(number)
    return number


def build_module_attr(op) -> dict:
    modules = getattr(op, "modules", None) or []
    for module in reversed(modules):
        phases = (getattr(module, "battle_detail", {}) or {}).get("phases") or []
        if not phases:
            continue

        attr_board = (phases[-1] or {}).get("attributeBlackboard") or []
        result: dict[str, int | float | object] = {}
        for item in attr_board:
            raw_key = str(item.get("key") or "").strip()
            target_key = MODULE_ATTR_KEY_MAP.get(raw_key)
            if not target_key:
                continue

            value = _normalize_attr_value(item.get("value"))
            if value in (None, ""):
                continue

            existing = result.get(target_key)
            if isinstance(existing, (int, float)) and isinstance(value, (int, float)):
                result[target_key] = _normalize_attr_value(existing + value)
            else:
                result[target_key] = value

        if result:
            return result

    return {}


def _build_image_data_uri(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix == ".png":
        mime = "image/png"
    elif suffix == ".webp":
        mime = "image/webp"
    elif suffix in {".jpg", ".jpeg"}:
        mime = "image/jpeg"
    else:
        return None

    try:
        payload = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:{mime};base64,{payload}"


def _build_file_uri(path: Path) -> str | None:
    if not path.exists():
        return None

    try:
        return path.resolve().as_uri()
    except OSError:
        return None


def build_skill_icon_data(op, resource_root: Path) -> dict[str, str]:
    asset_root = resource_root / SKILL_ASSET_PATH
    result: dict[str, str] = {}

    for skill in op.skills or []:
        icon_name = str(getattr(skill, "icon", "") or "").strip()
        if not icon_name or icon_name in result:
            continue

        asset_path = asset_root / icon_name
        if not asset_path.suffix:
            asset_path = asset_path.with_suffix(".png")
        if not asset_path.exists():
            continue

        data_uri = _build_image_data_uri(asset_path)
        if data_uri:
            result[icon_name] = data_uri

    return result


def build_building_skill_icon_data(items: list[dict], resource_root: Path) -> dict[str, str]:
    asset_root = resource_root / BUILDING_SKILL_ASSET_PATH
    result: dict[str, str] = {}

    for item in items:
        icon_name = str(item.get("bs_icon") or "").strip()
        if not icon_name or icon_name in result:
            continue

        asset_path = asset_root / icon_name
        if not asset_path.suffix:
            asset_path = asset_path.with_suffix(".png")
        if not asset_path.exists():
            continue

        data_uri = _build_image_data_uri(asset_path)
        if data_uri:
            result[icon_name] = data_uri

    return result


def build_operator_template_bg_data(project_root: Path) -> str | None:
    return _build_image_data_uri(project_root / OPERATOR_TEMPLATE_BG_PATH)


def build_operator_template_bg_url(project_root: Path) -> str | None:
    return _build_file_uri(project_root / OPERATOR_TEMPLATE_BG_PATH)


def build_operator_template_font_url(project_root: Path) -> str | None:
    return _build_file_uri(project_root / OPERATOR_TEMPLATE_FONT_PATH)


def build_operator_class_icon_data(op, resource_root: Path) -> str | None:
        asset_name = CLASS_ICON_ASSET_MAP.get(getattr(op, "classes", "") or "")
        if not asset_name:
                return None
        asset_path = resource_root / ITEM_ASSET_PATH / asset_name
        if not asset_path.exists():
                return None
        return _build_image_data_uri(asset_path)


def build_potential_icon_data() -> str:
        svg = """
<svg xmlns='http://www.w3.org/2000/svg' width='25' height='25' viewBox='0 0 25 25'>
    <defs>
        <linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>
            <stop offset='0%' stop-color='#edf7ff'/>
            <stop offset='100%' stop-color='#7db7ff'/>
        </linearGradient>
    </defs>
    <path d='M12.5 1.5l2.2 6 6.3.5-4.8 4.1 1.5 6.2-5.2-3.3-5.2 3.3 1.5-6.2-4.8-4.1 6.3-.5z' fill='url(#g)' stroke='#ffffff' stroke-width='1'/>
    <path d='M12.5 4.8l1.1 3.1 3.3.2-2.5 2.1.8 3.3-2.7-1.7-2.7 1.7.8-3.3-2.5-2.1 3.3-.2z' fill='#0f4e95'/>
</svg>
""".strip()
        payload = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        return f"data:image/svg+xml;base64,{payload}"


def build_operator_query_result(
    ctx: AppContext, op: Operator, *, bundle: DataBundle | None = None, include_assets: bool = True
) -> QueryResult:
    """基于已解析的 Operator 对象构建 QueryResult，不做名称搜索。"""
    if bundle is None:
        bundle = ctx.data_repository.get_bundle()
    last_phase = op.phases[-1]

    CLASSICON = get_table(bundle.tables, "classes_icons", source="local", default={})
    SP_TYPE_NAME = get_table(bundle.tables, "sp_type", source="local", default={})
    SKILL_TYPE_NAME = get_table(bundle.tables, "skill_type", source="local", default={})
    building_skills = build_building_skills(op, bundle.tables)

    return QueryResult(
        type="operator_profile",
        key=op.name,
        title=op.name,
        data={
            "op": op,
            "autochess": build_operator_autochess(bundle, op.id, ctx.cfg.ProjectRoot, include_assets=include_assets),
            "skin_url": "",
            "base_attr": build_base_attr(op),
            "trust_attr": build_trust_attr(op),
            "module_attr": build_module_attr(op),
            "op_range_html": None,
            "skill_range_html": {},
            **({
                "skill_icon_data": build_skill_icon_data(op, get_bundle_resource_root(bundle, ctx)),
                "building_skill_icon_data": build_building_skill_icon_data(building_skills, get_bundle_resource_root(bundle, ctx)),
                "template_bg_data": build_operator_template_bg_data(ctx.cfg.ProjectRoot),
                "template_bg_url": build_operator_template_bg_url(ctx.cfg.ProjectRoot),
                "template_font_url": build_operator_template_font_url(ctx.cfg.ProjectRoot),
                "class_icon_data": build_operator_class_icon_data(op, get_bundle_resource_root(bundle, ctx)),
                "potential_icon_data": build_potential_icon_data(),
            } if include_assets else {}),
            "classes_icons": CLASSICON,
            "sp_type_name": SP_TYPE_NAME,
            "skill_type_name": SKILL_TYPE_NAME,
            "talents_list": op.talents(),
            "building_skills": building_skills,
            "potential_list": build_potential_list(op, bundle.tables),
        },
    )


def search_operator_by_name(ctx: AppContext, name: str) -> QueryResult:

    search_sources = build_sources(ctx.data_repository.get_bundle(), source_key=["name"])
    search_results = search_source_spec(
        name,
        sources=search_sources
    )

    if not search_results:
        raise OperatorNotFoundError(f"未找到干员: {name}")
    elif len(search_results.matches) > 1:
        # 优先选精确匹配（matched_text == name 且 kind == "exact"）
        exact_matches = [
            m for m in search_results.matches
            if m.matched_text == name and m.kind == "exact"
        ]
        if len(exact_matches) == 1:
            # 多个候选中存在唯一精确匹配，使用它
            pass
        else:
            matched_names = [m.matched_text for m in search_results.matches if m.key == "name"]
            raise OperatorNotFoundError(f"未找到干员: {name}")
    
    op: Operator = search_results.by_key("name")[0].value
    return build_operator_query_result(ctx, op)
