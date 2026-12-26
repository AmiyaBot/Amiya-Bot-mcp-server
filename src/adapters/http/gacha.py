"""模拟寻访配置查询，保留历史池及旧版标识。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from src.adapters.http.catalog import CachedJSONRoute, Gacha, url
from src.adapters.http.common import Current, Snapshot, error
from src.adapters.http.queries import Pagination, Result
from src.app.services.gacha import POOL_TYPES, Issue, Pool, RarityRule, Restriction, pool_time

router = APIRouter(prefix="/gacha", tags=["模拟寻访"], route_class=CachedJSONRoute)


class Pickup(BaseModel):
    operator_id: str
    name: str
    rarity: int
    weight: int


class PoolInfo(BaseModel):
    id: str
    legacy_id: int
    name: str
    description: str
    pool_type: str
    pool_type_id: int
    start_at: datetime | None
    end_at: datetime | None
    banner_url: str | None
    is_limited: bool
    is_classic: bool
    is_joint: bool
    is_available: bool
    pickups: list[Pickup]
    gacha_version: str


class PoolPage(Pagination):
    total: int
    items: list[PoolInfo]
    gacha_version: str


class PoolDetail(PoolInfo):
    rules: list[RarityRule]
    raw_rules: dict[str, str | int | float | bool | None]
    limited_ids: list[str]
    unavailable_ids: list[str]
    classic_ids: list[str]
    issues: list[Issue]


class Restrictions(BaseModel):
    gacha_version: str
    items: list[Restriction]
    issues: list[Issue]


def select_pool(gacha: Gacha, pool_id: str) -> Pool:
    pool = gacha.pools.get(pool_id)
    if pool is None:
        pool = next((p for p in gacha.pools.values() if str(p.source.id) == pool_id), None)
    if pool is None:
        raise error(404, "当前模拟配置中无此卡池")
    return pool


SelectedPool = Annotated[Pool, Depends(select_pool)]


def _info(snapshot: Snapshot, pool: Pool, version: str) -> PoolInfo:
    row = pool.source
    return PoolInfo(
        id=row.pool_uuid, legacy_id=row.id, name=row.pool_name, description=row.pool_description,
        pool_type=POOL_TYPES[row.limit_pool], pool_type_id=row.limit_pool, start_at=pool_time(row.pool_description, "开放"),
        end_at=pool_time(row.pool_description, "结束"),
        banner_url=url(snapshot, "/api/v1/gacha/pools", f"{row.pool_uuid}/banner") if row.pool_image else None,
        is_limited=row.limit_pool == 1, is_classic=pool.classic, is_joint=row.limit_pool == 2,
        is_available=pool.available, gacha_version=version,
        pickups=[Pickup(operator_id=oid, name=snapshot.bundle.operator_catalog.entries[oid].op.name,
                        rarity=rule.rarity, weight=w)
                 for rule in pool.rules for oid, w in rule.up_weights.items()],
    )


@router.get("/pools", summary="分页列出旧版模拟寻访池，含历史池")
def pools(snapshot: Current, gacha: Gacha, page: Annotated[Pagination, Depends()],
          pool_type: str | None = None, is_available: bool | None = None) -> Result[PoolPage]:
    rows = [pool for pool in gacha.pools.values()
            if (pool_type is None or POOL_TYPES[pool.source.limit_pool] == pool_type)
            and (is_available is None or pool.available == is_available)]
    return Result(version=snapshot.version, data=PoolPage(
        **page.model_dump(), total=len(rows), gacha_version=gacha.version,
        items=[_info(snapshot, pool, gacha.version) for pool in rows[page.offset:page.offset + page.limit]],
    ))


@router.get("/pools/{pool_id}", summary="按 UUID 或旧编号获取各星级权重、排除项与配置诊断")
def detail(snapshot: Current, gacha: Gacha, pool: SelectedPool) -> Result[PoolDetail]:
    row = pool.source
    return Result(version=snapshot.version, data=PoolDetail(
        **_info(snapshot, pool, gacha.version).model_dump(),
        rules=pool.rules, issues=pool.issues,
        raw_rules={**row.rules, "limit_pool": row.limit_pool, "is_official": row.is_official,
                   "is_classicOnly": row.is_classicOnly},
        limited_ids=[i for i, r in gacha.by_id.items() if r.is_limited],
        unavailable_ids=[i for i, r in gacha.by_id.items() if r.is_unavailable],
        classic_ids=[op.id for op in snapshot.bundle.operators.values() if op.is_classic],
    ))


@router.get("/operators", summary="原始获取限制、游戏干员 ID 及未决关联")
def restrictions(snapshot: Current, gacha: Gacha) -> Result[Restrictions]:
    return Result(version=snapshot.version, data=Restrictions(
        gacha_version=gacha.version, items=gacha.restrictions, issues=gacha.issues,
    ))
