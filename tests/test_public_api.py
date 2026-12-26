"""公开数据接口验收。原始数据使用独立小快照，结构化查询使用实际游戏表。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.adapters.cmd.cmd_tools.operator import cmd_glossary, cmd_operator_skill
from src.adapters.http.app import register_public_api
from src.app.config import Config
from src.app.resource_releases import read_active_release
from src.app.services.resource_update import perform_resource_update
from src.data.loader._git_gamedata_maintainer import GitGameDataMaintainer, PreparedResourceRelease
from src.data.repository.bundle.bundle_builder import load_bundle_from_disk
from src.data.repository.bundle.bundle_validation import GAMEDATA_TABLE_SPECS
from src.data.repository.bundle.public_data import build_public_data
from src.data.repository.data_repository import DataRepository
from src.entrypoints.uvicorn_host import create_app


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = {"Origin": "https://consumer.example"}


def _repository(bundle):
    return SimpleNamespace(is_ready=lambda: True, get_bundle=lambda: bundle)


def _raw_snapshot(root: Path, version: str):
    root.mkdir()
    for path in ("excel/sample.json", "levels/例子/level#1.json", "buff_table.json"):
        file = root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(json.dumps({"version": version}), encoding="utf-8")
    return SimpleNamespace(version=version, public_data=build_public_data(root, version))


@pytest.fixture
def raw(tmp_path):
    app = create_app(Config(ROOT, tmp_path, GameDataRepo="local-test"))
    first = _raw_snapshot(tmp_path / "first", "one")
    app.state.ctx = SimpleNamespace(data_repository=_repository(first))
    return TestClient(app)


def test_manifest_matches_public_bytes_and_cors(raw):
    resp = raw.get("/manifest.json", headers=ORIGIN)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "*"
    assert {"ETag", "X-Data-Version"} <= set(resp.headers["access-control-expose-headers"].split(", "))
    assert resp.headers["x-data-version"] == "one"
    manifest = resp.json()
    assert set(manifest) == {"version", "updatedAt", "files"}
    assert manifest["version"] == "one"
    assert set(manifest["files"]) == {"excel/sample.json", "levels/例子/level#1.json", "buff_table.json"}
    for path, info in manifest["files"].items():
        response = raw.get("/" + quote(path))
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {"version": "one"}
        assert info == {"size": len(response.content), "sha256": hashlib.sha256(response.content).hexdigest()}


@pytest.mark.parametrize("path", ["/manifest.json", "/excel/sample.json"])
def test_conditional_downloads_obey_content_negotiation(raw, path):
    gzip_headers = {"Accept-Encoding": "br, gzip"}
    plain_headers = {"Accept-Encoding": "gzip;q=0, *;q=1"}
    compressed = raw.get(path, headers=gzip_headers)
    plain = raw.get(path, headers=plain_headers)
    assert compressed.content == plain.content
    assert compressed.headers["content-encoding"] == "gzip"
    assert "content-encoding" not in plain.headers
    assert plain.headers["etag"] != compressed.headers["etag"]
    assert plain.headers["content-length"] == str(len(plain.content))
    for response, headers in ((compressed, gzip_headers), (plain, plain_headers)):
        assert response.headers["cache-control"] == "public, no-cache"
        assert "Accept-Encoding" in response.headers["vary"]
        head = raw.head(path, headers=headers)
        assert head.status_code == 200 and not head.content
        assert head.headers["content-length"] == response.headers["content-length"]
        assert head.headers["etag"] == response.headers["etag"]
        for tag in ("*", '"old", W/' + response.headers["etag"]):
            cached = raw.get(path, headers={**headers, "If-None-Match": tag})
            assert cached.status_code == 304 and not cached.content
            assert cached.headers["etag"] == response.headers["etag"]
            assert "Accept-Encoding" in cached.headers["vary"]
    mismatch = raw.get(path, headers={**gzip_headers, "If-None-Match": plain.headers["etag"]})
    assert mismatch.status_code == 200
    assert raw.get(path, headers={"Accept-Encoding": "identity;q=0,gzip;q=0"}).status_code == 406


def test_update_switches_files_and_manifest_together_and_rejects_invalid_snapshot(raw, tmp_path):
    paths = ["/manifest.json", "/excel/sample.json"]
    before = {path: raw.get(path) for path in paths}
    (tmp_path / "first/excel/sample.json").write_text("broken")
    with pytest.raises(ValueError, match="sample.json"):
        build_public_data(tmp_path / "first", "bad")
    for path in paths:
        assert raw.get(path).content == before[path].content
    raw.app.state.ctx.data_repository = _repository(_raw_snapshot(tmp_path / "second", "two"))
    for path in paths:
        result = raw.get(path, headers={"If-None-Match": before[path].headers["etag"]})
        assert result.status_code == 200
        assert result.json()["version"] == result.headers["x-data-version"] == "two"
        assert result.headers["etag"] != before[path].headers["etag"]
    assert raw.get("/one/excel/sample.json").status_code == 404


def test_public_file_allowlist_and_no_filesystem_lookup(raw, tmp_path):
    folder = tmp_path / "first"
    private = tmp_path / "private.json"
    private.write_text('{"secret": true}')
    (folder / "excel/link.json").symlink_to(private)
    (folder / "levels/link").symlink_to(tmp_path, target_is_directory=True)
    for name in ("settings.json", "excel/.secret.json", "excel/foo.py", "excel/data_version.txt",
                 "scripts/example.json", "excel/.git/config.json"):
        file = folder / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(private.read_bytes())
    data = build_public_data(folder, "test")
    assert set(data.files) == {"excel/sample.json", "levels/例子/level#1.json", "buff_table.json"}
    for path in ("excel/link.json", "levels/link/private.json", "excel/%2e%2e%2fprivate.json",
                 "excel/.git/config.json", "excel/foo.py", "excel/data_version.txt"):
        resp = raw.get("/" + path)
        assert resp.status_code == 404 and resp.headers["cache-control"] == "no-store"
        assert "secret" not in resp.text
    assert raw.post("/excel/sample.json").status_code in (404, 405)


def test_bad_candidate_cannot_replace_live_data(raw, tmp_path, monkeypatch):
    cfg = Config(tmp_path, tmp_path / "published", GameDataRepo="local-test")

    def update(version, content):
        transaction = tmp_path / version
        root = transaction / "release"
        for name, folder in GAMEDATA_TABLE_SPECS:
            file = root / "gamedata" / folder / f"{name}.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            sample = {"char_sample": {"name": version}} if name == "character_table" else {"fixture": {}}
            file.write_text(json.dumps(sample))
        (root / "gamedata/excel/sample.json").write_text(content)
        candidate = PreparedResourceRelease(version, root, transaction, version, None, "updated", "test")
        monkeypatch.setattr(GitGameDataMaintainer, "prepare_release", lambda self, **kwargs: candidate)
        return perform_resource_update(cfg, "test")

    first = update("one", '{"version": "one"}')
    assert first.ok, first.message
    assert first.bundle.public_data is not None
    repository = DataRepository(cfg)
    repository._publish_bundle(repository._load_bundle())
    raw.app.state.ctx.data_repository = repository
    failure = update("bad", '{"x": NaN}')
    assert not failure.ok and "sample.json" in failure.message
    assert read_active_release(cfg).version == "one"
    assert raw.get("/manifest.json").json()["version"] == "one"
    assert raw.get("/excel/sample.json").json()["version"] == "one"
    assert _data(raw, "operators")["items"][0]["name"] == "one"
    second = update("two", '{"version": "two"}')
    assert second.ok, second.message
    assert raw.get("/manifest.json").json()["version"] == "one"
    repository._publish_bundle(second.bundle)
    assert raw.get("/manifest.json").json()["version"] == "two"
    assert raw.get("/excel/sample.json").json()["version"] == "two"
    assert _data(raw, "operators")["items"][0]["name"] == "two"


def test_public_schema_available_while_loading_and_excludes_management(raw):
    raw.app.state.ctx = None
    for path in ("/manifest.json", "/levels/abc.json", "/api/v1/operators", "/api/v1/search?q=x"):
        resp = raw.get(path)
        assert resp.status_code == 503 and resp.headers["cache-control"] == "no-store"
    schema = raw.get("/api/v1/openapi.json").json()
    assert {"/manifest.json", "/excel/{filename}", "/levels/{filename}", "/api/v1/search",
            "/api/v1/operators/{operator_id}/skills"} <= schema["paths"].keys()
    assert not any(p.startswith(("/rest", "/mcp", "/health")) for p in schema["paths"])
    assert "/rest/status" in raw.get("/openapi.json").json()["paths"]
    assert "access-control-allow-origin" in raw.get("/api/v1/openapi.json", headers=ORIGIN).headers
    assert "access-control-allow-origin" not in raw.get("/api/v1/openapi.json").headers


@pytest.fixture(scope="module")
def real():
    cfg = Config(ROOT, ROOT / "resources", GameDataRepo="local-test", BaseUrl="https://example.test/")
    release = read_active_release(cfg)
    bundle = load_bundle_from_disk(cfg, version="fixture", resource_root=release.root)
    app = FastAPI()
    register_public_api(app)
    # 不提供任何卡片服务、浏览器、下载管理器或图片缓存。
    app.state.ctx = SimpleNamespace(cfg=cfg, data_repository=_repository(bundle))
    with TestClient(app) as client:
        yield client


def _data(client, path):
    response = client.get("/api/v1/" + path)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["version"] == response.headers["x-data-version"]
    for key in ("card_image_url", "image_path", "card_url", "data:image/", "file://"):
        assert key not in response.text
    return payload["data"]


def test_typed_query_endpoints_share_structured_data(real, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("纯数据查询不应读取卡片素材")

    for source in ("operator.build_skill_icon_data", "operator_material.build_material_icon_data",
                   "operator_module.build_material_icon_data", "operator.build_operator_template_bg_data"):
        monkeypatch.setattr("src.domain.services." + source, forbidden)
    match = _data(real, "search?q=阿米娅&limit=1")["items"]
    assert match == [{"id": "char_002_amiya", "name": "阿米娅", "type": "干员"}]
    op = "operators/" + match[0]["id"]
    assert _data(real, op)["名称"]["中文名"] == "阿米娅"
    skills = _data(real, op + "/skills")["技能"]
    assert len(skills) == 3 and skills[0]["等级"][9]["游戏内等级"] == "专精三"
    assert _data(real, op + "/materials")["精英化材料"][0]["材料"]
    assert _data(real, "operators/char_172_svrash/modules")["模组"]
    assert _data(real, "operators/char_285_medic2/skills")["技能"] == []
    skins = _data(real, op + "/skins")["skins"]
    assert _data(real, "skins/" + quote(skins[0]["id"]))["operator_id"] == match[0]["id"]
    token = _data(real, "tokens/token_10002_kalts_mon3tr")
    assert token["所属干员"]["id"] == "char_003_kalts"
    assert _data(real, "materials/30013")["recipe"][0]["name"] == "固源岩"
    assert _data(real, "stages/main_08-17")["enemies"]
    assert _data(real, "enemies/enemy_1007_slime")["attributes"][1]["max_hp"] == 2050
    assert _data(real, "integrated-strategy/items/rogue_3_totem_R_L1")["type"] == "密文板"
    assert set(_data(real, "glossary?q=攻击力")) == {"攻击力"}
    assert "信赖" in _data(real, "glossary")
    assert "输出" in _data(real, "recruit")["available_tags"]
    groups = _data(real, "recruit?tags=高资&tags=输出")["groups"]
    assert groups and all(op["operator_rarity"] >= 4 for g in groups for op in g["operators"])


def test_operator_response_binds_one_snapshot(real, monkeypatch):
    repository = real.app.state.ctx.data_repository
    original = repository.get_bundle()
    calls = []

    def snapshot():
        calls.append(original.version)
        return original

    monkeypatch.setattr(repository, "get_bundle", snapshot)
    assert _data(real, "operators/char_003_kalts")["召唤物"]["列表"]
    assert calls == [original.version]


def test_cli_json_matches_http_without_rendering(real):
    ctx = SimpleNamespace(data_repository=real.app.state.ctx.data_repository, output_format="json")
    skills = json.loads(asyncio.run(cmd_operator_skill(ctx, "阿米娅")))
    assert skills["data"] == _data(real, "operators/char_002_amiya/skills")
    glossary = json.loads(asyncio.run(cmd_glossary(ctx, "攻击力")))
    assert glossary["data"] == _data(real, "glossary?q=攻击力")
    ctx.output_format = "markdown"
    assert "📌 攻击力" in asyncio.run(cmd_glossary(ctx, "攻击力"))


@pytest.mark.parametrize("name", ["operators", "materials", "enemies", "stages", "integrated-strategy/items"])
def test_paged_lists(real, name):
    first = _data(real, name + "?limit=2")
    second = _data(real, name + "?limit=1&offset=1")
    assert first["total"] == second["total"] > 2
    assert first["items"][1:] == second["items"]
    assert _data(real, name + "?offset=" + str(first["total"]))["items"] == []


@pytest.mark.parametrize("path", ["operators/char_002", "operators/unknown/skills", "materials/unknown",
    "stages/unknown", "enemies/unknown", "skins/unknown", "tokens/unknown",
    "autochess/bonds/unknown", "autochess/strategies/unknown", "integrated-strategy/items/unknown"])
def test_unknown_ids_are_not_fuzzy_matched(real, path):
    response = real.get("/api/v1/" + path)
    assert response.status_code == 404 and response.json()["detail"]


@pytest.mark.parametrize("path", ["search", "search?q=%20", "search?q=x&limit=51", "glossary?q=",
    "operators?offset=-1", "stages?limit=1001", "recruit?tags=未知", "recruit?" + "&".join(["tags=输出"] * 6)])
def test_invalid_query_parameters(real, path):
    assert real.get("/api/v1/" + path).status_code == 422


def test_autochess_uses_current_non_training_rules(raw):
    common = dict(activity_id="act", activity_name="当期", version_id="v", ruleset="standard")
    version = dict(activityId="act", versionId="v", startTime=0, endTime=4102444800)
    entries = {
        "b": dict(common, id="b", kind="bond", name="盟约", description="盟约效果"),
        "s": dict(common, id="s", kind="strategy", name="策略", description="策略说明"),
        "t": dict(common, id="t", kind="bond", name="教程", ruleset="training"),
    }
    bundle = raw.app.state.ctx.data_repository.get_bundle()
    bundle.tables = {"gamedata": {"activity_table": {"autoChessData": {"versionInfoDict": {"v": version}}}}}
    bundle.autochess_entries = entries
    assert _data(raw, "autochess/bonds")["total"] == 1
    assert _data(raw, "autochess/bonds/b")["效果"] == "盟约效果"
    assert _data(raw, "autochess/strategies")["items"][0]["id"] == "s"
    assert _data(raw, "autochess/strategies/s")["说明"] == "策略说明"
    version["isOffseason"] = True
    assert _data(raw, "autochess/bonds")["total"] == 0
    assert raw.get("/api/v1/autochess/strategies/s").status_code == 404
