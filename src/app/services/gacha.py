"""旧版模拟寻访配置。与游戏 gacha_table 分开同步，只计算声明式候选集合。"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.app.cache_permissions import atomic_cache_write
from src.app.remote_download_manager import RemoteDownloadManager, RemoteDownloadRequest
from src.data.models.operator_catalog import OperatorCatalog

log = logging.getLogger(__name__)
SOURCE = "https://cdn.amiyabot.com/api/v1/gacha"
POOL_TYPES = ("standard", "limited", "joint", "frontier", "classic", "special")
BASE_RATES = {6: 0.02, 5: 0.08, 4: 0.50, 3: 0.40, 2: 0.0, 1: 0.0}
# 仅对旧服务的已核实记录纠正，不能用聊天别名或模糊搜索处理配置。
LEGACY_NAMES = {
    "车尼尔": ("char_4047_pianst", "车尔尼"),
    "阿米娅近卫": ("char_1001_amiya2", "阿米娅"),
    "麒麟X夜刀": ("char_1029_yato2", "麒麟R夜刀"),
}


def _weights(text: str | None):
    if not text:
        return
    for token in text.split(","):
        name, sep, weight = token.strip().partition("|")
        if not name.strip() or (sep and not re.fullmatch(r"[+-]?\d{1,8}", weight)):
            raise ValueError("无效的寻访权重")
        yield name.strip(), int(weight) if sep else 1


class LegacyPool(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    id: int = Field(gt=0)
    pool_uuid: str = Field(pattern=r"^[0-9a-fA-F]{32}$")
    pool_name: str = Field(min_length=1)
    pool_description: str
    pool_image: str | None
    limit_pool: int = Field(ge=0, le=5)
    is_classicOnly: bool
    is_official: bool
    pickup_6: str | None
    pickup_5: str | None
    pickup_4: str | None
    pickup_s: str | None

    @field_validator("pool_image")
    @classmethod
    def check_banner(cls, value):
        if value:
            url = urlsplit(value)
            if url.scheme != "https" or url.netloc != "media.prts.wiki" or not url.path.startswith("/"):
                raise ValueError("不支持的宣传图来源")
        return value

    @model_validator(mode="after")
    def check_rules(self):
        for key, value in self.rules.items():
            if value is None:
                continue
            if re.fullmatch(r"pickup_[1-6]_rate", key):
                if type(value) not in (float, int) or not 0 <= value <= 1:
                    raise ValueError("无效的 UP 比例")
            elif re.fullmatch(r"pickup_([1-6]|s(_[1-5])?)", key) and isinstance(value, str):
                list(_weights(value))
            else:
                raise ValueError(f"无法识别的卡池规则 {key}")
        return self

    @property
    def rules(self) -> dict:
        return {k: v for k, v in self.model_dump().items() if k.startswith("pickup_")}

    def rate(self, rarity: int) -> float:
        if rarity == 5 and self.limit_pool == 2:
            return 1
        rate = getattr(self, f"pickup_{rarity}_rate", None)
        if rate is not None:
            return rate
        if rarity == 6:
            return (0.5, 0.7, 1, 1, 1, 1)[self.limit_pool] if self.is_official else 0.7
        return 0.5 if rarity == 5 else 0


class LegacyRestriction(BaseModel):
    model_config = ConfigDict(strict=True)
    id: int = Field(gt=0)
    operator_name: str = Field(min_length=1)
    operator_type: int = Field(ge=0)


class SourceData(BaseModel):
    pools: list[LegacyPool] = Field(alias="Pool", min_length=1, max_length=5000)
    restrictions: list[LegacyRestriction] = Field(alias="OperatorConfig", min_length=1, max_length=5000)

    @model_validator(mode="after")
    def unique_ids(self):
        for rows, field in ((self.pools, "id"), (self.pools, "pool_uuid"), (self.restrictions, "id")):
            if len({getattr(row, field) for row in rows}) != len(rows):
                raise ValueError(f"重复的 {field}")
        return self


class Source(BaseModel):
    code: Literal[200]
    data: SourceData

    @property
    def version(self) -> str:
        raw = json.dumps(self.data.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()


class Issue(BaseModel):
    name: str
    field: str
    pool_id: str | None
    reason: str
    candidate_ids: list[str]
    affects_pool: bool


class Restriction(LegacyRestriction):
    operator_id: str | None
    is_limited: bool
    is_unavailable: bool


class RarityRule(BaseModel):
    rarity: int
    base_rate: float
    up_rate: float
    effective_up_rate: float | None
    up_weights: dict[str, int]
    special_weights: dict[str, int]
    fill_weights: dict[str, int]
    excluded_ids: list[str]
    candidate_ids: list[str]


@dataclass(frozen=True)
class Pool:
    source: LegacyPool
    classic: bool
    rules: list[RarityRule]
    issues: list[Issue]

    @property
    def available(self):
        return not any(i.affects_pool for i in self.issues) and all(
            r.candidate_ids for r in self.rules if r.base_rate
        )


@dataclass(frozen=True)
class GachaSnapshot:
    version: str
    pools: dict[str, Pool]
    restrictions: list[Restriction]
    by_id: dict[str, Restriction]
    issues: list[Issue]


def _resolve(catalog: OperatorCatalog, name: str, field: str, issues: list[Issue],
             pool_id: str | None = None, rarity: int | None = None) -> str | None:
    ids = catalog.names.get(name, [])
    # 旧限制表还列出了无法寻访的临时、预备干员。优先绑定独立干员（如暮落）。
    if not ids and not pool_id:
        ids = [oid for oid, entry in catalog.entries.items()
               if entry.kind in ("reserve", "temporary") and entry.op.name == name]
    if name in LEGACY_NAMES:
        oid, expected = LEGACY_NAMES[name]
        entry = catalog.entries.get(oid)
        if entry and entry.op.name == expected and entry.kind in ("operator", "form"):
            ids = list(dict.fromkeys([*ids, oid]))
        else:
            ids = []
    if len(ids) == 1 and (not rarity or catalog.entries[ids[0]].op.rarity == rarity):
        return ids[0]
    reason = "unmatched" if not ids else "ambiguous" if len(ids) > 1 else "rarity_mismatch"
    issue = Issue(name=name, field=field, pool_id=pool_id, reason=reason, candidate_ids=ids,
                  affects_pool=bool(pool_id or not ids or any(catalog.entries[i].playable for i in ids)))
    log.warning("旧版寻访配置关联失败 %s", issue.model_dump_json())
    issues.append(issue)
    return None


def _rarity_rule(pool: LegacyPool, catalog: OperatorCatalog, rarity: int,
                 fillers: list[str], playable: set[str], issues: list[Issue]) -> RarityRule:
    def resolve_weights(field):
        weights = Counter()
        for name, weight in _weights(getattr(pool, field, None)):
            oid = _resolve(catalog, name, field, issues, pool.pool_uuid, rarity)
            if oid:
                weights[oid] += weight
        return weights

    up = resolve_weights(f"pickup_{rarity}")
    special = resolve_weights("pickup_s" if rarity == 6 else f"pickup_s_{rarity}")
    # V6 中 UP 先占位，即使权重为零也不能再次进入填充组。特殊权重与基础 1 相加。
    fill = Counter(fillers)
    fill.update(special)
    rate = pool.rate(rarity)
    candidates = {oid for oid, w in up.items() if w > 0 and rate > 0}
    available_fill = {oid: w for oid, w in fill.items() if oid not in up and w > 0 and rate < 1}
    effective = rate if candidates and available_fill else 1 if candidates else 0 if available_fill else None
    if BASE_RATES[rarity]:
        candidates.update(available_fill)
    else:
        candidates.clear()
        effective = None
    return RarityRule(
        rarity=rarity, base_rate=BASE_RATES[rarity], up_rate=rate, effective_up_rate=effective,
        up_weights=up, special_weights=special, fill_weights=available_fill,
        excluded_ids=sorted((playable | up.keys() | fill.keys()) - candidates), candidate_ids=sorted(candidates),
    )


def compile_gacha(source: Source, catalog: OperatorCatalog) -> GachaSnapshot:
    restrictions, by_id, issues = [], {}, []
    for row in source.data.restrictions:
        oid = _resolve(catalog, row.operator_name, "operator_name", issues)
        limited = row.operator_type in (0, 1)
        rule = Restriction(**row.model_dump(), operator_id=oid, is_limited=limited, is_unavailable=not limited)
        restrictions.append(rule)
        if oid:
            if oid in by_id and by_id[oid].operator_type != row.operator_type:
                raise ValueError(f"冲突的干员获取限制 {oid}")
            by_id[oid] = rule
    fillers = {(classic, star): [] for classic in (False, True) for star in BASE_RATES}
    playable = {star: set() for star in BASE_RATES}
    for oid, entry in catalog.entries.items():
        if not entry.playable:
            continue
        op = entry.op
        playable[op.rarity].add(oid)
        if op.is_classic:
            fillers[True, op.rarity].append(oid)
        if oid not in by_id and not (op.is_classic and op.rarity >= 5):
            fillers[False, op.rarity].append(oid)

    pools = {}
    for row in source.data.pools:
        classic = row.is_classicOnly or row.limit_pool == 4
        diagnostics = issues.copy()
        rules = [_rarity_rule(row, catalog, star, fillers[classic, star], playable[star], diagnostics)
                 for star in BASE_RATES]
        pools[row.pool_uuid] = Pool(row, classic, rules, diagnostics)
    return GachaSnapshot(source.version, pools, restrictions, by_id, issues)


def pool_time(description: str, label: str) -> datetime | None:
    match = re.search(label + r"时间[：:]\s*(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", description)
    if match:
        try:
            return datetime.fromisoformat(match[1]).replace(tzinfo=timezone(timedelta(hours=8)))
        except ValueError:
            pass
    return None


class GachaRepository:
    """磁盘保留最后一次完整同步。切换游戏资源后用新索引重新绑定，不污染旧请求。"""

    def __init__(self, root: Path):
        self.path = root / "runtime" / "gacha.json"
        self._lock = Lock()
        self._sync_lock = asyncio.Lock()
        self._source: Source | None = None
        self._catalog: OperatorCatalog | None = None
        self._snapshot: GachaSnapshot | None = None

    def get(self, catalog: OperatorCatalog) -> GachaSnapshot | None:
        with self._lock:
            if self._source is not None and self._catalog is not catalog:
                self._snapshot = compile_gacha(self._source, catalog)
                self._catalog = catalog
            return self._snapshot

    def _publish(self, raw: bytes, catalog: OperatorCatalog, persist: bool) -> None:
        source = Source.model_validate_json(raw)
        snapshot = compile_gacha(source, catalog)
        if persist:
            if not any(pool.available for pool in snapshot.pools.values()):
                current = self.get(catalog)
                if current and any(pool.available for pool in current.pools.values()):
                    raise ValueError("新配置没有可用卡池，拒绝覆盖现有配置")
            atomic_cache_write(self.path, raw)
        with self._lock:
            self._source, self._catalog, self._snapshot = source, catalog, snapshot
        log.info("模拟卡池已就绪 version=%s pools=%d restrictions=%d",
                 snapshot.version, len(snapshot.pools), len(snapshot.restrictions))

    def restore(self, catalog: OperatorCatalog) -> None:
        try:
            self._publish(self.path.read_bytes(), catalog, False)
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("无法加载模拟卡池缓存")

    async def sync(self, manager: RemoteDownloadManager, catalog: OperatorCatalog) -> bool:
        async with self._sync_lock:
            try:
                response = await manager.download(RemoteDownloadRequest(
                    url=SOURCE, timeout_seconds=15, max_bytes=2 * 1024 * 1024,
                    allowed_hosts=frozenset({"cdn.amiyabot.com"}), allow_redirects=False,
                    allowed_content_types=frozenset({"application/json", "text/json", "text/plain"}),
                ))
                await asyncio.to_thread(self._publish, response.payload, catalog, True)
                return True
            except Exception:
                log.exception("模拟卡池同步失败，保留上一份有效配置")
                return False
