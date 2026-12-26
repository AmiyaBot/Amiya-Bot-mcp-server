"""干员批量属性、精确匹配、档案和可发现的素材链接。"""
from __future__ import annotations

from html import unescape
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from src.adapters.http.catalog import CachedJSONRoute, Selected, aliases, catalog, gacha_snapshot, url
from src.adapters.http.common import Current, Snapshot, error
from src.adapters.http.queries import Pagination, Result
from src.app.services.gacha import GachaSnapshot
from src.app.services.operator_skin_assets import indexed_skin_urls
from src.data.models.operator_catalog import OperatorEntry, exact_key
from src.helpers.bundle import html_tag_format
from src.helpers.card_urls import GAME_ASSETS_MOUNT_PATH

router = APIRouter(prefix="/operators", route_class=CachedJSONRoute)


class Summary(BaseModel):
    id: str
    name: str
    english_name: str
    display_number: str
    rarity: int
    profession: str
    profession_name: str
    sub_profession: str
    sub_profession_name: str
    position: str
    position_name: str
    tags: list[str]
    sex: str
    race: str
    birthday: str
    nation: str
    nation_id: str
    group: str
    group_id: str
    team: str
    team_id: str
    illustrator: str
    is_limited: bool | None
    is_classic: bool
    is_unavailable: bool | None
    is_recruitable: bool
    is_alter: bool
    kind: Literal["operator", "form", "temporary", "reserve"]
    is_playable: bool
    is_obtainable: bool
    obtain_approach: str | None
    base_operator_id: str
    form_ids: tuple[str, ...]
    original_operator_id: str
    alter_ids: tuple[str, ...]
    default_skin_id: str | None
    avatar_url: str | None
    portrait_url: str | None


class SummaryPage(Pagination):
    items: list[Summary]
    total: int
    gacha_version: str | None


def _image(snapshot: Snapshot, folder: str, key: str | None) -> str | None:
    name = catalog(snapshot).images.get((folder, key)) if key else None
    return url(snapshot, GAME_ASSETS_MOUNT_PATH, f"{folder}/{name}") if name else None


def _summary(snapshot: Snapshot, entry: OperatorEntry, gacha: GachaSnapshot | None) -> Summary:
    op, raw = entry.op, entry.raw
    base = snapshot.bundle.operators[entry.base_id]
    restriction = gacha.by_id.get(op.id) if gacha else None
    return Summary(
        id=op.id, name=op.name, english_name=op.en_name, display_number=op.number,
        rarity=op.rarity, profession=op.classes_code, profession_name=op.classes,
        sub_profession=raw.get("subProfessionId") or "", sub_profession_name=op.classes_sub,
        position=raw.get("position") or "", position_name=op.type, tags=op.tags, sex=base.sex,
        race=base.race, birthday=base.birthday, nation=base.nation, nation_id=base.nation_id,
        group=base.group, group_id=base.group_id, team=base.team, team_id=base.team_id,
        illustrator=op.drawer or base.drawer, is_classic=op.is_classic, is_alter=op.is_sp,
        is_limited=bool(restriction and restriction.is_limited) if gacha else None,
        is_unavailable=bool(restriction and restriction.is_unavailable) if gacha else None,
        is_recruitable=entry.playable and op.is_recruit, kind=entry.kind,
        is_playable=entry.playable, is_obtainable=entry.playable,
        obtain_approach=raw.get("itemObtainApproach"), base_operator_id=entry.base_id,
        form_ids=entry.form_ids, original_operator_id=entry.related_ids[0], alter_ids=entry.related_ids[1:],
        default_skin_id=entry.default_skin_id,
        avatar_url=_image(snapshot, "avatar", entry.default_skin_id),
        portrait_url=_image(snapshot, "portrait", entry.default_skin_id),
    )


@router.get("/summary", summary="批量读取干员、职业形态和非独立单位，可用 limit=1000 获取整表")
def summary(snapshot: Current, page: Annotated[Pagination, Depends()],
            rarity: int | None = Query(None, ge=1, le=6), profession: str | None = None,
            is_obtainable: bool | None = None, is_unavailable: bool | None = None,
            is_limited: bool | None = None) -> Result[SummaryPage]:
    gacha = gacha_snapshot(snapshot)
    if not gacha and (is_limited is not None or is_unavailable is not None):
        raise error(503, "暂无有效的模拟获取限制")
    rows = []
    for entry in catalog(snapshot).entries.values():
        op = entry.op
        restriction = gacha.by_id.get(op.id) if gacha else None
        if (rarity is not None and op.rarity != rarity
                or profession is not None and profession not in (op.classes_code, op.classes)
                or is_obtainable is not None and entry.playable != is_obtainable
                or is_limited is not None and bool(restriction and restriction.is_limited) != is_limited
                or is_unavailable is not None and bool(restriction and restriction.is_unavailable) != is_unavailable):
            continue
        rows.append(entry)
    return Result(version=snapshot.version, data=SummaryPage(
        **page.model_dump(), total=len(rows), gacha_version=gacha.version if gacha else None,
        items=[_summary(snapshot, e, gacha) for e in rows[page.offset:page.offset + page.limit]],
    ))


class Match(BaseModel):
    id: str
    name: str
    profession: str
    match_type: Literal["exact", "alias"]


class Resolution(BaseModel):
    status: Literal["matched", "ambiguous", "not_found"]
    operator_id: str | None
    candidates: list[Match]
    alias_version: str | None


@router.get("/resolve", summary="仅接受完整名称、代号、编号、ID 或已收录别名，模糊搜索使用 /search")
def resolve(snapshot: Current, name: Annotated[str, Query(min_length=1, max_length=128, pattern=r"\S")]) -> Result[Resolution]:
    index, lookup, key = catalog(snapshot), aliases(snapshot), exact_key(name)
    direct = set(index.exact.get(key, ()))
    matches = lookup.operator_ids(key, index.exact)
    candidates = [Match(id=i, name=index.entries[i].op.name, profession=index.entries[i].op.classes_code,
                        match_type="exact" if i in direct else "alias") for i in sorted(matches)]
    return Result(version=snapshot.version, data=Resolution(
        status="not_found" if not matches else "matched" if len(matches) == 1 else "ambiguous",
        operator_id=candidates[0].id if len(matches) == 1 else None,
        candidates=candidates, alias_version=lookup.version,
    ))


class SkinAsset(BaseModel):
    skin_id: str
    form_id: str
    name: str
    skin_key: str
    is_evolve: bool
    voice_pack_id: str | None
    avatar_url: str | None
    portrait_url: str | None
    illustration_url: str | None
    illustration_status: Literal["indexed", "missing"]


class SkillAsset(BaseModel):
    form_id: str
    skill_id: str
    name: str
    icon_id: str
    icon_url: str | None


class ItemAsset(BaseModel):
    item_id: str
    icon_id: str | None
    icon_url: str | None


class Assets(BaseModel):
    operator_id: str
    default_skin_id: str | None
    avatar_url: str | None
    portrait_url: str | None
    illustration_url: str | None
    skins: list[SkinAsset]
    skills: list[SkillAsset]
    icons: dict[str, str | None]
    materials: list[ItemAsset]


@router.get("/{operator_id}/assets", summary="获取默认、精英、职业形态、时装及技能和培养素材的同源链接")
def assets(snapshot: Current, entry: Selected) -> Result[Assets]:
    game = snapshot.bundle.tables["gamedata"]
    base, op = snapshot.bundle.operators[entry.base_id], entry.op
    source = indexed_skin_urls(snapshot.bundle.resource_root)
    forms = entry.form_ids if entry.base_id == op.id else (op.id,)
    skins, skills, materials = [], [], []
    for skin in base.skins():
        sid = skin.skin_id
        form_id = game["skin_table"]["charSkins"][sid].get("tmplId") or entry.base_id
        if form_id not in forms:
            continue
        skins.append(SkinAsset(
            skin_id=sid, form_id=form_id, name=skin.name, skin_key=skin.skin_key,
            is_evolve=skin.is_evolve, voice_pack_id=skin.voice_id or None,
            avatar_url=_image(snapshot, "avatar", sid), portrait_url=_image(snapshot, "portrait", sid),
            illustration_url=url(snapshot, "/api/v1/illustrations", sid) if sid in source else None,
            illustration_status="indexed" if sid in source else "missing",
        ))

    item_ids = set()
    for form in forms:
        model = catalog(snapshot).entries[form].op
        item_ids.update(c.id for phase in model.phases for c in phase.evolve_cost)
        for skill in model.skills:
            skills.append(SkillAsset(form_id=form, skill_id=skill.skill_id, name=skill.name,
                                     icon_id=skill.icon, icon_url=_image(snapshot, "skill", skill.icon)))
            item_ids.update(c.material_id for level in skill.levels for c in level.costs if hasattr(c, "material_id"))
    items = game["item_table"]["items"]
    for iid in sorted(item_ids):
        icon = items.get(iid, {}).get("iconId")
        materials.append(ItemAsset(item_id=iid, icon_id=icon, icon_url=_image(snapshot, "item", icon)))
    icons = {key: _image(snapshot, key, value) for key, value in {
        "profession": op.classes_code, "sub_profession": entry.raw.get("subProfessionId"),
        "rarity": str(op.rarity), "nation": base.nation_id, "group": base.group_id, "team": base.team_id,
    }.items()}
    for key, field in (("potential", "potentialItemId"), ("classic_potential", "classicPotentialItemId")):
        icons[key] = _image(snapshot, "item", items.get(entry.raw.get(field), {}).get("iconId"))
    default = next((s for s in skins if s.skin_id == entry.default_skin_id), None)
    return Result(version=snapshot.version, data=Assets(
        operator_id=op.id, default_skin_id=entry.default_skin_id, skins=skins, skills=skills,
        avatar_url=_image(snapshot, "avatar", entry.default_skin_id),
        portrait_url=_image(snapshot, "portrait", entry.default_skin_id),
        illustration_url=default.illustration_url if default else None, icons=icons, materials=materials,
    ))


class Story(BaseModel):
    id: str
    title: str
    type: str
    order: int
    section_index: int
    variant_index: int
    unlock_type: str | None
    unlock_param: str | None
    unlock_description: str | None
    show_type: str | None
    show_param: str | None
    form_ids: list[str]
    raw_text: str
    text: str


class Stories(BaseModel):
    operator_id: str
    handbook_id: str
    items: list[Story]


STORY_TYPES = {"基础档案": "profile", "综合体检测试": "medical_exam", "客观履历": "resume",
               "临床诊断分析": "clinical_analysis", "晋升记录": "promotion",
               **{f"档案资料{i}": "archive" for i in "一二三四"}}


@router.get("/{operator_id}/stories", summary="按原顺序返回档案全部段落、条件及职业形态变体")
def stories(snapshot: Current, entry: Selected) -> Result[Stories]:
    handbook = snapshot.bundle.tables["gamedata"]["handbook_info_table"]["handbookDict"].get(entry.base_id) or {}
    items = []
    for i, section in enumerate(handbook.get("storyTextAudio") or []):
        title = section.get("storyTitle") or ""
        for j, row in enumerate(section.get("stories") or []):
            raw = row.get("storyText") or ""
            items.append(Story(
                id=f"{entry.base_id}:{i}:{j}", title=title, type=STORY_TYPES.get(title, "special"),
                order=len(items), section_index=i, variant_index=j, unlock_type=row.get("unLockType"),
                unlock_param=row.get("unLockParam"), unlock_description=row.get("unLockString"),
                show_type=row.get("showType"), show_param=row.get("showParam"),
                form_ids=row.get("patchIdList") or [], raw_text=raw, text=unescape(html_tag_format(raw)),
            ))
    return Result(version=snapshot.version, data=Stories(
        operator_id=entry.op.id, handbook_id=entry.base_id, items=items,
    ))
