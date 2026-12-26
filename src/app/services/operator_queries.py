from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Literal

from src.app.context import AppContext, get_bundle_resource_root
from src.app.services.operator_card_assets import (
    _build_skin_portrait_data_uri,
    _build_skill_icon_data_uri,
    _build_token_avatar_data_uri,
)
from src.app.services.integrated_strategy_collectible_output import (
    build_collectible_payload,
)
from src.app.services.integrated_strategy_item_output import (
    build_integrated_strategy_item_payload,
)
from src.app.services.operator_dossier_output import build_operator_dossier_context
from src.app.services.operator_material_output import build_operator_material_payload, render_operator_material_markdown
from src.app.services.operator_module_output import build_operator_module_payload, render_operator_module_markdown
from src.app.services.material_output import build_material_payload
from src.app.services.operator_output import (
    build_operator_payload,
    build_operator_skill_payload,
    build_skin_payload,
    build_token_entries,
    render_operator_markdown,
    token_first_range,
    token_max_attr_data,
)
from src.app.services.operator_skin_assets import (
    SKIN_CACHE_PATH,
    resolve_operator_skin_artifact,
    resolve_skin_artifact_by_id,
)
from src.data.models.bundle import DataBundle
from src.domain.models.operator import Operator
from src.domain.services.autochess_bond import bond_search_item, current_bonds
from src.domain.services.autochess_strategy import current_strategies, strategy_search_item
from src.domain.services.operator import (
    build_operator_query_result,
    build_operator_template_bg_data,
    build_operator_template_bg_url,
    build_operator_template_font_url,
)
from src.domain.services.operator_material import build_operator_material_query_result
from src.domain.services.operator_module import build_operator_module_query_result
from src.domain.services.material import build_material_query_result
from src.domain.types import QueryResult
from src.helpers.bundle import get_table
from src.helpers.card_urls import build_card_url
from src.helpers.gamedata.search import MatchResult, build_sources, search_source_spec

logger = logging.getLogger(__name__)
OPERATOR_INFO_CARD_REVISION = "card-v23"
OPERATOR_PORTRAIT_CARD_REVISION = "portrait-v5"
OPERATOR_DOSSIER_CARD_REVISION = "dossier-v3"
OPERATOR_MATERIAL_CARD_REVISION = "mat-v1"
OPERATOR_MODULE_CARD_REVISION = "module-v2"
OPERATOR_TOKEN_CARD_REVISION = "token-v5"
OPERATOR_SKIN_CARD_REVISION = "skin-v1"
OPERATOR_SKIN_SELECTION_CARD_REVISION = "skin-selection-v2"
MATERIAL_CARD_REVISION = "material-v1"
OPERATOR_SKILL_TEXT_REVISION = "skill-v2"

OperatorCardStyle = Literal["default", "rhodes_island_archive"]


@dataclass(slots=True)
class QueryExecutionResult:
    data: str | dict | list[dict[str, str]] | None = None
    markdown: str | None = None
    image_url: str | None = None
    data_url: str | None = None
    image_path: str | None = None
    message: str | None = None
    candidates: list[str] | None = None

    def to_response(self) -> dict:
        response = {}
        if self.data is not None:
            response["data"] = self.data
        # 2026-08-13: 输出契约统一——图片 URL 字段由 image_url 更名为 card_image_url，
        # CLI 与 MCP 共用本方法，均输出 card_image_url；内部字段名 image_url 保持不变。
        if self.image_url is not None:
            response["card_image_url"] = self.image_url
        if self.data_url is not None:
            response["data_url"] = self.data_url
        if self.image_path is not None:
            response["image_path"] = self.image_path
        if self.message is not None:
            response["message"] = self.message
        if self.candidates:
            response["candidates"] = self.candidates
        return response


def _dedupe_names(matches) -> list[str]:
    return list(dict.fromkeys(match.matched_text for match in matches))


# 原函数名 _build_operator_search_items（2026-08-13 起重构为 _build_search_items，
# 统一构建所有资源候选条目；干员条目与旧逻辑一致）。
# AI-CORRECTION 2026-08-13: 已支持皮肤条目（key=skin），返回 {"id", "name",
# "type": "皮肤", "operator_id", "operator_name"}，其中 operator_* 为皮肤归属干员。
def _build_search_items(
    matches,
    token_owner: dict[str, Operator],
) -> list[dict[str, object]]:
    """将搜索命中结果组装为统一候选条目。

    干员条目：{"id", "name", "type": "干员"}。
    召唤物条目：{"id", "name", "type": "召唤物", "operator_id", "operator_name"}，
    其中 operator_id/operator_name 为该召唤物所属干员（下游详情工具只接受干员 ID）。
    无主召唤物（未挂靠在任何干员下）不进入候选。
    皮肤条目：{"id", "name", "type": "皮肤", "operator_id", "operator_name"}，
    其中 operator_id/operator_name 为皮肤归属干员。
    敌人条目：{"id", "name", "type": "敌人", "enemy_index", "enemy_level"}。
    集成战略藏品条目除 ID、名称和所属主题外，还直接附带描述、效果、
    稀有度、解锁条件及是否可交换，供统一搜索直接回答藏品问题。
    AI-CORRECTION 2026-09-15: 剧目、骰子、密文板、构想、通宝和零件也会
    返回类型、子类型及聚合变体，供统一搜索直接回答主题机制道具问题。
    通过远端别名命中的干员、材料或敌人保留原有 type，并额外附带
    ``from_alias``，不会暴露独立的“别名”类型。
    """
    items: list[dict[str, object]] = []
    seen_ids: set[str] = set()

    for match in matches:
        value = match.value
        if match.key == "name":
            # 干员
            operator_values = (
                value if isinstance(value, (list, tuple)) else [value]
            )
            for operator in operator_values:
                operator_id = str(
                    getattr(operator, "id", "") or ""
                ).strip()
                operator_name = str(
                    getattr(operator, "name", "") or match.matched_text
                ).strip()
                if (
                    not operator_id
                    or not operator_name
                    or operator_id in seen_ids
                ):
                    continue

                seen_ids.add(operator_id)
                item: dict[str, object] = {
                    "id": operator_id,
                    "name": operator_name,
                    "type": "干员",
                }
                if match.from_alias:
                    item["from_alias"] = match.from_alias
                items.append(item)
        elif match.key == "token_name":
            # 召唤物：只返回有主的召唤物（"干员的召唤物"）
            token_id = str(getattr(value, "id", "") or "").strip()
            token_name = str(getattr(value, "name", "") or match.matched_text).strip()
            owner = token_owner.get(token_id)
            if not token_id or not token_name or token_id in seen_ids or owner is None:
                continue

            seen_ids.add(token_id)
            items.append({
                "id": token_id,
                "name": token_name,
                "type": "召唤物",
                "operator_id": owner.id,
                "operator_name": owner.name,
            })
        elif match.key == "autochess_bond":
            for entry in value if isinstance(value, list) else [value]:
                if entry["id"] not in seen_ids:
                    seen_ids.add(entry["id"])
                    items.append(bond_search_item(entry))
        elif match.key == "autochess_strategy":
            for entry in value if isinstance(value, list) else [value]:
                if entry["id"] not in seen_ids:
                    seen_ids.add(entry["id"])
                    items.append(strategy_search_item(entry))
        elif match.key == "skin":
            # 皮肤：附带归属干员信息（皮肤立绘可通过所属干员查询）
            skin_id = str(getattr(value, "skin_id", "") or "").strip()
            skin_name = str(getattr(value, "name", "") or match.matched_text).strip()
            operator_id = str(getattr(value, "operator_id", "") or "").strip()
            operator_name = str(getattr(value, "operator_name", "") or "").strip()
            if not skin_id or not skin_name or skin_id in seen_ids or not operator_id:
                continue

            seen_ids.add(skin_id)
            items.append({
                "id": skin_id,
                "name": skin_name,
                "type": "皮肤",
                "operator_id": operator_id,
                "operator_name": operator_name,
            })
        elif match.key == "material":
            material_values = (
                value if isinstance(value, (list, tuple)) else [value]
            )
            for material in material_values:
                material_id = (
                    str(material.get("id") or "").strip()
                    if isinstance(material, dict)
                    else ""
                )
                material_name = (
                    str(material.get("name") or match.matched_text).strip()
                    if isinstance(material, dict)
                    else ""
                )
                if (
                    not material_id
                    or not material_name
                    or material_id in seen_ids
                ):
                    continue

                seen_ids.add(material_id)
                item = {
                    "id": material_id,
                    "name": material_name,
                    "type": "材料",
                }
                if match.from_alias:
                    item["from_alias"] = match.from_alias
                items.append(item)
        elif match.key == "stage":
            stage_values = value if isinstance(value, (list, tuple)) else [value]
            for stage in stage_values:
                stage_id = str(getattr(stage, "id", "") or "").strip()
                stage_name = str(getattr(stage, "name", "") or match.matched_text).strip()
                if not stage_id or not stage_name or stage_id in seen_ids:
                    continue

                seen_ids.add(stage_id)
                difficulty = str(getattr(stage, "difficulty", "") or "").strip()
                stage_type = str(getattr(stage, "stage_type", "") or "").strip()
                items.append({
                    "id": stage_id,
                    "name": stage_name,
                    "type": "关卡",
                    "code": str(getattr(stage, "code", "") or "").strip(),
                    "difficulty": {
                        "NORMAL": "普通",
                        "FOUR_STAR": "突袭",
                    }.get(difficulty, difficulty),
                    "stage_type": {
                        "MAIN": "主线",
                        "SUB": "支线",
                        "SPECIAL_STORY": "剧情",
                        "DAILY": "日常",
                        "ACTIVITY": "活动",
                        "CAMPAIGN": "剿灭",
                        "CLIMB_TOWER": "保全派驻",
                    }.get(stage_type, stage_type),
                })
        elif match.key == "enemy":
            enemy_values = value if isinstance(value, (list, tuple)) else [value]
            for enemy in enemy_values:
                enemy_id = str(getattr(enemy, "id", "") or "").strip()
                enemy_name = str(getattr(enemy, "name", "") or match.matched_text).strip()
                if not enemy_id or not enemy_name or enemy_id in seen_ids:
                    continue

                seen_ids.add(enemy_id)
                enemy_level = str(getattr(enemy, "enemy_level", "") or "").strip()
                item = {
                    "id": enemy_id,
                    "name": enemy_name,
                    "type": "敌人",
                    "enemy_index": str(getattr(enemy, "index", "") or "").strip(),
                    "enemy_level": {
                        "NORMAL": "普通",
                        "ELITE": "精英",
                        "BOSS": "BOSS",
                    }.get(enemy_level, enemy_level),
                }
                if match.from_alias:
                    item["from_alias"] = match.from_alias
                items.append(item)
        elif match.key == "integrated_strategy_item":
            strategy_values = value if isinstance(value, (list, tuple)) else [value]
            for strategy_item in strategy_values:
                if not isinstance(strategy_item, dict):
                    continue
                strategy_item_id = str(strategy_item.get("id") or "").strip()
                strategy_item_name = str(
                    strategy_item.get("name") or match.matched_text
                ).strip()
                if (
                    not strategy_item_id
                    or not strategy_item_name
                    or strategy_item_id in seen_ids
                ):
                    continue

                seen_ids.add(strategy_item_id)
                if strategy_item.get("game_type") == "RELIC":
                    items.append(build_collectible_payload(strategy_item))
                else:
                    items.append(
                        build_integrated_strategy_item_payload(strategy_item)
                    )

    return items


def resolve_search_items_by_ids(bundle, ids: list[str]) -> list[dict[str, object]]:
    """按指定 ID 顺序读取资源，复用搜索候选的序列化规则，不执行模糊搜索。"""
    sources = [
        ("name", "operators"),
        ("token_name", "tokens"),
        ("skin", "skins"),
        ("material", "materials"),
        ("stage", "stages"),
        ("enemy", "enemies"),
        ("integrated_strategy_item", "integrated_strategy_items"),
    ]
    matches = []
    bonds = current_bonds(bundle)
    strategies = current_strategies(bundle)
    sources.append(("autochess_strategy", "autochess_entries"))
    sources.append(("autochess_bond", "autochess_entries"))
    for index, item_id in enumerate(ids):
        for source_order, (key, attribute) in enumerate(sources):
            value = (bonds if key == "autochess_bond" else strategies if key == "autochess_strategy" else (getattr(bundle, attribute, {}) or {})).get(item_id)
            if value is None:
                continue
            matches.append(MatchResult(
                key=key,
                matched_text=item_id,
                value=value,
                kind="exact",
                score=1.0,
                source_order=source_order,
                query_order=index,
            ))
            break

    items = _build_search_items(matches, _build_token_owner_map(bundle))
    resolved_ids = {item["id"] for item in items}
    missing_ids = [item_id for item_id in ids if item_id not in resolved_ids]
    if missing_ids:
        raise ValueError(f"未找到可组装的搜索结果 ID: {', '.join(missing_ids)}")
    return items


def _resolve_safe_local_artifact_path(
    context: AppContext,
    artifact_path: Path,
    cache_root: Path,
) -> str | None:
    if not context.prefer_local_artifact_path:
        return None

    try:
        resolved_artifact = artifact_path.resolve()
        resolved_cache_root = cache_root.resolve()
        if not resolved_artifact.is_relative_to(resolved_cache_root):
            return None
        return str(resolved_artifact)
    except Exception:
        logger.warning("解析本地图片缓存路径失败", exc_info=True)
        return None


async def _render_operator_token_card(
    context: AppContext,
    bundle,
    operator: Operator,
    token_entries: list[dict],
    *,
    bundle_version: str,
) -> str | None:
    """渲染干员召唤物卡片并返回图片 URL；任何失败由调用方降级处理"""
    tokens_map = getattr(bundle, "tokens", {}) or {}
    render_tokens: list[dict] = []
    for entry in token_entries:
        token = tokens_map.get(str(entry.get("id") or ""))
        if token is None:
            continue

        # 召唤物技能图标资源为 skchr_ 前缀（跟随所属干员），且召唤物技能通常与干员技能同名，
        # 因此按技能名复用干员技能图标；未命中时回退到召唤物技能自身 id（通常无对应资源）。
        operator_skill_icons = {
            str(getattr(skill, "name", "") or ""): str(getattr(skill, "icon", "") or "")
            for skill in operator.skills or []
        }

        render_skills: list[dict] = []
        for skill in token.skills or []:
            icon_id = operator_skill_icons.get(str(skill.get("name") or "")) or str(skill.get("icon") or "")
            render_skills.append(
                {
                    **skill,
                    "icon_data": _build_skill_icon_data_uri(
                        get_bundle_resource_root(bundle, context),
                        icon_id,
                    ),
                }
            )

        render_tokens.append(
            {
                "id": token.id,
                "name": token.name,
                "en_name": token.en_name,
                "classes": token.classes,
                "type": token.type,
                "description": token.description,
                "avatar_data": _build_token_avatar_data_uri(get_bundle_resource_root(bundle, context), token.id),
                "max_attr": token_max_attr_data(token),
                "range": token_first_range(token),
                "talents": token.talents or [],
                "skills": render_skills,
            }
        )

    if not render_tokens:
        return None

    payload_key = f"operator_token:{operator.id}:{bundle_version}:{OPERATOR_TOKEN_CARD_REVISION}"
    payload = QueryResult(
        type="operator_token",
        key=operator.name,
        title=f"{operator.name} 的召唤物",
        data={
            "op": operator,
            "tokens": render_tokens,
            "template_bg_data": build_operator_template_bg_data(context.cfg.ProjectRoot),
            "template_bg_url": build_operator_template_bg_url(context.cfg.ProjectRoot),
            "template_font_url": build_operator_template_font_url(context.cfg.ProjectRoot),
        },
    )

    await context.card_service.get(
        template="operator_token",
        payload_key=payload_key,
        payload=payload,
        format="png",
    )
    return build_card_url(
        cfg=context.cfg,
        template="operator_token",
        payload_key=payload_key,
        format="png",
    )


def _resolve_operator(
    context: AppContext,
    operator_name: str,
    operator_name_prefix: str = "",
) -> Operator | QueryExecutionResult:
    bundle = context.data_repository.get_bundle()
    operator_combine = f"{operator_name_prefix}{operator_name}"
    search_sources = build_sources(bundle, source_key=["name"])
    search_results = search_source_spec([operator_combine, operator_name], sources=search_sources)

    if not search_results:
        return QueryExecutionResult(message=f"未找到干员: {operator_combine or operator_name}")

    name_matches = search_results.by_key("name")
    if len(name_matches) != 1:
        exact_matches = [match for match in name_matches if match.matched_text == operator_combine]
        if not exact_matches:
            exact_matches = [match for match in name_matches if match.matched_text == operator_name]

        if len(exact_matches) == 1:
            name_matches = exact_matches
        else:
            return QueryExecutionResult(
                message="找到多个匹配的干员名称，需要用户做出选择",
                candidates=_dedupe_names(name_matches),
            )

    return name_matches[0].value


def _build_token_owner_map(bundle) -> dict[str, Operator]:
    """构建 召唤物 id -> 所属干员 的映射（被 search 与召唤物详情查询共用）"""
    token_owner: dict[str, Operator] = {}
    for op in (bundle.operators or {}).values():
        for token_id in op.token_ids or []:
            token_owner.setdefault(token_id, op)
    return token_owner


def build_token_detail(bundle: DataBundle, token_id: str) -> tuple[dict, Operator | None]:
    entries = build_token_entries(bundle.tokens, [token_id])
    if not entries:
        return {}, None
    payload = dict(entries[0])
    owner = _build_token_owner_map(bundle).get(token_id)
    if owner is not None:
        payload["所属干员"] = {"id": owner.id, "名称": owner.name}
    return payload, owner


async def query_token_detail_by_id(
    context: AppContext,
    token_id: str,
) -> QueryExecutionResult:
    """根据召唤物 ID 获取召唤物详情（结构化数据 + 卡片图片）。

    复用 build_token_entries 组装语义化条目、_render_operator_token_card 渲染卡片；
    卡片渲染依赖所属干员（技能图标复用干员资源），无主召唤物仅返回结构化数据。
    """
    try:
        normalized_token_id = str(token_id or "").strip()
        if not normalized_token_id:
            return QueryExecutionResult(message="token_id 不能为空")

        bundle = context.data_repository.get_bundle()
        tokens_map = bundle.tokens or {}
        token = tokens_map.get(normalized_token_id)
        if token is None:
            return QueryExecutionResult(message=f"未找到召唤物ID: {normalized_token_id}")

        payload, owner = build_token_detail(bundle, normalized_token_id)
        if not payload:
            return QueryExecutionResult(message=f"召唤物数据为空: {normalized_token_id}")

        token_card_url = None
        if owner is not None:
            bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"
            try:
                token_card_url = await _render_operator_token_card(
                    context,
                    bundle,
                    owner,
                    [payload],
                    bundle_version=bundle_version,
                )
            except Exception:
                logger.warning(
                    "准备召唤物卡片失败，已降级为无卡片: token_id=%s",
                    normalized_token_id,
                    exc_info=True,
                )

        result = QueryExecutionResult(data=payload)
        if token_card_url:
            result.image_url = token_card_url
        return result
    except Exception:
        logger.exception("查询召唤物详情失败: token_id=%s", token_id)
        return QueryExecutionResult(message="查询召唤物信息时发生错误.")


async def _render_operator_skin_card(
    context: AppContext,
    operator: Operator,
    skin,
    skin_artifact,
    bundle_version: str,
) -> str | None:
    """渲染单个皮肤的立绘卡片，返回卡片 URL；失败由调用方降级处理。"""
    payload_key = f"operator_skin:{skin.skin_id}:{bundle_version}:{OPERATOR_SKIN_CARD_REVISION}"
    payload = QueryResult(
        type="operator_skin",
        key=operator.name,
        title=f"{operator.name} - {skin.name}",
        data={
            "op": operator,
            "skin": skin,
            "skin_url": skin_artifact.to_data_uri(),
            "skin_public_url": skin_artifact.url or "",
            "template_bg_data": build_operator_template_bg_data(context.cfg.ProjectRoot),
            "template_bg_url": build_operator_template_bg_url(context.cfg.ProjectRoot),
            "template_font_url": build_operator_template_font_url(context.cfg.ProjectRoot),
        },
    )

    await context.card_service.get(
        template="operator_skin",
        payload_key=payload_key,
        payload=payload,
        format="png",
    )
    return build_card_url(
        cfg=context.cfg,
        template="operator_skin",
        payload_key=payload_key,
        format="png",
    )


async def _render_operator_skin_selection_card(
    context: AppContext,
    operator: Operator,
    selection_items: list[dict],
    bundle_version: str,
) -> str | None:
    """渲染一个干员的皮肤选择卡，并返回卡片 URL。"""
    if not selection_items:
        return None

    payload_key = (
        f"operator_skin_selection:{operator.id}:{bundle_version}:"
        f"{OPERATOR_SKIN_SELECTION_CARD_REVISION}"
    )
    payload = QueryResult(
        type="operator_skin_selection",
        key=operator.name,
        title=f"{operator.name} 的皮肤",
        data={
            "op": operator,
            "items": selection_items,
            "template_font_url": build_operator_template_font_url(context.cfg.ProjectRoot),
        },
    )

    await context.card_service.get(
        template="operator_skin_selection",
        payload_key=payload_key,
        payload=payload,
        format="png",
    )
    return build_card_url(
        cfg=context.cfg,
        template="operator_skin_selection",
        payload_key=payload_key,
        format="png",
    )


async def query_operator_skins(
    context: AppContext,
    operator_id: str,
) -> QueryExecutionResult:
    """根据干员 ID 获取皮肤选择卡、结构化列表与每个皮肤的图片 URL。

    条目结构复用 build_skin_payload；逐皮肤按 skin_id 精确取立绘并渲染
    operator_skin 卡片。选择卡渲染失败时仍返回各皮肤 URL；单个皮肤取图或
    渲染失败时，该条目降级为无 card_url/立绘URL。
    """
    try:
        resolved = _resolve_operator_by_id(context, operator_id)
        if isinstance(resolved, QueryExecutionResult):
            return resolved

        bundle = context.data_repository.get_bundle()
        bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"

        skins = resolved.skins()
        if not skins:
            return QueryExecutionResult(message=f"干员 {resolved.name} 没有皮肤数据")

        entries = build_skin_payload(resolved)
        selection_items: list[dict] = []
        for index, (entry, skin) in enumerate(zip(entries, skins), start=1):
            entry["序号"] = index
            entry["card_url"] = ""
            entry["立绘URL"] = ""
            entry["原图URL"] = ""
            skin_artifact = None
            try:
                skin_artifact = await resolve_skin_artifact_by_id(
                    context,
                    skin.skin_id,
                    resource_root=get_bundle_resource_root(bundle, context),
                )
                if skin_artifact is None:
                    logger.debug("皮肤立绘索引缺失，跳过卡片渲染: skin_id=%s", skin.skin_id)
                else:
                    # 展示图宽度最多 720 像素，原图另给 原图URL（REQ-mcp-image-serving P1-2）。
                    entry["立绘URL"] = skin_artifact.url or ""
                    entry["原图URL"] = skin_artifact.original_url or ""
                    entry["card_url"] = await _render_operator_skin_card(
                        context,
                        resolved,
                        skin,
                        skin_artifact,
                        bundle_version=bundle_version,
                    )
            except Exception:
                logger.warning(
                    "准备皮肤卡片失败，已降级为无卡片: operator_id=%s skin_id=%s",
                    resolved.id,
                    skin.skin_id,
                    exc_info=True,
                )

            preview_data = _build_skin_portrait_data_uri(get_bundle_resource_root(bundle, context), skin.skin_id)
            preview_contain = False
            if preview_data is None and skin_artifact is not None:
                try:
                    preview_data = skin_artifact.to_data_uri()
                    preview_contain = True
                except Exception:
                    logger.warning(
                        "读取皮肤选择卡预览失败: operator_id=%s skin_id=%s",
                        resolved.id,
                        skin.skin_id,
                        exc_info=True,
                    )
            selection_items.append(
                {
                    "index": index,
                    "skin": skin,
                    "preview_data": preview_data or "",
                    "preview_contain": preview_contain,
                }
            )

        selection_card_url = None
        try:
            selection_card_url = await _render_operator_skin_selection_card(
                context,
                resolved,
                selection_items,
                bundle_version,
            )
        except Exception:
            logger.warning(
                "准备皮肤选择卡失败，已降级为皮肤 URL 列表: operator_id=%s",
                resolved.id,
                exc_info=True,
            )

        data = {
            "operator": {"id": resolved.id, "name": resolved.name},
            "skins": entries,
        }
        if selection_card_url:
            data["selection_card_url"] = selection_card_url
        return QueryExecutionResult(data=data, image_url=selection_card_url)
    except Exception:
        logger.exception("查询干员皮肤列表失败: operator_id=%s", operator_id)
        return QueryExecutionResult(message="查询干员皮肤信息时发生错误.")


def _resolve_operator_by_id(
    context: AppContext,
    operator_id: str,
    *,
    bundle: DataBundle | None = None,
) -> Operator | QueryExecutionResult:
    normalized_operator_id = str(operator_id or "").strip()
    if not normalized_operator_id:
        return QueryExecutionResult(message="operator_id 不能为空")

    if bundle is None:
        bundle = context.data_repository.get_bundle()
    operator = bundle.operators.get(normalized_operator_id)
    if operator is not None:
        return operator

    # 兼容旧客户端/模型传入被截断的 char_* ID。
    # 仅在前缀唯一时自动补全，避免把请求静默解析到错误的干员。
    if normalized_operator_id.startswith("char_"):
        prefix_matches = [
            candidate
            for candidate in bundle.operators
            if candidate.startswith(normalized_operator_id)
        ]
        if len(prefix_matches) == 1:
            return bundle.operators[prefix_matches[0]]

    return QueryExecutionResult(message=f"未找到干员ID: {normalized_operator_id}")


# 原函数名 search_operator（2026-08-13 起重命名为 search，
# 升级为资源统一搜索：干员、召唤物、皮肤、材料、关卡、敌人和集成战略藏品。
def search(
    context: AppContext,
    query: str,
    limit: int = 10,
    *,
    bundle: DataBundle | None = None,
) -> QueryExecutionResult:
    from time import perf_counter
    t0 = perf_counter()

    normalized_query = str(query or "").strip()
    if not normalized_query:
        logger.debug("search: query 为空")
        return QueryExecutionResult(message="query 不能为空")

    logger.debug("search 开始: query=%s limit=%s", normalized_query, limit)

    if bundle is None:
        bundle = context.data_repository.get_bundle()
    bundle_operators = len(bundle.operators) if bundle.operators else 0
    name_index_size = len(bundle.operator_name_to_id) if bundle.operator_name_to_id else 0
    token_name_index_size = len(bundle.token_name_to_id) if bundle.token_name_to_id else 0
    skin_name_index_size = len(bundle.skin_name_to_id) if bundle.skin_name_to_id else 0
    material_name_index_size = len(bundle.material_name_to_id) if bundle.material_name_to_id else 0
    stage_alias_index_size = len(bundle.stage_alias_to_ids) if bundle.stage_alias_to_ids else 0
    enemy_alias_index_size = len(bundle.enemy_alias_to_ids) if bundle.enemy_alias_to_ids else 0
    strategy_item_alias_index_size = (
        len(getattr(bundle, "integrated_strategy_item_alias_to_ids", {}) or {})
        if bundle
        else 0
    )
    alias_repository = getattr(context, "search_alias_repository", None)
    alias_snapshot = (
        alias_repository.get_snapshot()
        if alias_repository is not None
        else None
    )
    alias_to_origins = (
        getattr(alias_snapshot, "alias_to_origins", {}) or {}
    )
    remote_alias_index_size = len(alias_to_origins)
    logger.debug(
        "search bundle 状态: operators=%s name_index=%s token_name_index=%s skin_name_index=%s material_name_index=%s stage_alias_index=%s enemy_alias_index=%s strategy_item_alias_index=%s remote_alias_index=%s",
        bundle_operators,
        name_index_size,
        token_name_index_size,
        skin_name_index_size,
        material_name_index_size,
        stage_alias_index_size,
        enemy_alias_index_size,
        strategy_item_alias_index_size,
        remote_alias_index_size,
    )
    if bundle_operators == 0 or name_index_size == 0:
        logger.warning(
            "search: 游戏数据为空！operators=%s name_index=%s",
            bundle_operators,
            name_index_size,
        )

    search_sources = build_sources(
        bundle,
        source_key=[
            "name",
            "token_name",
            "skin",
            "material",
            "stage",
            "enemy",
            "integrated_strategy_item",
            "autochess_bond",
            "autochess_strategy",
        ],
        alias_to_origins=alias_to_origins,
    )
    logger.debug("search: build_sources 返回 %s 个 source", len(search_sources))

    search_results = search_source_spec(normalized_query, sources=search_sources, n=max(limit, 1))
    # 召唤物 -> 所属干员 反向映射：只允许"干员的召唤物"进入候选
    token_owner = _build_token_owner_map(bundle)

    items = _build_search_items(search_results.matches, token_owner)

    elapsed_ms = int((perf_counter() - t0) * 1000)
    logger.debug(
        "search 完成: query=%s matches=%s items=%s elapsed_ms=%s",
        normalized_query,
        len(search_results.matches),
        len(items),
        elapsed_ms,
    )

    if not items:
        logger.warning(
            "search: 未找到干员、召唤物、皮肤、材料、关卡、敌人或集成战略物品 query=%s bundle_operators=%s name_index=%s token_name_index=%s skin_name_index=%s material_name_index=%s stage_alias_index=%s enemy_alias_index=%s strategy_item_alias_index=%s remote_alias_index=%s",
            normalized_query,
            bundle_operators,
            name_index_size,
            token_name_index_size,
            skin_name_index_size,
            material_name_index_size,
            stage_alias_index_size,
            enemy_alias_index_size,
            strategy_item_alias_index_size,
            remote_alias_index_size,
        )
        return QueryExecutionResult(
            message=(
                "未找到匹配的干员、召唤物、皮肤、材料、关卡、敌人或"
                f"集成战略物品、卫戍协议盟约或策略: {normalized_query}"
            )
        )

    return QueryExecutionResult(data={"items": items})


async def query_operator_basic_by_id(
    context: AppContext,
    operator_id: str,
    *,
    style: OperatorCardStyle = "default",
) -> QueryExecutionResult:
    if style not in ("default", "rhodes_island_archive"):
        return QueryExecutionResult(message=f"未知干员卡片样式: {style}")
    archive = style == "rhodes_island_archive"
    try:
        bundle = context.data_repository.get_bundle()
        resolved = _resolve_operator_by_id(context, operator_id, bundle=bundle)
        if isinstance(resolved, QueryExecutionResult):
            return resolved

        # 已通过 ID 拿到 Operator，直接构建 QueryResult，无需再做名称搜索
        result = build_operator_query_result(context, resolved, bundle=bundle)
        bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"

        # 召唤物：组装语义化条目并渲染召唤物卡片（失败降级为无卡片 URL）
        token_entries = build_token_entries(bundle.tokens, resolved.token_ids or [])
        token_card_url = None
        if token_entries:
            try:
                token_card_url = await _render_operator_token_card(
                    context,
                    bundle,
                    resolved,
                    token_entries,
                    bundle_version=bundle_version,
                )
            except Exception:
                logger.warning(
                    "准备干员召唤物卡片失败，已降级为无召唤物卡片: operator_id=%s operator=%s",
                    resolved.id,
                    resolved.name,
                    exc_info=True,
                )

        structured_payload = build_operator_payload(
            result,
            token_entries=token_entries,
            token_card_url=token_card_url,
        )
        portrait = context.cfg.PortraitAttributeCardEnabled
        if archive:
            card_template, card_revision = "operator_dossier", OPERATOR_DOSSIER_CARD_REVISION
        elif portrait:
            card_template, card_revision = "operator_info_portrait", OPERATOR_PORTRAIT_CARD_REVISION
        else:
            card_template, card_revision = "operator_info", OPERATOR_INFO_CARD_REVISION
        payload_key = f"operator:{resolved.id}:{bundle_version}:{card_revision}"
        if result.data.get("autochess"):
            # 当期切换可能先于资源版本变化，缓存需区分实际展示的棋子信息。
            chess_fingerprint = hashlib.sha256(json.dumps(
                structured_payload.get("卫戍协议"), ensure_ascii=False, sort_keys=True,
            ).encode()).hexdigest()[:16]
            payload_key += f":chess-{chess_fingerprint}"

        image_url = None
        image_path = None
        skin_artifact = None
        try:
            dossier = None
            if archive:
                dossier = build_operator_dossier_context(
                    context, bundle, result, structured_payload, token_entries, bundle_version
                )

            if dossier is None or not dossier["portrait"]:
                try:
                    skin_artifact = await resolve_operator_skin_artifact(
                        context,
                        resolved,
                        bundle.tables,
                        resource_root=get_bundle_resource_root(bundle, context),
                        prefer_elite_two=portrait or archive,
                    )
                except Exception:
                    logger.warning(
                        "准备干员立绘素材失败，将继续尝试生成角色卡: operator_id=%s operator=%s",
                        resolved.id,
                        resolved.name,
                        exc_info=True,
                    )

                if skin_artifact is not None:
                    result.data["skin_url"] = skin_artifact.to_data_uri()
                    result.data["skin_public_url"] = skin_artifact.url or ""
                if dossier is not None and skin_artifact is not None:
                    dossier["portrait"] = result.data["skin_url"]

            card_artifact = await context.card_service.get(
                template=card_template,
                payload_key=payload_key,
                payload=dossier if dossier is not None else result,
                format="png",
                params=None,
            )

            image_url = build_card_url(
                cfg=context.cfg,
                template=card_template,
                payload_key=payload_key,
                format="png",
            )
            image_path = _resolve_safe_local_artifact_path(
                context,
                card_artifact.path,
                context.card_service.cache_root,
            )
        except Exception:
            logger.warning(
                "准备干员角色卡失败，已降级为立绘直链或文本结果: operator_id=%s operator=%s payload_key=%s template=%s",
                resolved.id,
                resolved.name,
                payload_key,
                card_template,
                exc_info=True,
            )
            try:
                if skin_artifact is None:
                    skin_artifact = await resolve_operator_skin_artifact(
                        context,
                        resolved,
                        bundle.tables,
                        resource_root=get_bundle_resource_root(bundle, context),
                        prefer_elite_two=portrait or archive,
                    )
                if skin_artifact is not None:
                    image_url = skin_artifact.url
                    image_path = _resolve_safe_local_artifact_path(
                        context,
                        skin_artifact.path,
                        context.cfg.ResourcePath / SKIN_CACHE_PATH,
                    )
            except Exception:
                logger.info("准备干员立绘回退结果失败: operator_id=%s operator=%s", resolved.id, resolved.name, exc_info=True)

        return QueryExecutionResult(
            data=structured_payload,
            markdown=render_operator_markdown(
                structured_payload,
                image_url=image_url,
                image_path=image_path,
            ),
            image_url=image_url,
            image_path=image_path,
        )
    except Exception:
        logger.exception("按 ID 查询干员基础信息失败: operator_id=%s", operator_id)
        return QueryExecutionResult(message="查询干员信息时发生错误.")


def build_operator_skills(bundle: DataBundle, resolved: Operator) -> dict:
    sp_type_table = get_table(bundle.tables, "sp_type", source="local", default={})
    skill_type_table = get_table(bundle.tables, "skill_type", source="local", default={})
    return build_operator_skill_payload(
        resolved,
        sp_type_name=sp_type_table,
        skill_type_name=skill_type_table,
    )


async def query_operator_skill_by_id(
    context: AppContext,
    operator_id: str,
) -> QueryExecutionResult:
    try:
        resolved = _resolve_operator_by_id(context, operator_id)
        if isinstance(resolved, QueryExecutionResult):
            return resolved

        bundle = context.data_repository.get_bundle()
        structured_payload = build_operator_skills(bundle, resolved)
        if getattr(context, "output_format", "markdown") == "json":
            return QueryExecutionResult(data=structured_payload)

        bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"
        payload_key = (
            f"operator_skill:{resolved.id}:all:"
            f"{bundle_version}:{OPERATOR_SKILL_TEXT_REVISION}"
        )

        text_artifact = await context.card_service.get(
            template="operator_skill",
            payload_key=payload_key,
            payload={"data": structured_payload},
            format="txt",
            params=None,
        )

        return QueryExecutionResult(
            data=structured_payload,
            markdown=text_artifact.read_text(),
        )
    except Exception:
        logger.exception("按 ID 查询干员技能信息失败: operator_id=%s", operator_id)
        return QueryExecutionResult(message="查询干员技能信息时发生错误.")


async def query_operator_basic(
    context: AppContext,
    operator_name: str,
    operator_name_prefix: str = "",
) -> QueryExecutionResult:
    resolved = _resolve_operator(context, operator_name, operator_name_prefix)
    if isinstance(resolved, QueryExecutionResult):
        return resolved
    return await query_operator_basic_by_id(context, resolved.id)


async def query_operator_skill(
    context: AppContext,
    operator_name: str,
    operator_name_prefix: str = "",
) -> QueryExecutionResult:
    resolved = _resolve_operator(context, operator_name, operator_name_prefix)
    if isinstance(resolved, QueryExecutionResult):
        return resolved
    return await query_operator_skill_by_id(context, resolved.id)


async def query_material_by_id(
    context: AppContext,
    material_id: str,
) -> QueryExecutionResult:
    """根据本地解包中的材料 ID 返回结构化数据、PNG 卡片和 JSON 产物。"""
    normalized_material_id = str(material_id or "").strip()
    if not normalized_material_id:
        return QueryExecutionResult(message="material_id 不能为空")

    try:
        bundle = context.data_repository.get_bundle()
        if normalized_material_id not in bundle.materials:
            return QueryExecutionResult(message=f"未找到材料ID: {normalized_material_id}")

        result = build_material_query_result(context, normalized_material_id)
        if result is None:
            return QueryExecutionResult(message=f"材料数据为空: {normalized_material_id}")

        structured_payload = build_material_payload(result)
        bundle_version = getattr(bundle, "version", None) or "v0"
        payload_key = f"material:{normalized_material_id}:{bundle_version}:{MATERIAL_CARD_REVISION}"

        data_url = None
        try:
            await context.card_service.get(
                template="material",
                payload_key=payload_key,
                payload=result,
                format="json",
            )
            try:
                data_url = build_card_url(
                    cfg=context.cfg,
                    template="material",
                    payload_key=payload_key,
                    format="json",
                )
            except RuntimeError:
                logger.info("未配置 BaseUrl，材料 JSON 仅生成本地缓存: material_id=%s", normalized_material_id)
        except Exception:
            logger.warning(
                "准备材料 JSON 产物失败: material_id=%s payload_key=%s",
                normalized_material_id,
                payload_key,
                exc_info=True,
            )

        image_url = None
        image_path = None
        try:
            card_artifact = await context.card_service.get(
                template="material",
                payload_key=payload_key,
                payload=result,
                format="png",
                params={
                    "viewport": {"width": 1280, "height": 900, "deviceScaleFactor": 1},
                    "full_page": True,
                    "wait_until": "load",
                },
            )
            image_path = _resolve_safe_local_artifact_path(
                context,
                card_artifact.path,
                context.card_service.cache_root,
            )
            try:
                image_url = build_card_url(
                    cfg=context.cfg,
                    template="material",
                    payload_key=payload_key,
                    format="png",
                )
            except RuntimeError:
                logger.info("未配置 BaseUrl，材料卡片仅返回本地路径: material_id=%s", normalized_material_id)
        except Exception:
            logger.warning(
                "准备材料卡片失败，仍返回结构化数据和 JSON: material_id=%s payload_key=%s",
                normalized_material_id,
                payload_key,
                exc_info=True,
            )

        return QueryExecutionResult(
            data=structured_payload,
            image_url=image_url,
            data_url=data_url,
            image_path=image_path,
        )
    except Exception:
        logger.exception("按 ID 查询材料信息失败: material_id=%s", material_id)
        return QueryExecutionResult(message="查询材料信息时发生错误.")


async def query_operator_material_by_id(
    context: AppContext,
    operator_id: str,
) -> QueryExecutionResult:
    try:
        resolved = _resolve_operator_by_id(context, operator_id)
        if isinstance(resolved, QueryExecutionResult):
            return resolved

        # 1–2 星干员不需要材料升级（对齐原插件）
        if int(getattr(resolved, "rarity", 0) or 0) <= 2:
            return QueryExecutionResult(
                message=f"博士，干员{getattr(resolved, 'name', '') or operator_id}不需要消耗材料进行升级哦~"
            )

        result = build_operator_material_query_result(context, resolved)
        structured_payload = build_operator_material_payload(result)

        bundle = context.data_repository.get_bundle()
        bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"
        payload_key = f"operator_material:{resolved.id}:{bundle_version}:{OPERATOR_MATERIAL_CARD_REVISION}"

        image_url = None
        image_path = None
        skin_artifact = None
        try:
            try:
                skin_artifact = await resolve_operator_skin_artifact(
                    context,
                    resolved,
                    bundle.tables,
                    resource_root=get_bundle_resource_root(bundle, context),
                )
            except Exception:
                logger.warning(
                    "准备干员立绘素材失败，将继续尝试生成材料卡片: operator_id=%s operator=%s",
                    resolved.id,
                    resolved.name,
                    exc_info=True,
                )

            if skin_artifact is not None:
                result.data["skin_url"] = skin_artifact.to_data_uri()

            card_artifact = await context.card_service.get(
                template="operator_material",
                payload_key=payload_key,
                payload=result,
                format="png",
                params=None,
            )

            image_url = build_card_url(
                cfg=context.cfg,
                template="operator_material",
                payload_key=payload_key,
                format="png",
            )
            image_path = _resolve_safe_local_artifact_path(
                context,
                card_artifact.path,
                context.card_service.cache_root,
            )
        except Exception:
            logger.warning(
                "准备干员材料卡片失败，已降级为立绘直链或文本结果: operator_id=%s operator=%s payload_key=%s template=operator_material",
                resolved.id,
                resolved.name,
                payload_key,
                exc_info=True,
            )
            try:
                if skin_artifact is None:
                    skin_artifact = await resolve_operator_skin_artifact(
                        context,
                        resolved,
                        bundle.tables,
                        resource_root=get_bundle_resource_root(bundle, context),
                    )
                if skin_artifact is not None:
                    image_url = skin_artifact.url
                    image_path = _resolve_safe_local_artifact_path(
                        context,
                        skin_artifact.path,
                        context.cfg.ResourcePath / SKIN_CACHE_PATH,
                    )
            except Exception:
                logger.info("准备干员立绘回退结果失败: operator_id=%s operator=%s", resolved.id, resolved.name, exc_info=True)

        return QueryExecutionResult(
            data=structured_payload,
            markdown=render_operator_material_markdown(
                structured_payload,
                image_url=image_url,
                image_path=image_path,
            ),
            image_url=image_url,
            image_path=image_path,
        )
    except Exception:
        logger.exception("按 ID 查询干员材料信息失败: operator_id=%s", operator_id)
        return QueryExecutionResult(message="查询干员材料信息时发生错误.")


async def query_operator_modules_by_id(
    context: AppContext,
    operator_id: str,
) -> QueryExecutionResult:
    try:
        resolved = _resolve_operator_by_id(context, operator_id)
        if isinstance(resolved, QueryExecutionResult):
            return resolved

        if not (getattr(resolved, "modules", None) or []):
            return QueryExecutionResult(message=f"干员 {resolved.name} 尚未拥有模组")

        result = build_operator_module_query_result(context, resolved)
        structured_payload = build_operator_module_payload(result)

        bundle = context.data_repository.get_bundle()
        bundle_version = getattr(bundle, "version", None) or getattr(bundle, "hash", None) or "v0"
        payload_key = f"operator_module:{resolved.id}:{bundle_version}:{OPERATOR_MODULE_CARD_REVISION}"

        image_url = None
        image_path = None
        try:
            card_artifact = await context.card_service.get(
                template="operator_module",
                payload_key=payload_key,
                payload=result,
                format="png",
                params=None,
            )
            image_path = _resolve_safe_local_artifact_path(
                context,
                card_artifact.path,
                context.card_service.cache_root,
            )
            try:
                image_url = build_card_url(
                    cfg=context.cfg,
                    template="operator_module",
                    payload_key=payload_key,
                    format="png",
                )
            except RuntimeError:
                logger.info(
                    "未配置 BaseUrl，模组卡片仅返回本地路径: operator_id=%s payload_key=%s",
                    resolved.id,
                    payload_key,
                )
        except Exception:
            logger.warning(
                "准备干员模组卡片失败，已降级为结构化数据: operator_id=%s operator=%s payload_key=%s",
                resolved.id,
                resolved.name,
                payload_key,
                exc_info=True,
            )

        return QueryExecutionResult(
            data=structured_payload,
            markdown=render_operator_module_markdown(
                structured_payload,
                image_url=image_url,
                image_path=image_path,
            ),
            image_url=image_url,
            image_path=image_path,
        )
    except Exception:
        logger.exception("按 ID 查询干员模组信息失败: operator_id=%s", operator_id)
        return QueryExecutionResult(message="查询干员模组信息时发生错误.")


async def query_operator_material(
    context: AppContext,
    operator_name: str,
    operator_name_prefix: str = "",
) -> QueryExecutionResult:
    resolved = _resolve_operator(context, operator_name, operator_name_prefix)
    if isinstance(resolved, QueryExecutionResult):
        return resolved
    return await query_operator_material_by_id(context, resolved.id)


# AI-REMOVED 2026-11-10:
# Reason: 用户仅授权结构化数据，撤回未经授权的卫戍协议查询和卡片接入。
# Trigger: 用户要求先去掉本次新增接口，后续按指导梳理添加。
# Evidence: 本次工作区 diff 中新增的卫戍协议工具、搜索和卡片代码。
# Replacement: None；仅保留 src/data/repository/bundle/autochess.py 数据结构化。
# Risk: Low；既有查询入口保持原行为。
# Human Review: Required
# Original code:
#         elif match.key == "autochess":
#             for entry in value if isinstance(value, list) else [value]:
#                 if entry["id"] not in seen_ids:
#                     seen_ids.add(entry["id"])
#                     items.append({key: entry[key] for key in (
#                         "id", "name", "type", "activity_id", "activity_name",
#                         "version_id", "ruleset", "ruleset_name",
#                     )} | {"description": entry.get("description", ""),
#                           "operator_id": entry.get("operator_id", "")})
#
#         ("autochess", "autochess_entries"),
#             "autochess",
