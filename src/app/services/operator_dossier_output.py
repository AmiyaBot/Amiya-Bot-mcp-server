"""把 MCP 干员资料与同一版游戏素材组装为罗德岛档案模板上下文。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from markupsafe import Markup

from src.app.context import AppContext, get_bundle_resource_root
from src.app.services.operator_card_assets import (
    _build_png_data_uri,
    _build_skin_portrait_data_uri,
    _build_skill_icon_data_uri,
    _build_token_avatar_data_uri,
)
from src.app.services.operator_material_output import build_operator_material_payload
from src.app.services.operator_module_output import build_operator_module_payload
from src.app.services.operator_output import build_skin_payload
from src.data.models.bundle import DataBundle
from src.domain.models.operator import Operator
from src.domain.services.operator_material import (
    EVOLVE_PHASE_NAMES,
    GOLD_ITEM_ID,
    build_item_lookup,
    build_material_icon_data,
    build_operator_material_query_result,
)
from src.domain.services.operator_module import build_operator_module_query_result
from src.domain.types import QueryResult
from src.helpers.bundle import get_table, html_tag_format


def _image(src: str | None, width: int, alt: str = "", *, css: str = "ic") -> str:
    if not src:
        return ""
    return Markup('<img class="{}" src="{}" alt="{}" width="{}">').format(css, src, alt, width)


def _build_devices(
    op: Operator, token_entries: list[dict], bundle: DataBundle, resource_root: Path,
) -> list[dict]:
    owner_icons = {skill.name: skill.icon for skill in op.skills or []}
    devices = []
    for entry in token_entries:
        token_id = entry["id"]
        token = bundle.tokens[token_id]
        attack_range = entry["攻击范围"]
        skills = []
        seen = set()
        for skill in token.skills or []:
            name = skill.get("name") or ""
            description = skill.get("description") or ""
            skill_range = skill.get("range") or ""
            sp_cost = skill.get("sp_cost") or 0
            init_sp = skill.get("init_sp") or 0
            duration = skill.get("duration") or 0
            if not name or not (
                description or sp_cost or init_sp or duration > 0
                or ("■" in skill_range and skill_range != attack_range)
            ):
                continue
            tags = [
                str(tag) for tag in (skill.get("sp_type_name"), skill.get("skill_type_name"))
                if tag and not str(tag).isdecimal()
            ]
            if sp_cost or init_sp:
                tags.append(f"技力 {init_sp}/{sp_cost}")
            if duration > 0:
                tags.append(f"持续 {duration:g} 秒")
            trigger = " · ".join(dict.fromkeys(tags))
            effect = (name, description, trigger, skill_range)
            if effect in seen:
                continue
            seen.add(effect)
            icon = _build_skill_icon_data_uri(resource_root, skill.get("icon") or "")
            if icon is None:
                icon = _build_skill_icon_data_uri(resource_root, owner_icons.get(name) or "")
            skills.append(
                {
                    "name": name,
                    "description": description,
                    "trigger": trigger,
                    # 直接复用 Bundle 中的范围文本，保留边缘占位格。
                    "range": skill_range,
                    "icon": _image(icon, 48),
                }
            )
        devices.append(
            {
                "name": entry["名称"],
                "english_name": entry["英文名"],
                "kind": entry["位置"],
                "description": entry["描述"],
                "stats": entry["属性"],
                "range": attack_range,
                "talents": entry["天赋"],
                "skills": skills,
                "icon": _image(_build_token_avatar_data_uri(resource_root, token_id, bundle.tables), 84),
            }
        )
    return devices


def _build_skins(op: Operator, tables: dict, resource_root: Path) -> tuple[list[dict], str]:
    skin_table = get_table(tables, "skin_table", default={}) or {}
    raw_skins = skin_table.get("charSkins") or {}
    evolve = (skin_table.get("buildinEvolveMap") or {}).get(op.id) or {}
    phase_labels = {f"stage{rank}": f"精英阶段{rank}" for rank in range(3)}
    portraits = {}
    skins = []
    for skin in build_skin_payload(op):
        skin_id = skin["id"]
        raw_skin = raw_skins.get(skin_id) or {}
        if raw_skin.get("tmplId") not in (None, op.id):
            continue
        name = phase_labels.get(skin["立绘键"], skin["名称"])
        if not name:
            continue
        portrait = _build_skin_portrait_data_uri(resource_root, skin_id)
        if portrait:
            portraits[skin_id] = portrait
        source = skin.get("获取方式") or {
            "stage0": "初始解锁", "stage1": "晋升解锁", "stage2": "晋升解锁"
        }.get(skin["立绘键"])
        fields = [
            ("系列", skin.get("系列")),
            ("画师", skin.get("画师")),
            ("获取方式", source),
            ("用途", skin.get("用途")),
        ]
        skins.append(
            {
                "名称": name,
                "立绘": portrait or "",
                "属性": [(label, html_tag_format(value).strip()) for label, value in fields if value],
                "简介": html_tag_format(
                    skin.get("台词") or (raw_skin.get("displaySkin") or {}).get("content")
                ).strip(),
                "描述": html_tag_format(skin.get("描述")).strip(),
            }
        )
    portrait = next(
        (portraits[evolve[phase]] for phase in ("2", "1", "0") if evolve.get(phase) in portraits),
        "",
    )
    # 游戏数据中部分原始干员没有内置立绘映射，按皮肤条目回退。
    return skins, portrait or next(iter(portraits.values()), "")


def _build_training(op: Operator, materials: dict, tables: dict) -> tuple[list, list, dict | None]:
    promotion = {group["阶段"]: group["材料"] for group in materials.get("精英化材料", [])}
    constants = get_table(tables, "gamedata_const", default={}) or {}
    gold_costs = constants.get("evolveGoldCost") or []
    rarity_costs = gold_costs[op.rarity - 1] if 0 < op.rarity <= len(gold_costs) else []
    gold = build_item_lookup(tables)(GOLD_ITEM_ID)
    promotion_rows = []
    for phase in op.phases[1:]:
        stage = phase.phase_index
        items = list(promotion.get(EVOLVE_PHASE_NAMES.get(stage), []))
        if gold and stage <= len(rarity_costs) and not any(x.get("图标") == gold["图标"] for x in items):
            if amount := rarity_costs[stage - 1]:
                items.insert(0, {**gold, "数量": amount})
        if items:
            promotion_rows.append((stage, items))

    char_table = get_table(tables, "character_table", default={}) or {}
    upgrades = (char_table.get(op.id) or {}).get("allSkillLvlup") or []
    phases = {
        level: (row.get("unlockCond") or {}).get("phase")
        for level, row in enumerate(upgrades, start=2)
    }
    groups: dict[str, list] = {}
    for row in (materials.get("技能升级材料") or {}).get("通用升级", []):
        level = row["等级"]
        phase = phases.get(level) or ("PHASE_0" if level <= 4 else "PHASE_1")
        heading = {"PHASE_1": "精英阶段1解锁", "PHASE_2": "精英阶段2解锁"}.get(phase, "技能升级")
        groups.setdefault(heading, []).append(row)
    return promotion_rows, list(groups.items()), gold


def build_operator_dossier_context(
    context: AppContext,
    bundle: DataBundle,
    result: QueryResult,
    detail: dict[str, Any],
    token_entries: list[dict],
    version: str,
) -> dict[str, Any]:
    assets = result.data
    op = assets["op"]
    resource_root = get_bundle_resource_root(bundle, context)
    material_result = build_operator_material_query_result(context, op, bundle=bundle)
    module_result = build_operator_module_query_result(context, op, bundle=bundle)
    materials = build_operator_material_payload(material_result)
    modules = build_operator_module_payload(module_result)
    skins, portrait = _build_skins(op, bundle.tables, resource_root)
    promotion_rows, upgrade_groups, gold = _build_training(op, materials, bundle.tables)

    item_icons = {
        **material_result.data["material_icon_data"],
        **module_result.data["material_icon_data"],
    }
    if gold and gold["图标"] and gold["图标"] not in item_icons:
        item_icons.update(build_material_icon_data({gold["图标"]}, resource_root))
    building_icons = {
        item["bs_name"]: assets["building_skill_icon_data"].get(item["bs_icon"])
        for item in assets["building_skills"]
    }

    profile = detail.get("基础档案") or {}
    stage = op.phases[-1]
    return {
        "a": {
            **detail,
            "分类": {**detail["分类"], "攻击范围": op.range or ""},
            "技能": [
                {**skill, "攻击范围": op.skills[skill["序号"] - 1].levels[-1].range or ""}
                for skill in detail.get("技能", [])
            ],
        },
        "f": profile,
        "m": materials,
        "mod": modules,
        "devices": _build_devices(op, token_entries, bundle, resource_root),
        "autochess": assets.get("autochess"),
        "skins": skins,
        "promotion_rows": promotion_rows,
        "upgrade_groups": upgrade_groups,
        "panel_stage": f"精英阶段{stage.phase_index} {stage.max_level} 级",
        "version": version,
        "affiliation": next(
            (name for key in ("队伍", "阵营", "势力") if (name := profile.get(key)) and name != "未知"),
            "",
        ),
        "portrait": portrait,
        "profession_icon": _image(assets["class_icon_data"], 32),
        "icons": [_image(assets["skill_icon_data"].get(skill.icon), 44) for skill in op.skills or []],
        "base": lambda name: _image(building_icons.get(name), 36),
        "item": lambda icon_id: _image(item_icons.get(icon_id), 32),
        "mastery": [
            _image(material_result.data["mastery_badge_data"].get(f"master{level}"), 24)
            for level in range(1, 4)
        ],
        "dossier_item": _image(_build_png_data_uri(resource_root / "assets" / "item" / f"p_{op.id}.png"), 37),
        "potential_icon_data": assets["potential_icon_data"],
        "mods": {
            module["id"]: _image(
                module.get("图标URL"), 88, f'{module["名称"]}图标', css="module-art"
            )
            for module in modules.get("模组", [])
            if module["类型"]["原始类型"] != "INITIAL"
        },
        "module_type_icons": {
            module["id"]: module.get("类型图标URL")
            for module in modules.get("模组", [])
        },
        "template_font_url": assets["template_font_url"],
    }
