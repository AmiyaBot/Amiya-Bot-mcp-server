"""面向开发者的只读查询，不经过命令执行、图片生成或远程素材下载。"""
from collections.abc import Callable, Mapping
from typing import Annotated, Any, Generic, TypeVar

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from src.adapters.http.common import Current, Snapshot, error
from src.app.services.enemy_queries import build_enemy_payload
from src.app.services.glossary_queries import match_glossary
from src.app.services.integrated_strategy_item_output import build_integrated_strategy_item_payload
from src.app.services.operator_material_output import build_operator_material_payload
from src.app.services.operator_module_output import build_operator_module_payload
from src.app.services.operator_output import build_operator_payload, build_skin_payload, build_token_entries
from src.app.services.operator_queries import build_operator_skills, build_token_detail, search
from src.app.services.recruit_queries import build_recruit_result
from src.app.services.stage_queries import build_stage_payload
from src.domain.models.operator import Operator
from src.domain.services.autochess_bond import bond_detail, bond_search_item, current_bonds
from src.domain.services.autochess_strategy import current_strategies, strategy_detail, strategy_search_item
from src.domain.services.operator import build_operator_query_result
from src.domain.services.operator_material import build_operator_material_query_result
from src.domain.services.operator_module import build_operator_module_query_result
from src.helpers.glossary import glossary_table


router = APIRouter(prefix="/api/v1", tags=["结构化查询"], responses={
    404: {"description": "当前数据中无此 ID"},
    503: {"description": "数据尚未就绪"},
})

T = TypeVar("T")


class Result(BaseModel, Generic[T]):
    version: str
    data: T


class Pagination(BaseModel):
    offset: int = Field(0, ge=0)
    limit: int = Field(100, ge=1, le=1000)


class Page(Pagination):
    total: int
    items: list[dict[str, Any]]


Paging = Annotated[Pagination, Query()]
Detail = Result[dict[str, Any]]


def _page(
    snapshot: Snapshot,
    records: Mapping[str, T],
    page: Pagination,
    summary: Callable[[T], dict],
) -> Result[Page]:
    keys = sorted(records)[page.offset:page.offset + page.limit]
    return Result[Page](version=snapshot.version, data=Page(
        offset=page.offset, limit=page.limit, total=len(records),
        items=[summary(records[key]) for key in keys],
    ))


def _get(records: Mapping[str, T], key: str) -> T:
    if key not in records:
        raise error(404, "当前数据中无此 ID")
    return records[key]


def _operator(snapshot: Current, operator_id: str) -> Operator:
    catalog = getattr(snapshot.bundle, "operator_catalog", None)
    if catalog and operator_id in catalog.entries:
        return catalog.entries[operator_id].op
    return _get(snapshot.bundle.operators, operator_id)


SelectedOperator = Annotated[Operator, Depends(_operator)]


@router.get("/search", summary="按名称、代号或别名搜索，返回详情查询所需的 ID")
def find(
    snapshot: Current,
    q: Annotated[str, Query(min_length=1, max_length=64, pattern=r"\S")],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> Detail:
    result = search(snapshot.context, q, limit, bundle=snapshot.bundle)
    items = result.data["items"] if result.data else []
    return Detail(version=snapshot.version, data={"items": items[:limit]})


@router.get("/operators", summary="干员列表")
def operators(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, snapshot.bundle.operators, page, lambda op: {
        "id": op.id, "name": op.name, "rarity": op.rarity, "profession": op.classes,
    })


@router.get("/operators/{operator_id}", summary="干员基础资料、属性、技能和召唤物")
def operator_detail(snapshot: Current, op: SelectedOperator) -> Detail:
    result = build_operator_query_result(
        snapshot.context, op, bundle=snapshot.bundle, include_assets=False,
    )
    tokens = build_token_entries(snapshot.bundle.tokens, op.token_ids or [])
    data = {"id": op.id, **build_operator_payload(result, tokens)}
    repository = getattr(snapshot.context, "gacha_repository", None)
    if repository is not None and snapshot.bundle.operator_catalog:
        gacha = repository.get(snapshot.bundle.operator_catalog)
        if gacha:
            restriction = gacha.by_id.get(op.id)
            flags = data["分类"]["状态标记"]
            flags["限定干员"] = bool(restriction and restriction.is_limited)
            flags["当前不可获取"] = bool(restriction and restriction.is_unavailable)
    return Detail(version=snapshot.version, data=data)


@router.get("/operators/{operator_id}/skills", summary="全部技能及各等级数据")
def skills(snapshot: Current, op: SelectedOperator) -> Detail:
    return Detail(version=snapshot.version, data=build_operator_skills(snapshot.bundle, op))


@router.get("/operators/{operator_id}/materials", summary="精英化、技能升级及专精材料")
def operator_materials(snapshot: Current, op: SelectedOperator) -> Detail:
    result = build_operator_material_query_result(
        snapshot.context, op, bundle=snapshot.bundle, include_assets=False,
    )
    return Detail(version=snapshot.version, data=build_operator_material_payload(result))


@router.get("/operators/{operator_id}/modules", summary="模组效果、解锁条件和升级材料")
def modules(snapshot: Current, op: SelectedOperator) -> Detail:
    result = build_operator_module_query_result(
        snapshot.context, op, bundle=snapshot.bundle, include_assets=False,
    )
    data = build_operator_module_payload(result)
    data.setdefault("模组", [])
    return Detail(version=snapshot.version, data=data)


@router.get("/operators/{operator_id}/skins", summary="干员立绘和时装资料")
def operator_skins(snapshot: Current, op: SelectedOperator) -> Detail:
    return Detail(version=snapshot.version, data={
        "operator": {"id": op.id, "name": op.name}, "skins": build_skin_payload(op),
    })


@router.get("/skins/{skin_id}", summary="按完整皮肤 ID 查询时装资料")
def skin(snapshot: Current, skin_id: str) -> Detail:
    entry = _get(snapshot.bundle.skins, skin_id)
    return Detail(version=snapshot.version, data={
        "id": entry.skin_id, "operator_id": entry.operator_id, **entry.to_dict(),
    })


@router.get("/tokens/{token_id}", summary="召唤物属性、技能和所属干员")
def token(snapshot: Current, token_id: str) -> Detail:
    data, _ = build_token_detail(snapshot.bundle, token_id)
    if not data:
        raise error(404, "当前数据中无此召唤物")
    return Detail(version=snapshot.version, data=data)


@router.get("/materials", summary="材料和物品列表")
def materials(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, snapshot.bundle.materials, page, lambda item: {
        key: item[key] for key in ("id", "name", "rarity", "classify_type")
    })


@router.get("/materials/{material_id}", summary="材料详情、合成配方和关卡掉落")
def material(snapshot: Current, material_id: str) -> Detail:
    return Detail(version=snapshot.version, data=_get(snapshot.bundle.materials, material_id))


@router.get("/stages", summary="关卡列表")
def stages(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, snapshot.bundle.stages, page, lambda stage: {
        "id": stage.id, "code": stage.code, "name": stage.name, "difficulty": stage.difficulty,
    })


@router.get("/stages/{stage_id}", summary="关卡规则、地图、敌人和掉落")
def stage(snapshot: Current, stage_id: str) -> Detail:
    entry = _get(snapshot.bundle.stages, stage_id)
    data = build_stage_payload(snapshot.context, snapshot.bundle, entry)
    data["level_path"] = entry.level_path
    return Detail(version=snapshot.version, data=data)


@router.get("/enemies", summary="敌人列表")
def enemies(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, snapshot.bundle.enemies, page, lambda enemy: {
        "id": enemy.id, "name": enemy.name, "enemy_index": enemy.index,
    })


@router.get("/enemies/{enemy_id}", summary="敌人属性、能力和关联单位")
def enemy(snapshot: Current, enemy_id: str) -> Detail:
    entry = _get(snapshot.bundle.enemies, enemy_id)
    return Detail(version=snapshot.version, data=build_enemy_payload(snapshot.context, snapshot.bundle, entry))


@router.get("/recruit", summary="公开招募组合，重复传入 tags 参数，省略时列出可用标签")
def recruit(snapshot: Current, tags: Annotated[list[str] | None, Query(max_length=5)] = None) -> Detail:
    if any(len(tag) > 64 or not tag.strip() for tag in tags or []):
        raise error(422, "每个标签需包含 1 至 64 个字符")
    try:
        result = build_recruit_result(snapshot.bundle, tags or [], max_tags=5)
    except ValueError as exc:
        raise error(422, str(exc)) from exc
    if tags and not result.data["tags"]:
        raise error(422, "未识别到有效的公招标签")
    return Detail(version=snapshot.version, data=result.data)


@router.get("/integrated-strategy/items", summary="集成战略藏品和主题机制道具列表")
def strategy_items(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, snapshot.bundle.integrated_strategy_items, page, lambda item: {
        key: item[key] for key in ("id", "name", "game_type", "topic_name")
    })


@router.get("/integrated-strategy/items/{item_id}", summary="藏品和主题机制道具详情、变体与获取条件")
def strategy_item(snapshot: Current, item_id: str) -> Detail:
    item = _get(snapshot.bundle.integrated_strategy_items, item_id)
    data = build_integrated_strategy_item_payload(item, include_obtain_approach=True)
    return Detail(version=snapshot.version, data=data)


@router.get("/autochess/bonds", summary="当期卫戍协议盟约列表")
def bonds(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, current_bonds(snapshot.bundle), page, bond_search_item)


@router.get("/autochess/bonds/{bond_id}", summary="当期盟约效果与所属棋子")
def bond(snapshot: Current, bond_id: str) -> Detail:
    entry = _get(current_bonds(snapshot.bundle), bond_id)
    return Detail(version=snapshot.version, data=bond_detail(snapshot.bundle, entry))


@router.get("/autochess/strategies", summary="当期卫戍协议策略列表")
def strategies(snapshot: Current, page: Paging) -> Result[Page]:
    return _page(snapshot, current_strategies(snapshot.bundle), page, strategy_search_item)


@router.get("/autochess/strategies/{strategy_id}", summary="当期策略、技能与解锁条件")
def strategy(snapshot: Current, strategy_id: str) -> Detail:
    entry = _get(current_strategies(snapshot.bundle), strategy_id)
    return Detail(version=snapshot.version, data=strategy_detail(entry))


@router.get("/glossary", summary="术语与计算公式，省略 q 时返回全部")
def glossary(
    snapshot: Current,
    q: Annotated[str | None, Query(max_length=128, pattern=r"\S")] = None,
) -> Result[dict[str, str]]:
    table = glossary_table(snapshot.bundle)
    return Result[dict[str, str]](version=snapshot.version, data=match_glossary(table, q) if q else table)
