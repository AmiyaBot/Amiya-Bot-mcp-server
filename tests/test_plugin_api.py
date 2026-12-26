"""Stellar 插件 HTTP 契约。使用实际活动资源和隔离缓存，不连接外部站点。"""
from __future__ import annotations

import asyncio
from dataclasses import replace
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from src.adapters.http.app import register_public_api
from src.app.card_fileservier import register_cardserver_asgi
from src.app.config import Config
from src.app.remote_download_manager import RemoteDownloadManager, RemoteDownloadResult
from src.app.resource_releases import read_active_release
from src.app.services.gacha import GachaRepository, SOURCE
from src.app.services.search_aliases import SearchAliasSnapshot
from src.app.static_media import StaticCacheControlMiddleware
from src.data.repository.bundle.bundle_builder import load_bundle_from_disk

ROOT = Path(__file__).resolve().parents[1]
AMIYA = "char_002_amiya"
GUARD = "char_1001_amiya2"
MEDIC = "char_1037_amiya3"
OP = f"/api/v1/operators/{AMIYA}"
SUMMARY = "/api/v1/operators/summary"
POOLS = "/api/v1/gacha/pools"


def source():
    pools = []
    for i, (kind, up, five) in enumerate([
        (0, "阿斯卡纶,阿斯卡纶|2,维娜·维多利亚", "火哨"),
        (1, "年", "火哨"), (4, "能天使", "德克萨斯"), (2, "能天使,银灰", "德克萨斯,火哨"),
        (0, "银灰", "德克萨斯"), (3, "银灰", "火哨"),
    ], 1):
        pools.append({
            "id": i, "pool_uuid": f"{i:032x}", "pool_name": f"模拟池{i}", "limit_pool": kind,
            "pool_description": "(开放时间：2026-01-01 04:00:00)",
            "pool_image": "https://media.prts.wiki/path/中文 图片.png",
            "is_classicOnly": i == 5, "is_official": True, "pickup_6": up, "pickup_5": five,
            "pickup_4": "", "pickup_s": "维什戴尔|-1,年|5" if i == 1 else "",
        })
    names = [("阿米娅", 2), ("阿米娅近卫", 2), ("麒麟X夜刀", 1), ("车尼尔", 5),
             ("年", 0), ("暮落", 8), ("车尔尼", 5), ("Sharp", 8)]
    return {"code": 200, "data": {"Pool": pools, "OperatorConfig": [
        {"id": i, "operator_name": name, "operator_type": kind} for i, (name, kind) in enumerate(names, 1)
    ]}}


def sound():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as file:
        file.setparams((1, 2, 8000, 0, "NONE", ""))
        file.writeframes(bytes(1600))
    return stream.getvalue()


class Downloads(RemoteDownloadManager):
    def __init__(self):
        super().__init__()
        self.config = source()
        self.calls = []
        self.fail = None

    async def download(self, request):
        self.calls.append(request.url)
        assert not request.allow_redirects
        if self.fail:
            raise self.fail
        if request.url == SOURCE:
            return RemoteDownloadResult(json.dumps(self.config).encode(), "application/json", request.url)
        if request.url.startswith("https://torappu.prts.wiki/assets/audio/"):
            assert request.allowed_hosts == {"torappu.prts.wiki"}
            return RemoteDownloadResult(sound(), "audio/wav", request.url)
        assert request.allowed_hosts == {"media.prts.wiki"}
        stream = io.BytesIO()
        Image.new("RGB", (200, 120)).save(stream, "PNG")
        return RemoteDownloadResult(stream.getvalue(), "image/png", request.url)


@pytest.fixture(scope="module")
def bundle():
    cfg = Config(ROOT, ROOT / "resources", GameDataRepo="local-test")
    return load_bundle_from_disk(cfg, version="fixture", resource_root=read_active_release(cfg).root)


@pytest.fixture
def client(bundle, tmp_path):
    app = FastAPI()
    cfg = Config(ROOT, tmp_path, BaseUrl="http://testserver")
    register_cardserver_asgi(app, cfg=cfg)
    register_public_api(app)
    app.add_middleware(StaticCacheControlMiddleware)
    downloads = Downloads()
    repo = GachaRepository(tmp_path)
    assert asyncio.run(repo.sync(downloads, bundle.operator_catalog))
    downloads.calls.clear()
    app.state.ctx = SimpleNamespace(
        cfg=cfg, download_manager=downloads, gacha_repository=repo,
        data_repository=SimpleNamespace(get_bundle=lambda: bundle, is_ready=lambda: True,
                                        get_resource_root=lambda: bundle.resource_root),
        search_alias_repository=SimpleNamespace(get_snapshot=lambda: SearchAliasSnapshot({
            "小羊": ("艾雅法拉",), "双名": ("银灰", "艾雅法拉"), "别称": ("小羊",),
            "互指": ("循环",), "循环": ("互指",),
        })),
    )
    with TestClient(app) as test_client:
        yield test_client


def data(client, path, **params):
    result = client.get(path, params=params)
    assert result.status_code == 200, result.text
    assert result.headers["x-data-version"] == result.json()["version"]
    return result.json()["data"]


def test_roster_paging_filters_and_detail(client):
    roster = data(client, SUMMARY, limit=1000)
    by_id = {item["id"]: item for item in roster["items"]}
    assert roster["total"] == len(by_id) > 400
    assert all(oid.startswith("char_") for oid in by_id)
    assert {r["kind"] for r in by_id.values()} == {"operator", "temporary", "reserve", "form"}
    assert by_id["char_504_rguard"]["kind"] == "reserve"
    assert not by_id["char_512_aprot"]["is_playable"]
    assert by_id["char_4025_aprot2"]["is_playable"]
    assert by_id["char_1028_texas2"]["original_operator_id"] == "char_102_texas"
    assert by_id["char_1028_texas2"]["is_alter"]
    assert set(by_id[AMIYA]["form_ids"]) == {AMIYA, GUARD, MEDIC}
    assert [by_id[k]["profession"] for k in (AMIYA, GUARD, MEDIC)] == ["CASTER", "WARRIOR", "MEDIC"]
    assert by_id[GUARD]["base_operator_id"] == AMIYA and not by_id[GUARD]["is_obtainable"]
    for oid in (AMIYA, GUARD, MEDIC, "char_2014_nian", "char_172_svrash"):
        row = by_id[oid]
        detail = data(client, "/api/v1/operators/" + oid)
        assert row["name"] == detail["名称"]["中文名"]
        assert row["profession_name"] == detail["分类"]["职业"]
        assert row["rarity"] == detail["分类"]["稀有度"]["星级"]
        assert row["is_limited"] == detail["分类"]["状态标记"]["限定干员"]
        assert row["is_unavailable"] == detail["分类"]["状态标记"]["当前不可获取"]
        assert row["illustrator"] == detail["基础档案"]["画师"]
    assert data(client, SUMMARY, limit=1, offset=1)["items"] == roster["items"][1:2]
    rows = data(client, SUMMARY, rarity=5, profession="CASTER", is_obtainable=True)["items"]
    assert rows and all(r["rarity"] == 5 and r["profession"] == "CASTER" and r["is_playable"] for r in rows)
    assert not client.app.state.ctx.download_manager.calls
    assert client.get(SUMMARY, params={"limit": 1001}).status_code == 422
    assert client.get(SUMMARY, params={"rarity": 0}).status_code == 422


def test_strict_resolution(client):
    def resolve(name):
        return data(client, "/api/v1/operators/resolve", name=name)

    for name in ("阿米娅", "Amiya", "Ｒ００１", AMIYA):
        match = resolve(name)
        assert match["operator_id"] == AMIYA and match["candidates"][0]["match_type"] == "exact"
    for name in ("小羊", "别称"):
        match = resolve(name)
        assert match["operator_id"] == "char_180_amgoat" and match["candidates"][0]["match_type"] == "alias"
    ambiguous = resolve("双名")
    assert ambiguous["status"] == "ambiguous" and len(ambiguous["candidates"]) == 2
    assert ambiguous["operator_id"] is None
    for word in ("互指", "小羔", "今天也想抽小羊", "阿米娅！"):
        assert resolve(word)["status"] == "not_found" and resolve(word)["candidates"] == []


def test_discovery_and_real_static_files(client, monkeypatch, bundle):
    ctx = client.app.state.ctx
    row = data(client, OP + "/assets")
    assert not ctx.download_manager.calls
    assert "%231" in row["avatar_url"]
    assert "%5B3%5D" in row["skills"][0]["icon_url"]
    assert any("%40" in s["portrait_url"] for s in row["skins"] if s["portrait_url"])
    assert {s["form_id"] for s in row["skins"]} == {AMIYA, GUARD, MEDIC}
    assert {s["form_id"] for s in row["skills"]} == {AMIYA, GUARD, MEDIC}
    assert row["materials"] and row["icons"]["potential"]
    assert row["icons"]["profession"] is None
    for link in (row["avatar_url"], row["portrait_url"], row["skills"][0]["icon_url"],
                 row["icons"]["potential"], row["illustration_url"], row["illustration_url"] + "?w=96",
                 data(client, POOLS + "/1")["banner_url"]):
        response = client.get(link)
        assert response.status_code == 200 and response.headers["content-type"].startswith("image/")
        with Image.open(io.BytesIO(response.content)) as image:
            image.verify()
            if "?w=" in link:
                assert image.width == 96
        assert "last-modified" in response.headers and "cache-control" in response.headers
        assert client.get(link, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    assert len(ctx.download_manager.calls) == 2
    monkeypatch.setattr(ctx.cfg, "BaseUrl", "https://example.test/prefix/")
    monkeypatch.setitem(bundle.operator_catalog.images, ("avatar", row["default_skin_id"]), "中文 #@ [].png")
    assert data(client, OP + "/assets")["avatar_url"] == (
        "https://example.test/prefix/game-assets/avatar/%E4%B8%AD%E6%96%87%20%23%40%20%5B%5D.png")
    monkeypatch.delitem(bundle.operator_catalog.images, ("avatar", row["default_skin_id"]))
    assert data(client, OP + "/assets")["avatar_url"] is None
    for path in ("/api/v1/illustrations/..%2Fconfig.json", "/api/v1/illustrations/*", OP + "/voices/x/audio?language_id=JP"):
        assert client.get(path).status_code == 404
    assert len(ctx.download_manager.calls) == 2


def test_handbook_variants_and_missing(client, bundle, monkeypatch):
    rows = data(client, OP + "/stories")["items"]
    assert len(rows) >= 8 and rows[0]["title"] == "基础档案"
    assert len({s["id"] for s in rows}) == len(rows)
    books = bundle.tables["gamedata"]["handbook_info_table"]["handbookDict"]
    monkeypatch.setitem(books, AMIYA, {"storyTextAudio": [{"storyTitle": "特别记录", "stories": [
        {"storyText": "<@x>第一行</>\n第二行", "unLockType": "AWAKE"},
        {"storyText": "形态", "patchIdList": [GUARD]},
    ]}]})
    special = data(client, f"/api/v1/operators/{GUARD}/stories")["items"]
    assert special[0]["raw_text"].startswith("<@") and special[0]["text"] == "第一行\n第二行"
    assert special[0]["unlock_type"] == "AWAKE" and special[0]["type"] == "special"
    assert special[1]["form_ids"] == [GUARD] and special[1]["variant_index"] == 1
    monkeypatch.delitem(books, AMIYA)
    assert data(client, OP + "/stories") == {"operator_id": AMIYA, "handbook_id": AMIYA, "items": []}


def test_voice_text_audio_range_and_failure(client):
    download = client.app.state.ctx.download_manager
    path = OP + "/voices"
    lines = data(client, path)["items"]
    assert {v["language_id"] for v in lines} >= {"JP", "EN", "KR", "CN_MANDARIN"}
    special = data(client, "/api/v1/operators/char_113_cqbw/voices", skin_id="char_113_cqbw@epoque#7", language_id="JP")["items"]
    assert special and all(v["skin_id"] == "char_113_cqbw@epoque#7" and v["form_id"] == "char_113_cqbw" for v in special)
    dialect = data(client, "/api/v1/operators/char_308_swire/voices", language_id="CN_TOPOLECT")["items"]
    assert dialect and "TOPOLECT" in dialect[0]["voice_id"]
    assert not download.calls and all(not v["audio_url"] and not v["audio_available"] for v in lines)
    assert client.get(path, params={"resolve_audio": True}).status_code == 422
    params = {"language_id": "JP", "voice_id": AMIYA + "_CN_001", "resolve_audio": True}
    download.fail = HTTPError("test", 404, "missing", {}, None)
    missing = data(client, path, **params)["items"][0]
    assert missing["text"] and not missing["audio_url"] and missing["audio_status"] == "missing"
    assert client.get(missing["audio_fetch_url"]).status_code == 404
    download.fail = None
    result = data(client, path, **params)["items"][0]
    assert result["duration"] == 0.1 and result["audio_available"] and result["mime_type"] == "audio/wav"
    assert result["audio_url"] == missing["audio_fetch_url"]
    assert download.calls[-1].endswith("/voice/char_002_amiya/cn_001.wav")
    download.calls.clear()
    streamed = client.get(result["audio_url"])
    assert streamed.content == sound() and streamed.headers["content-type"] == "audio/wav"
    assert client.get(result["audio_url"], headers={"Range": "bytes=0-3"}).content == b"RIFF"
    assert client.get(result["audio_url"], headers={"If-None-Match": streamed.headers["etag"]}).status_code == 304
    assert not download.calls
    assert client.get(result["audio_url"].replace(AMIYA + "_CN", "other_CN")).status_code == 404


def test_pool_types_weights_restrictions_and_corrections(client):
    pools = data(client, POOLS, limit=1000)["items"]
    assert len(pools) == 6 and all(p["is_available"] for p in pools)
    assert [p["legacy_id"] for p in data(client, POOLS, pool_type="joint")["items"]] == [4]
    assert pools[1]["is_limited"] and pools[2]["is_classic"] and pools[4]["is_classic"]
    assert pools[0]["start_at"] == "2026-01-01T04:00:00+08:00" and pools[0]["end_at"] is None
    standard = data(client, POOLS + "/1")
    assert standard == data(client, POOLS + "/" + pools[0]["id"])
    rules = {r["rarity"]: r for r in standard["rules"]}
    six = rules[6]
    assert six["up_rate"] == 0.5 and six["base_rate"] == 0.02
    assert six["up_weights"] == {"char_4132_ascln": 3, "char_1019_siege2": 1}
    assert not (set(six["up_weights"]) & set(six["fill_weights"]))
    assert six["special_weights"] == {"char_1035_wisdel": -1, "char_2014_nian": 5}
    assert six["fill_weights"]["char_2014_nian"] == 5
    assert "char_1035_wisdel" in six["excluded_ids"] and "char_1035_wisdel" not in six["candidate_ids"]
    assert "char_172_svrash" not in six["candidate_ids"]
    assert AMIYA not in rules[5]["candidate_ids"] and GUARD not in rules[5]["candidate_ids"]
    assert not rules[2]["candidate_ids"] and not rules[1]["candidate_ids"]
    limited = data(client, POOLS + "/2")["rules"][0]
    assert limited["up_rate"] == 0.7 and "char_2014_nian" in limited["candidate_ids"]
    assert data(client, POOLS + "/3")["rules"][0]["candidate_ids"] == ["char_103_angel"]
    assert data(client, POOLS + "/5")["rules"][0]["fill_weights"]
    joint = data(client, POOLS + "/4")
    assert joint["is_joint"]
    for rule in joint["rules"][:2]:
        assert rule["up_rate"] == 1 and not rule["fill_weights"]
        assert set(rule["candidate_ids"]) == set(rule["up_weights"])
    assert data(client, POOLS + "/6")["rules"][0]["up_rate"] == 1
    config = data(client, "/api/v1/gacha/operators")
    by_name = {r["operator_name"]: r["operator_id"] for r in config["items"]}
    assert by_name["车尼尔"] == by_name["车尔尼"] == "char_4047_pianst"
    assert by_name["阿米娅近卫"] == GUARD and by_name["麒麟X夜刀"] == "char_1029_yato2"
    assert by_name["暮落"] == "char_4025_aprot2" and by_name["Sharp"] is None
    assert config["issues"][0]["reason"] == "ambiguous" and not config["issues"][0]["affects_pool"]
    assert client.get(POOLS + "/unknown").status_code == 404


def test_reload_keeps_valid_cache_and_reports_bad_names(client, bundle, caplog):
    ctx = client.app.state.ctx
    repo, manager, index = ctx.gacha_repository, ctx.download_manager, bundle.operator_catalog
    first = data(client, POOLS)
    manager.fail = TimeoutError()
    assert not asyncio.run(repo.sync(manager, index))
    manager.fail = None
    invalid, forbidden, broken = source(), source(), source()
    invalid["data"]["Pool"][0]["pickup_s"] = "年|error"
    forbidden["data"]["Pool"][0]["pool_image"] = "https://example.org/other.png"
    broken["data"]["OperatorConfig"][0]["operator_name"] = "未知干员"
    for payload in ({"code": 404}, {"code": 200, "data": {"Pool": [], "OperatorConfig": []}}, invalid, forbidden, broken):
        manager.config = payload
        assert not asyncio.run(repo.sync(manager, index))
        assert data(client, POOLS) == first
    restored = GachaRepository(ctx.cfg.ResourcePath)
    ctx.gacha_repository = restored
    assert client.get(POOLS).status_code == 503
    assert data(client, SUMMARY, limit=1)["items"][0]["is_unavailable"] is None
    restored.restore(index)
    assert data(client, POOLS) == first
    manager.config = source()
    manager.config["data"]["Pool"][0]["pickup_6"] = "未收录名称|3,阿米娅"
    assert asyncio.run(restored.sync(manager, index))
    pool = data(client, POOLS + "/1")
    assert not pool["is_available"] and pool["raw_rules"]["pickup_6"] == "未收录名称|3,阿米娅"
    assert [i["reason"] for i in pool["issues"] if i["affects_pool"]] == ["unmatched", "rarity_mismatch"]
    assert "未收录名称" in caplog.text and data(client, POOLS + "/2")["is_available"]


def test_snapshot_swap_rebinds_names_without_refetch(client, bundle):
    ctx = client.app.state.ctx
    first = bundle.operator_catalog
    changed = replace(first, names={**first.names, "阿斯卡纶": ["char_4132_ascln", "char_1019_siege2"]})
    new_bundle = replace(bundle, operator_catalog=changed, version="second")
    calls = []

    def rotating():
        calls.append(1)
        return bundle if len(calls) == 1 else new_bundle

    ctx.data_repository.get_bundle = rotating
    original = client.get(POOLS + "/1")
    assert len(calls) == 1 and original.json()["data"]["is_available"]
    current = client.get(POOLS + "/1", headers={"If-None-Match": original.headers["etag"]})
    assert len(calls) == 2 and current.headers["x-data-version"] == "second"
    assert not current.json()["data"]["is_available"]
    issue = current.json()["data"]["issues"][-1]
    assert issue["reason"] == "ambiguous" and len(issue["candidate_ids"]) == 2
    assert ctx.gacha_repository.get(first).pools[f"{1:032x}"].available
    assert not ctx.download_manager.calls


def test_cache_contract_independent_versions_and_schema(client, bundle):
    ctx = client.app.state.ctx
    paths = data(client, "/api/v1/capabilities")
    assert paths["capabilities"]["gacha_pools"] and paths["capabilities"]["operator_summary"]
    assert {"EN", "KR", "JP", "CN_MANDARIN"} <= paths["voice_languages"].keys()
    schema = client.get("/api/v1/openapi.json").json()
    assert schema["info"]["version"] == paths["api_version"]
    assert {SUMMARY, POOLS, "/api/v1/operators/{operator_id}/voices/{voice_id}/audio",
            "/api/v1/illustrations/{skin_id}"} <= schema["paths"].keys()
    path = "/api/v1/version"
    original = client.get(path, headers={"Accept-Encoding": "gzip"})
    before = original.json()["data"]
    assert original.headers["content-encoding"] == "gzip" and original.headers["vary"] == "Accept-Encoding"
    for endpoint in (path, SUMMARY, OP + "/assets", OP + "/stories", OP + "/voices", POOLS):
        response = client.get(endpoint)
        assert response.headers["cache-control"] == "public, no-cache"
        conditional = client.get(endpoint, headers={"If-None-Match": response.headers["etag"]})
        assert conditional.status_code == 304 and not conditional.content
    assert client.get(OP).headers["cache-control"] == "no-store"
    assert client.get(SUMMARY, headers={"Accept-Encoding": "gzip;q=0,identity;q=0"}).status_code == 406
    identity = client.get(path, headers={"Accept-Encoding": "identity"})
    assert identity.json() == original.json() and identity.headers["etag"] != original.headers["etag"]
    ctx.search_alias_repository.get_snapshot = lambda: SearchAliasSnapshot({"小羊": ("银灰",)})
    second = client.get(path, headers={"If-None-Match": original.headers["etag"]})
    after = second.json()["data"]
    assert after["alias_version"] != before["alias_version"] and after["gacha_version"] == before["gacha_version"]
    ctx.download_manager.config["data"]["Pool"][0]["pickup_6_rate"] = 0.8
    assert asyncio.run(ctx.gacha_repository.sync(ctx.download_manager, bundle.operator_catalog))
    last = client.get(path, headers={"If-None-Match": second.headers["etag"]}).json()["data"]
    assert last["gacha_version"] != before["gacha_version"] and last["game_version"] == before["game_version"]
    assert data(client, POOLS + "/1")["rules"][0]["up_rate"] == 0.8
