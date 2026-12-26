# data/loader/bundle_loader.py
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

from src.app.config import Config
from src.data.models.bundle import DataBundle
from src.data.models.operator_catalog import build_catalog
from src.data.repository.bundle.autochess import build_autochess_entries
from src.data.repository.bundle.public_data import build_public_data
from src.data.repository.bundle.bundle_validation import GAMEDATA_TABLE_SPECS
from src.data.repository.bundle.bundle_validation import ResourceDataError
from src.data.models._operator_impl import OperatorImpl
from src.domain.models.enemy import Enemy
from src.domain.models.operator import Operator
from src.domain.models.skin import Skin
from src.domain.models.stage import Stage
from src.domain.models.token import Token
from src.helpers.bundle import build_range, get_table, html_tag_format, parse_template, remove_punctuation

log = logging.getLogger(__name__)

def _read_json(path: Path) -> Dict[str, Any]:
    """读不到/解析失败则返回 {}"""
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        log.exception("Failed to read json: %s", path)
        return {}


def _read_required_json(path: Path) -> Dict[str, Any]:
    """必需表必须可读、是合法 JSON 对象；失败时禁止发布空 Bundle。"""
    try:
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise ResourceDataError(f"读取必需游戏数据失败: {path}: {exc}") from exc
    if not isinstance(payload, dict) or not payload:
        raise ResourceDataError(f"必需游戏数据不是非空 JSON 对象: {path}")
    return payload
    # AI-REMOVED 2026-09-04:
    # Reason: apply_patch 定位到了 _read_json 的提前返回，导致原可选表读取代码被误放到本函数 return 之后。
    # Trigger: 新增必需表 fail-fast 读取逻辑后，静态检查发现以下代码不可达。
    # Evidence: _read_required_json 已在上一行无条件 return payload。
    # Replacement: 本文件 _read_json 的活动实现。
    # Risk: Low
    # Human Review: Required
    #
    # Original code:
    # try:
    #     with path.open("r", encoding="utf-8") as f:
    #         return json.load(f) or {}
    # except Exception:
    #     log.exception("Failed to read json: %s", path)
    #     return {}


def load_bundle_from_disk(
    cfg: Config,
    version: str | None = None,
    resource_root: Path | None = None,
    *,
    include_public_data: bool = False,
    fallback_assets: Path | None = None,
) -> DataBundle:
    if cfg.ResourcePath is None:
        raise ValueError("ResourcePath must be configured")
    if cfg.ProjectRoot is None:
        raise ValueError("ProjectRoot must be configured")

    resolved_resource_root = resource_root or cfg.ResourcePath
    game_root = resolved_resource_root / "gamedata"

    # 1) 读取表
    tables: Dict[str, Any] = {}
    tables["gamedata"] = {}
    for name, folder in GAMEDATA_TABLE_SPECS:
        tables["gamedata"][name] = _read_required_json(
            game_root / folder / f"{name}.json"
        )

    # 档案卡的龙门币晋升成本来自可选常量表。
    tables["gamedata"]["gamedata_const"] = _read_json(game_root / "excel" / "gamedata_const.json")

    tables["gamedata"]["char_patch_table"] = _read_json(game_root / "excel" / "char_patch_table.json")

    # 2) 添加本地表 ProjectRoot/data/local/*.json
    # 这些表用于存放项目本地的自定义数据
    local_tables_path = Path(cfg.ProjectRoot) / "data" / "local"
    tables["local"] = {}
    if local_tables_path.exists() and local_tables_path.is_dir():
        for file in local_tables_path.glob("*.json"):
            table_name = file.stem
            tables["local"][table_name] = _read_json(file) or {}

    # 3) 添加动态表
    tables["amiyabot"] = {}
    tables["amiyabot"]["limit"] = []
    tables["amiyabot"]["unavailable"] = []
    
    # 3) 构建
    tokens, token_name_to_id = _build_token(tables)
    operators, name_to_id, index_to_id = _build_operators(tables)
    skins, skin_name_to_id = _build_skin_index(operators)
    materials, material_name_to_id = _build_materials(tables)
    stages, stage_alias_to_ids = _build_stages(tables, game_root)
    enemies, enemy_alias_to_ids = _build_enemies(tables)
    (
        integrated_strategy_collectibles,
        integrated_strategy_collectible_alias_to_ids,
    ) = _build_integrated_strategy_collectibles(tables)
    (
        integrated_strategy_items,
        integrated_strategy_item_alias_to_ids,
    ) = _build_integrated_strategy_items(tables)

    autochess_entries, autochess_alias_to_ids = build_autochess_entries(tables)
    return DataBundle(
        version=version,
        resource_root=resolved_resource_root,
        operators=operators,
        tokens=tokens,
        operator_name_to_id=name_to_id,
        operator_index_to_id=index_to_id,
        token_name_to_id=token_name_to_id,
        materials=materials,
        material_name_to_id=material_name_to_id,
        stages=stages,
        stage_alias_to_ids=stage_alias_to_ids,
        enemies=enemies,
        enemy_alias_to_ids=enemy_alias_to_ids,
        skins=skins,
        skin_name_to_id=skin_name_to_id,
        integrated_strategy_collectibles=integrated_strategy_collectibles,
        integrated_strategy_collectible_alias_to_ids=integrated_strategy_collectible_alias_to_ids,
        integrated_strategy_items=integrated_strategy_items,
        integrated_strategy_item_alias_to_ids=integrated_strategy_item_alias_to_ids,
        tables=tables,
        autochess_entries=autochess_entries,
        autochess_alias_to_ids=autochess_alias_to_ids,
        # 离线恢复候选目录在发布时才会建立 assets 链接，建索引须使用同一份回退素材。
        operator_catalog=build_catalog(fallback_assets or resolved_resource_root / "assets", tables, operators),
        public_data=build_public_data(game_root, version) if include_public_data else None,
    )


def _build_integrated_strategy_collectibles(
    tables,
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, list[str]]]:
    """构建集成战略藏品数据及统一搜索索引。

    roguelike_topic_table 的 items 还包含招募券、希望、骰子等模式内物品；
    这里只收录游戏数据明确标记为 ``RELIC`` 的条目。
    """
    topic_table = get_table(
        tables,
        "roguelike_topic_table",
        source="gamedata",
        default={},
    )
    raw_topics = topic_table.get("topics") or {}
    raw_details = topic_table.get("details") or {}
    collectibles: Dict[str, Dict[str, Any]] = {}
    aliases: Dict[str, list[str]] = {}

    topics = sorted(
        raw_topics.items(),
        key=lambda pair: (
            int(pair[1].get("sort") or 0) if isinstance(pair[1], dict) else 0,
            str(pair[0]),
        ),
    )
    for raw_topic_id, raw_topic in topics:
        if not isinstance(raw_topic, dict):
            continue
        topic_id = str(raw_topic_id or "").strip()
        topic_name = str(raw_topic.get("name") or "").strip()
        detail = raw_details.get(topic_id) or {}
        raw_items = detail.get("items") or {}
        if not topic_id or not isinstance(raw_items, dict):
            continue

        for raw_item_id, raw in raw_items.items():
            if not isinstance(raw, dict) or raw.get("type") != "RELIC":
                continue
            item_id = str(raw.get("id") or raw_item_id or "").strip()
            name = str(raw.get("name") or "").strip()
            if not item_id or not name:
                continue

            collectible = {
                "id": item_id,
                "name": name,
                "description": html_tag_format(raw.get("description") or "")
                .replace("\\n", "\n")
                .strip(),
                "usage": html_tag_format(raw.get("usage") or "")
                .replace("\\n", "\n")
                .strip(),
                "obtain_approach": html_tag_format(raw.get("obtainApproach") or "")
                .replace("\\n", "\n")
                .strip(),
                "rarity": str(raw.get("rarity") or "").strip(),
                "icon_id": str(raw.get("iconId") or "").strip(),
                "can_sacrifice": bool(raw.get("canSacrifice")),
                "unlock_condition": html_tag_format(raw.get("unlockCondDesc") or "")
                .replace("\\n", "\n")
                .strip(),
                "topic_id": topic_id,
                "topic_name": topic_name,
                "raw": raw,
            }
            if item_id in collectibles:
                log.warning(
                    "Duplicate integrated strategy collectible id: id=%s topic=%s",
                    item_id,
                    topic_id,
                )
                continue
            collectibles[item_id] = collectible

            for alias in {
                item_id,
                item_id.lower(),
                item_id.upper(),
                name,
                remove_punctuation(name),
            }:
                normalized_alias = str(alias or "").strip()
                if not normalized_alias:
                    continue
                bucket = aliases.setdefault(normalized_alias, [])
                if item_id not in bucket:
                    bucket.append(item_id)

    return collectibles, aliases


_INTEGRATED_STRATEGY_ITEM_TYPE_NAMES = {
    "RELIC": "集成战略藏品",
    "CAPSULE": "剧目",
    "DICE_TYPE": "骰子",
    "TOTEM": "密文板",
    "FRAGMENT": "构想",
    "COPPER": "通宝",
    "SCRAP": "零件",
}

_COPPER_VARIANT_NAMES = {
    "a": "基础",
    "b": "锈色",
    "c": "存护",
    "d": "入幻",
    "e": "引光",
    "f": "巡游",
    "g": "相合",
    "h": "易变",
    "i": "易花",
    "j": "易厉",
    "k": "受引",
    "l": "特殊受引",
}


def _build_integrated_strategy_items(
    tables,
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, list[str]]]:
    """构建可查询的肉鸽藏品和主题机制道具，并合并数据层重复项。

    聚合规则：
    - 藏品、密文板、构想和零件按原始物品保留；
    - 普通/猩红剧目合为同一剧目的变体；
    - 同名骰子的常规/作战内记录合为变体，同时去掉场景重复记录；
    - 通宝按 itemIconGroupId 合并，同组只保留有效品相，去掉
      ``change_copper`` 镜像记录；``COPPER_BUFF`` 是通宝效果的内部镜像，
      不单独进入查询索引。
    """
    topic_table = get_table(
        tables,
        "roguelike_topic_table",
        source="gamedata",
        default={},
    )
    raw_topics = topic_table.get("topics") or {}
    raw_details = topic_table.get("details") or {}
    items: Dict[str, Dict[str, Any]] = {}
    aliases: Dict[str, list[str]] = {}

    topics = sorted(
        raw_topics.items(),
        key=lambda pair: (
            int(pair[1].get("sort") or 0)
            if isinstance(pair[1], dict)
            else 0,
            str(pair[0]),
        ),
    )
    for raw_topic_id, raw_topic in topics:
        if not isinstance(raw_topic, dict):
            continue
        topic_id = str(raw_topic_id or "").strip()
        topic_name = str(raw_topic.get("name") or "").strip()
        detail = raw_details.get(topic_id) or {}
        raw_items = detail.get("items") or {}
        if not topic_id or not isinstance(raw_items, dict):
            continue

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for raw_item_id, raw in raw_items.items():
            if not isinstance(raw, dict):
                continue
            game_type = str(raw.get("type") or "").strip()
            if game_type not in _INTEGRATED_STRATEGY_ITEM_TYPE_NAMES:
                continue
            item_id = str(raw.get("id") or raw_item_id or "").strip()
            name = str(raw.get("name") or "").strip()
            if not item_id or not name:
                continue
            if item_id == raw.get("id") and name == raw.get("name"):
                normalized = raw
            else:
                normalized = dict(raw)
                normalized["id"] = item_id
                normalized["name"] = name
            group_key = _integrated_strategy_group_key(game_type, normalized)
            grouped.setdefault((game_type, group_key), []).append(normalized)

        for (game_type, group_id), raw_group in grouped.items():
            item = _build_integrated_strategy_item_record(
                raw_group,
                game_type=game_type,
                group_id=group_id,
                topic_id=topic_id,
                topic_name=topic_name,
            )
            item_id = str(item.get("id") or "")
            if not item_id:
                continue
            if item_id in items:
                log.warning(
                    "Duplicate integrated strategy item id: id=%s topic=%s",
                    item_id,
                    topic_id,
                )
                continue
            items[item_id] = item
            for alias in _integrated_strategy_item_aliases(item, raw_group):
                bucket = aliases.setdefault(alias, [])
                if item_id not in bucket:
                    bucket.append(item_id)

    return items, aliases


def _integrated_strategy_group_key(
    game_type: str,
    raw: Dict[str, Any],
) -> str:
    item_id = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()
    if game_type == "CAPSULE":
        return name.removeprefix("猩红")
    if game_type == "DICE_TYPE":
        return name
    if game_type == "COPPER":
        return str(raw.get("itemIconGroupId") or item_id).strip()
    return item_id


def _build_integrated_strategy_item_record(
    raw_group: list[dict[str, Any]],
    *,
    game_type: str,
    group_id: str,
    topic_id: str,
    topic_name: str,
) -> Dict[str, Any]:
    ordered = sorted(
        raw_group,
        key=lambda raw: _item_variant_sort_key(game_type, raw),
    )
    representative = ordered[0]
    variants = _build_item_variants(game_type, ordered)
    name = str(representative.get("name") or "").strip()
    if game_type == "CAPSULE":
        name = name.removeprefix("猩红")

    return {
        "id": str(representative.get("id") or "").strip(),
        "name": name,
        "description": _clean_rogue_item_text(
            representative.get("description")
        ),
        "usage": _clean_rogue_item_text(representative.get("usage")),
        "obtain_approach": _clean_rogue_item_text(
            representative.get("obtainApproach")
        ),
        "rarity": str(representative.get("rarity") or "").strip(),
        "icon_id": str(representative.get("iconId") or "").strip(),
        "can_sacrifice": bool(representative.get("canSacrifice")),
        "unlock_condition": _clean_rogue_item_text(
            representative.get("unlockCondDesc")
        ),
        "topic_id": topic_id,
        "topic_name": topic_name,
        "game_type": game_type,
        "display_type": _INTEGRATED_STRATEGY_ITEM_TYPE_NAMES[game_type],
        "sub_type": str(representative.get("subType") or "").strip(),
        "sub_type_name": _integrated_strategy_sub_type_name(
            game_type,
            representative,
        ),
        "group_id": group_id,
        "variant_count": len(variants),
        "variants": variants,
        "raw": representative,
    }


def _item_variant_sort_key(
    game_type: str,
    raw: dict[str, Any],
) -> tuple[int, str]:
    item_id = str(raw.get("id") or "")
    sub_type = str(raw.get("subType") or "")
    if game_type == "CAPSULE":
        return (1 if sub_type == "RED_CAPSULE" else 0, item_id)
    if game_type == "DICE_TYPE":
        return (1 if "_battle" in item_id else 0, item_id)
    if game_type == "COPPER":
        is_change_copy = 1 if "change_copper" in item_id else 0
        suffix = item_id.rsplit("_", 1)[-1]
        suffix_order = (
            list(_COPPER_VARIANT_NAMES).index(suffix)
            if suffix in _COPPER_VARIANT_NAMES
            else 99
        )
        return (is_change_copy * 100 + suffix_order, item_id)
    return (0, item_id)


def _build_item_variants(
    game_type: str,
    ordered: list[dict[str, Any]],
) -> list[Dict[str, Any]]:
    variants: list[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in ordered:
        item_id = str(raw.get("id") or "").strip()
        usage = _clean_rogue_item_text(raw.get("usage"))
        if game_type == "COPPER" and "change_copper" in item_id:
            continue
        variant_name = _item_variant_name(game_type, raw)
        dedupe_key = (variant_name, usage)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        variants.append(
            {
                "id": item_id,
                "name": str(raw.get("name") or "").strip(),
                "variant_name": variant_name,
                "usage": usage,
                "variant_effect": _item_variant_effect(
                    game_type,
                    usage,
                    base_usage=_clean_rogue_item_text(ordered[0].get("usage")),
                    variant_name=variant_name,
                ),
                "icon_id": str(raw.get("iconId") or "").strip(),
            }
        )
    return variants


def _item_variant_effect(
    game_type: str,
    usage: str,
    *,
    base_usage: str,
    variant_name: str,
) -> str:
    """返回适合品相表展示的变体增量效果。"""
    if game_type != "COPPER":
        return usage
    if usage == base_usage:
        return "无额外品相效果"
    base_prefix = f"{base_usage}\n" if base_usage else ""
    if base_prefix and usage.startswith(base_prefix):
        effect = usage[len(base_prefix) :].strip()
        label_prefix = f"{variant_name}："
        return effect.removeprefix(label_prefix).strip()
    return usage


def _item_variant_name(game_type: str, raw: dict[str, Any]) -> str:
    item_id = str(raw.get("id") or "")
    if game_type == "CAPSULE":
        return (
            "猩红"
            if str(raw.get("subType") or "") == "RED_CAPSULE"
            else "普通"
        )
    if game_type == "DICE_TYPE":
        return "作战内" if "_battle" in item_id else "常规"
    if game_type == "COPPER":
        return _COPPER_VARIANT_NAMES.get(item_id.rsplit("_", 1)[-1], "特殊")
    return "默认"


def _integrated_strategy_sub_type_name(
    game_type: str,
    raw: dict[str, Any],
) -> str:
    item_id = str(raw.get("id") or "")
    if game_type == "TOTEM":
        return {
            "TOTEM_UPPER": "上半板",
            "TOTEM_LOWER": "下半板",
        }.get(str(raw.get("subType") or ""), "")
    if game_type == "FRAGMENT":
        if "_fragment_D_" in item_id:
            return "遗愿"
        if "_fragment_F_" in item_id:
            return "灵感"
        if "_fragment_I_" in item_id:
            return "构想"
    if game_type == "COPPER":
        name = str(raw.get("name") or "").strip()
        if name.startswith("花-"):
            return "花钱"
        if name.startswith("厉-"):
            return "厉钱"
        if name.startswith("衡-") or name == "大炎通宝":
            return "衡钱"
    if game_type == "SCRAP":
        if "_scrap_G_" in item_id:
            return "自然物"
        if "_scrap_M_" in item_id:
            return "加工品"
        if "_scrap_P_" in item_id:
            return "概念体"
    return ""


def _integrated_strategy_item_aliases(
    item: Dict[str, Any],
    raw_group: list[dict[str, Any]],
) -> set[str]:
    aliases = {
        str(item.get("id") or "").strip(),
        str(item.get("name") or "").strip(),
        remove_punctuation(str(item.get("name") or "")),
        str(item.get("sub_type_name") or "").strip(),
    }
    for raw in raw_group:
        item_id = str(raw.get("id") or "").strip()
        name = str(raw.get("name") or "").strip()
        aliases.update(
            {
                item_id,
                item_id.lower(),
                item_id.upper(),
                name,
                remove_punctuation(name),
            }
        )
    return {alias for alias in aliases if alias}


def _clean_rogue_item_text(value: Any) -> str:
    return html_tag_format(value or "").replace("\\n", "\n").strip()


_ENEMY_ATTRIBUTE_PATHS = {
    "max_hp": ("attributes", "maxHp"),
    "attack": ("attributes", "atk"),
    "defense": ("attributes", "def"),
    "magic_resistance": ("attributes", "magicResistance"),
    "move_speed": ("attributes", "moveSpeed"),
    "attack_speed": ("attributes", "attackSpeed"),
    "attack_interval": ("attributes", "baseAttackTime"),
    "hp_recovery_per_sec": ("attributes", "hpRecoveryPerSec"),
    "mass_level": ("attributes", "massLevel"),
    "range_radius": ("rangeRadius",),
    "life_point_reduce": ("lifePointReduce",),
    "apply_way": ("applyWay",),
    "motion": ("motion",),
}
_ENEMY_IMMUNITY_PATHS = {
    "stun": ("attributes", "stunImmune"),
    "silence": ("attributes", "silenceImmune"),
    "sleep": ("attributes", "sleepImmune"),
    "frozen": ("attributes", "frozenImmune"),
    "levitate": ("attributes", "levitateImmune"),
    "disarmed_combat": ("attributes", "disarmedCombatImmune"),
    "feared": ("attributes", "fearedImmune"),
    "palsy": ("attributes", "palsyImmune"),
    "attract": ("attributes", "attractImmune"),
}


def _enemy_database_map(tables) -> dict[str, list[dict[str, Any]]]:
    raw = get_table(tables, "enemy_database", source="gamedata", default={})
    entries = raw.get("enemies") or []
    result: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        enemy_id = str(entry.get("Key") or entry.get("key") or "").strip()
        values = entry.get("Value") if "Value" in entry else entry.get("value")
        if enemy_id and isinstance(values, list):
            result[enemy_id] = [item for item in values if isinstance(item, dict)]
    return result


def _enemy_wrapper(enemy_data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    value: Any = enemy_data
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value if isinstance(value, dict) else None


def _build_enemy_attributes(raw_levels: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """解析 enemy_database 的 m_defined 继承语义并返回等级属性和种族标签。"""
    carried: dict[str, Any] = {}
    carried_immunities: dict[str, bool] = {}
    carried_races: list[str] = []
    collected_races: list[str] = []
    levels: list[dict[str, Any]] = []

    def level_number(item: dict[str, Any]) -> int:
        try:
            return int(item.get("level") or 0)
        except (TypeError, ValueError):
            return 0

    for raw_level in sorted(raw_levels, key=level_number):
        enemy_data = raw_level.get("enemyData") or {}
        if not isinstance(enemy_data, dict):
            continue

        current: dict[str, Any] = {"level": level_number(raw_level)}
        for public_key, path in _ENEMY_ATTRIBUTE_PATHS.items():
            wrapper = _enemy_wrapper(enemy_data, path)
            if wrapper is not None and wrapper.get("m_defined") is True:
                carried[public_key] = wrapper.get("m_value")
            current[public_key] = carried.get(public_key)

        immunities: dict[str, bool] = {}
        for public_key, path in _ENEMY_IMMUNITY_PATHS.items():
            wrapper = _enemy_wrapper(enemy_data, path)
            if wrapper is not None and wrapper.get("m_defined") is True:
                carried_immunities[public_key] = bool(wrapper.get("m_value"))
            immunities[public_key] = carried_immunities.get(public_key, False)
        current["immunities"] = immunities

        race_wrapper = _enemy_wrapper(enemy_data, ("enemyTags",))
        if race_wrapper is not None and race_wrapper.get("m_defined") is True:
            value = race_wrapper.get("m_value")
            carried_races = [str(item).strip() for item in (value or []) if str(item).strip()]
        for race_id in carried_races:
            if race_id not in collected_races:
                collected_races.append(race_id)

        levels.append(current)

    return levels, collected_races


def _enemy_aliases(enemy: Enemy) -> list[str]:
    values = {
        enemy.id,
        enemy.id.lower(),
        enemy.id.upper(),
        enemy.name,
        enemy.name.lower(),
        enemy.name.upper(),
        remove_punctuation(enemy.name),
    }
    if enemy.index and enemy.index != "-":
        values.update({enemy.index, enemy.index.lower(), enemy.index.upper()})
    return sorted(item.strip() for item in values if item and item.strip())


def _build_enemies(tables) -> tuple[dict[str, Enemy], dict[str, list[str]]]:
    handbook_table = get_table(tables, "enemy_handbook_table", source="gamedata", default={})
    handbook = handbook_table.get("enemyData") or {}
    race_table = handbook_table.get("raceData") or {}
    database = _enemy_database_map(tables)
    enemies: dict[str, Enemy] = {}

    for raw_id, raw in handbook.items():
        if not isinstance(raw, dict):
            continue
        enemy_id = str(raw.get("enemyId") or raw_id or "").strip()
        name = str(raw.get("name") or "").strip()
        if not enemy_id or not name or name == "-":
            continue

        attributes, race_ids = _build_enemy_attributes(database.get(enemy_id) or [])
        races: list[dict[str, str]] = []
        for race_id in race_ids:
            race = race_table.get(race_id) or {}
            races.append(
                {
                    "id": race_id,
                    "name": str(race.get("raceName") or race_id).strip(),
                }
            )

        abilities: list[dict[str, str]] = []
        for ability in raw.get("abilityList") or []:
            if not isinstance(ability, dict):
                continue
            raw_text = str(ability.get("text") or "").strip()
            if not raw_text:
                continue
            abilities.append(
                {
                    "text": html_tag_format(raw_text).replace("\\n", "\n").strip(),
                    "raw_text": raw_text,
                    "text_format": str(ability.get("textFormat") or "NORMAL").strip(),
                }
            )

        enemies[enemy_id] = Enemy(
            id=enemy_id,
            index=str(raw.get("enemyIndex") or "").strip(),
            name=name,
            enemy_level=str(raw.get("enemyLevel") or "NORMAL").strip(),
            description=html_tag_format(raw.get("description") or "").replace("\\n", "\n").strip(),
            attack_type=str(raw.get("attackType") or "").strip(),
            damage_types=[str(item).strip() for item in (raw.get("damageType") or []) if str(item).strip()],
            races=races,
            abilities=abilities,
            attributes=attributes,
            linked_enemy_ids=[str(item).strip() for item in (raw.get("linkEnemies") or []) if str(item).strip()],
            sort_id=int(raw.get("sortId") or 0),
            hide_in_handbook=bool(raw.get("hideInHandbook")),
            hide_in_stage=bool(raw.get("hideInStage")),
            raw=raw,
        )

    aliases: dict[str, list[str]] = {}
    for enemy in sorted(enemies.values(), key=lambda item: (item.sort_id, item.id)):
        if enemy.hide_in_handbook:
            continue
        for alias in _enemy_aliases(enemy):
            bucket = aliases.setdefault(alias, [])
            if enemy.id not in bucket:
                bucket.append(enemy.id)

    return enemies, aliases


_STAGE_TYPE_NAMES = {
    "MAIN": "主线",
    "SUB": "支线",
    "SPECIAL_STORY": "剧情",
    "DAILY": "日常",
    "ACTIVITY": "活动",
    "CAMPAIGN": "剿灭",
    "CLIMB_TOWER": "保全派驻",
}
_STAGE_DIFFICULTY_NAMES = {
    "NORMAL": "普通",
    "FOUR_STAR": "突袭",
}


def _stage_level_path(game_root, level_id: Any) -> str | None:
    raw = str(level_id or "").strip().replace("\\", "/").strip("/")
    if not raw:
        return None
    if raw.lower().startswith("levels/"):
        raw = raw[7:]
    relative = Path(raw.lower())
    if relative.suffix != ".json":
        relative = relative.with_suffix(".json")
    candidate = game_root / "levels" / relative
    try:
        if candidate.resolve().is_relative_to((game_root / "levels").resolve()) and candidate.is_file():
            return str(Path("levels") / relative)
    except OSError:
        return None
    return None


def _stage_aliases(stage: Stage) -> list[str]:
    difficulty_name = _STAGE_DIFFICULTY_NAMES.get(stage.difficulty, stage.difficulty)
    values = {
        stage.id,
        stage.code,
        stage.code.upper(),
        stage.code.lower(),
        stage.name,
        remove_punctuation(stage.name),
    }
    if difficulty_name:
        values.update(
            {
                f"{stage.code} {difficulty_name}",
                f"{stage.name} {difficulty_name}",
                f"{stage.code}{difficulty_name}",
                f"{stage.name}{difficulty_name}",
            }
        )
    return [item.strip() for item in values if item and item.strip()]


def _build_stages(tables, game_root) -> tuple[dict[str, Stage], dict[str, list[str]]]:
    stage_table = get_table(tables, "stage_table", source="gamedata", default={})
    raw_stages = stage_table.get("stages") or {}
    stages: dict[str, Stage] = {}
    aliases: dict[str, list[str]] = {}

    for stage_id, raw in raw_stages.items():
        if not isinstance(raw, dict):
            continue
        normalized_id = str(stage_id or "").strip()
        name = str(raw.get("name") or "").strip()
        if not normalized_id or not name:
            continue

        stage = Stage(
            id=normalized_id,
            code=str(raw.get("code") or "").strip(),
            name=name,
            stage_type=str(raw.get("stageType") or "").strip(),
            difficulty=str(raw.get("difficulty") or "").strip(),
            level_id=str(raw.get("levelId") or "").strip(),
            level_path=_stage_level_path(game_root, raw.get("levelId")),
            zone_id=str(raw.get("zoneId") or "").strip(),
            description=html_tag_format(raw.get("description") or "").replace("\\n", "\n").strip(),
            danger_level=str(raw.get("dangerLevel") or "").strip(),
            ap_cost=int(raw.get("apCost") or 0),
            drop_info=raw.get("stageDropInfo") if isinstance(raw.get("stageDropInfo"), dict) else {},
            raw=raw,
        )
        stages[stage.id] = stage

        for alias in _stage_aliases(stage):
            bucket = aliases.setdefault(alias, [])
            if stage.id not in bucket:
                bucket.append(stage.id)

    return stages, aliases


def _material_rarity(value: Any) -> int | None:
    raw = str(value or "").strip()
    if raw.startswith("TIER_"):
        try:
            return int(raw.rsplit("_", 1)[-1])
        except ValueError:
            return None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _build_materials(tables) -> tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """从本地解包构建材料详情、加工配方和官方关卡掉落信息。

    这里不访问一图流：
    - 材料基础资料来自 item_table；
    - 加工/制造配方来自 building_data；
    - 关卡名称来自 stage_table；
    - recommend 保留为空，未来可由独立的效率数据源填充。
    """
    item_table = get_table(tables, "item_table", source="gamedata", default={})
    raw_items = item_table.get("items") or {}
    stage_table = get_table(tables, "stage_table", source="gamedata", default={})
    stages = stage_table.get("stages") or {}
    building_data = get_table(tables, "building_data", source="gamedata", default={})

    # 保留所有非潜能信物物品，供配方树解析；搜索索引稍后只收录材料分类。
    materials: Dict[str, Dict[str, Any]] = {}
    material_name_to_id: Dict[str, str] = {}
    for item_id, raw in raw_items.items():
        if not isinstance(raw, dict) or str(item_id).startswith("p_char"):
            continue

        normalized_id = str(item_id)
        name = str(raw.get("name") or "").strip()
        if not name:
            continue

        record = {
            "id": normalized_id,
            "name": name,
            "description": html_tag_format(raw.get("description") or "").strip(),
            "usage": html_tag_format(raw.get("usage") or "").strip(),
            "rarity": _material_rarity(raw.get("rarity")),
            "icon_id": str(raw.get("iconId") or "").strip(),
            "item_type": str(raw.get("itemType") or "").strip(),
            "classify_type": str(raw.get("classifyType") or "").strip(),
            "recipe": [],
            "source": {"main": [], "act": []},
            "recommend": [],
            "recommend_source": "unavailable",
        }
        materials[normalized_id] = record

        # 材料类型以解包的 classifyType 为准，避免统一搜索混入礼包、抽卡券等物品。
        if record["classify_type"] == "MATERIAL":
            material_name_to_id[name] = normalized_id

    # target item_id -> 原料列表。使用公式表直接建索引，避免依赖 item 内可能变化的 formulaId。
    recipes_by_target: Dict[str, list[dict[str, Any]]] = {}
    for process, table_name in (
        ("WORKSHOP", "workshopFormulas"),
        ("MANUFACTURE", "manufactFormulas"),
    ):
        formulas = building_data.get(table_name) or {}
        for formula in formulas.values() if isinstance(formulas, dict) else formulas:
            if not isinstance(formula, dict):
                continue
            target_id = str(formula.get("itemId") or "").strip()
            if not target_id or target_id not in materials:
                continue
            for cost in formula.get("costs") or []:
                if not isinstance(cost, dict):
                    continue
                ingredient_id = str(cost.get("id") or "").strip()
                if not ingredient_id or ingredient_id not in materials:
                    continue
                recipes_by_target.setdefault(target_id, []).append(
                    {
                        "material_id": ingredient_id,
                        "count": int(cost.get("count", 0) or 0),
                        "process": process,
                    }
                )

    def build_recipe(material_id: str, stack: set[str]) -> list[dict[str, Any]]:
        if material_id in stack:
            return []

        result: list[dict[str, Any]] = []
        next_stack = stack | {material_id}
        for ingredient in recipes_by_target.get(material_id, []):
            ingredient_id = ingredient["material_id"]
            item = materials.get(ingredient_id) or {}
            result.append(
                {
                    "material_id": ingredient_id,
                    "name": item.get("name", ingredient_id),
                    "icon_id": item.get("icon_id", ""),
                    "count": ingredient["count"],
                    "process": ingredient["process"],
                    "children": build_recipe(ingredient_id, next_stack),
                }
            )
        return result

    for material_id, record in materials.items():
        record["recipe"] = build_recipe(material_id, set())

        raw_item = raw_items.get(material_id) or {}
        for drop in raw_item.get("stageDropList") or []:
            if not isinstance(drop, dict):
                continue
            stage_id = str(drop.get("stageId") or "").strip()
            if not stage_id:
                continue
            stage = stages.get(stage_id) or {}
            stage_type = str(stage.get("stageType") or "").strip()
            entry = {
                "stage_id": stage_id,
                "code": str(stage.get("code") or stage_id).strip(),
                "name": str(stage.get("name") or stage_id).strip(),
                "stage_type": stage_type,
                "rate": str(drop.get("occPer") or "").strip(),
            }
            bucket = "main" if stage_type == "MAIN" or stage_id.startswith("main_") else "act"
            record["source"][bucket].append(entry)

    return materials, material_name_to_id


def _build_token(tables):
    
    character_table: Dict[str, dict] = tables.get("gamedata", {}).get("character_table") or {}
    range_table: Dict[str, Any] = tables.get("gamedata", {}).get("range_table") or {}
    skill_table: Dict[str, Any] = tables.get("gamedata", {}).get("skill_table") or {}

    tokens: Dict[str, Token] = {}
    token_classes = get_table(tables, "token_classes", source="local", default={})
    types = get_table(tables, "types", source="local", default={})
    sp_type_table = get_table(tables, "sp_type", source="local", default={})
    skill_type_table = get_table(tables, "skill_type", source="local", default={})

    for code, data in character_table.items():
        if not isinstance(data, dict):
            continue
        if str(code).startswith("token_") or data.get("profession") == "TOKEN":
            phases = data.get("phases") or []
            attrs: List[Dict[str, Any]] = []
            for evolve, ph in enumerate(phases):
                rid = ph.get("rangeId")
                grids = (range_table.get(rid) or {}).get("grids")
                range_map = build_range(grids) if grids else "无范围"
                attrs.append(
                    {"evolve": evolve, "range": range_map, "attr": ph.get("attributesKeyFrames")}
                )

            # 天赋：取每个天赋的最终候选，解析 blackboard 模板
            talents: List[Dict[str, Any]] = []
            for item in data.get("talents") or []:
                candidates = item.get("candidates") or []
                if not candidates:
                    continue
                last = candidates[-1]
                name = str(last.get("name") or "").strip()
                if not name:
                    continue
                raw_desc = last.get("description") or ""
                desc = parse_template(last.get("blackboard") or [], raw_desc) if raw_desc else ""
                desc = html_tag_format(desc).replace("\\n", "\n").strip()
                talents.append({"name": name, "description": desc})

            # 技能：取每个技能的最高等级，解析语义字段
            skills: List[Dict[str, Any]] = []
            for sk in data.get("skills") or []:
                sid = sk.get("skillId")
                if not sid:
                    continue
                detail = skill_table.get(sid) or {}
                levels = detail.get("levels") or []
                if not levels:
                    continue
                last = levels[-1]
                spd = last.get("spData") or {}
                raw_sp_type = str(spd.get("spType") or "")
                raw_skill_type = str(last.get("skillType") or "")
                raw_desc = last.get("description") or ""
                desc = parse_template(last.get("blackboard") or [], raw_desc) if raw_desc else ""
                desc = html_tag_format(desc).replace("\\n", "\n").strip()

                # 技能范围：优先技能自身 rangeId，否则回退召唤物基础攻击范围
                skill_range = ""
                rid = last.get("rangeId")
                if rid and rid in range_table:
                    grids = (range_table.get(rid) or {}).get("grids")
                    if grids:
                        skill_range = build_range(grids)
                if not skill_range and attrs:
                    skill_range = attrs[0].get("range") or ""

                skills.append(
                    {
                        "name": str(last.get("name") or "").strip(),
                        "icon": str(detail.get("iconId") or sid),
                        "sp_type": raw_sp_type,
                        "sp_type_name": sp_type_table.get(raw_sp_type, raw_sp_type),
                        "skill_type": raw_skill_type,
                        "skill_type_name": skill_type_table.get(raw_skill_type, raw_skill_type),
                        "init_sp": int(spd.get("initSp") or 0),
                        "sp_cost": int(spd.get("spCost") or 0),
                        "duration": float(last.get("duration") or 0.0),
                        "description": desc,
                        "range": skill_range,
                    }
                )

            tokens[code] = Token(
                id=code,
                name=data.get("name", ""),
                en_name=data.get("appellation", ""),
                description=html_tag_format(data.get("description") or ""),
                classes=token_classes.get(data.get("profession"), "未知"),
                type=types.get(data.get("position"), "未知"),
                attr=attrs,
                talents=talents,
                skills=skills,
            )

    # 召唤物名称索引：中文名/英文名 -> token_id（与 operator_name_to_id 同模式）
    name_to_id: Dict[str, str] = {}
    for code, token in tokens.items():
        if token.name:
            name_to_id[token.name] = code
        if token.en_name and token.en_name != token.name:
            name_to_id[token.en_name] = code

    return tokens, name_to_id

def _recruit_operator_names(tables) -> set[str]:
    """从 gacha_table.recruitDetail 解析当前版本可公开招募的干员名称。"""
    import re

    detail = str((tables.get("gamedata", {}).get("gacha_table") or {}).get("recruitDetail") or "")
    # 去除明日方舟文本标签，并兼容数据中的字面量 \\n。
    detail = re.sub(r"<[^>]*>", "", detail).replace("\\n", "\n")
    names: set[str] = set()
    for match in re.finditer(r"★+\s*\n([^\r\n]*)", detail):
        for name in match.group(1).split("/"):
            normalized = name.strip().strip("\\r")
            if normalized:
                names.add(normalized)
    return names


def _build_operators(tables) -> tuple[Dict[str, Operator], Dict[str, str], Dict[str, str]]:
    character_table: Dict[str, dict] = tables.get("gamedata", {}).get("character_table") or {}
    recruit_names = _recruit_operator_names(tables)

    operators: Dict[str, Operator] = {}
    name_to_id: Dict[str, str] = {}
    index_to_id: Dict[str, str] = {}

    # 干员 id 全集，供皮肤异格归属修正判断修正目标是否存在
    known_operator_ids = {str(op_id) for op_id in character_table if str(op_id).startswith("char_")}

    for op_id, data in character_table.items():
        if not isinstance(data, dict):
            continue
        if not str(op_id).startswith("char_"):
            continue

        op = OperatorImpl(
            op_id,
            data,
            tables=tables,
            is_recruit=(data.get("name") or "").strip() in recruit_names,
            known_operator_ids=known_operator_ids,
        )
        operators[op_id] = op

        if getattr(op, "name", ""):
            name_to_id[op.name] = op_id
        if getattr(op, "en_name", ""):
            name_to_id[op.en_name] = op_id
        if getattr(op, "index_name", ""):
            index_to_id[op.index_name] = op_id

    return operators, name_to_id, index_to_id


def _build_skin_index(operators: Dict[str, Operator]) -> tuple[Dict[str, Skin], Dict[str, str]]:
    """汇总各干员的皮肤，构建 skin_id -> Skin 字典与 皮肤名 -> skin_id 搜索索引。

    只收录具名皮肤进搜索索引：精英化立绘名字为 初始/精英一/精英二 这类通用词，
    不可能作为检索词，且收录会与干员名 source 产生噪音。
    皮肤名在解包数据中零重名（2026-08 数据验证：488 个具名皮肤无重复）。
    """
    skins: Dict[str, Skin] = {}
    name_to_id: Dict[str, str] = {}
    for op in operators.values():
        for skin in op.skins():
            skins[skin.skin_id] = skin
            if not skin.is_evolve and skin.name:
                name_to_id[skin.name] = skin.skin_id
    return skins, name_to_id
