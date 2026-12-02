import asyncio
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app.card_service import CardService
from src.app.config import Config
from src.app.renderers.jinja_html_renderer import JinjaHtmlRenderer
from src.app.renderers.jinja_template_loader import JinjaTemplateLoader
from src.app.services import operator_queries
from src.data.models._operator_impl import OperatorImpl
from src.data.repository.bundle.bundle_builder import load_bundle_from_disk
from src.domain.services.operator import build_operator_query_result

ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def bundle():
    return load_bundle_from_disk(Config(ROOT, ROOT / 'resources', GameDataRepo='test'), version='portrait-test')


def context():
    return SimpleNamespace(cfg=Config(ROOT, ROOT / 'resources', BaseUrl='https://example.test/'),
                           data_repository=SimpleNamespace(get_bundle=bundle))


@pytest.mark.parametrize('name', ['缪尔赛思', '阿米娅', 'Lancet-2'])
def test_portrait_renders_real_operators(name):
    op = next(op for op in bundle().operators.values() if op.name == name)
    result = build_operator_query_result(context(), op)
    html = JinjaHtmlRenderer(JinjaTemplateLoader(str(ROOT / 'data/templates'))).render('operator_info_portrait', result).payload
    assert op.name in html
    assert 'RHODES ISLAND' in html
    assert '基础属性' in html
    assert '原图裁切预览' not in html
    assert 'setScale' not in html
    if not op.skills:
        assert '<h2>战斗技能</h2>' not in html


def test_switch_changes_template_url_and_cache_without_changing_data(monkeypatch, tmp_path):
    ctx = context()
    ctx.card_service = SimpleNamespace(cache_root=tmp_path, get=AsyncMock(return_value=SimpleNamespace(path=tmp_path / 'card.png')))
    monkeypatch.setattr(operator_queries, 'resolve_operator_skin_artifact', AsyncMock(return_value=None))
    op = next(op for op in bundle().operators.values() if op.name == 'Lancet-2')
    outputs = []
    calls = []
    for enabled in (True, False):
        ctx.cfg.PortraitAttributeCardEnabled = enabled
        outputs.append(asyncio.run(operator_queries.query_operator_basic_by_id(ctx, op.id)))
        calls.append(ctx.card_service.get.call_args.kwargs)
        assert operator_queries.resolve_operator_skin_artifact.call_args.kwargs['prefer_elite_two'] is enabled
    assert outputs[0].data == outputs[1].data
    assert calls[0]['template'] == 'operator_info_portrait'
    assert calls[1]['template'] == 'operator_info'
    assert calls[0]['payload_key'] != calls[1]['payload_key']
    assert '/operator_info_portrait/' in outputs[0].image_url
    assert '/operator_info/' in outputs[1].image_url


def test_portrait_preserves_chess_variants_and_escapes_text():
    op = next(op for op in bundle().operators.values() if op.name == '缪尔赛思')
    result = build_operator_query_result(context(), op)
    result.data['autochess'] = {
        'title': '卫戍协议 · 规程', 'tier': 6,
        'bonds': [{'name': '盟约', 'icon': ''}],
        'variants': [{'name': '普通', 'price': 0, 'description': '<测试>普通效果'},
                     {'name': '精锐', 'price': 0, 'description': '精锐效果'}],
    }
    html = JinjaHtmlRenderer(JinjaTemplateLoader(str(ROOT / 'data/templates'))).render('operator_info_portrait', result).payload
    assert 'AUTOCHESS' in html
    assert '棋子等阶 VI' in html
    assert '价格 0' in html
    assert '<span class="chess-condition">测试</span>普通效果' in html
    assert html.count('价格 0') == 1
    assert 'class="chess-heading"' in html
    assert '精锐效果' in html


def test_archive_style_preserves_default_portrait_and_reuses_chess_assets(tmp_path):
    cfg = Config(ROOT, tmp_path, BaseUrl="https://example.test", PortraitAttributeCardEnabled=True)
    tables = {"gamedata": {"activity_table": {"autoChessData": {"versionInfoDict": {
        "test": {
            "activityId": "test", "versionId": "test", "startTime": 0, "endTime": 4102444800,
        },
    }}}}}
    operator = OperatorImpl("char_test", {
        "name": "测试干员", "rarity": "TIER_3",
        "phases": [{
            "maxLevel": 55,
            "attributesKeyFrames": [{"level": 55, "data": {"maxHp": 1234}}],
        }],
    }, tables)
    bundle = SimpleNamespace(
        tables=tables, operators={operator.id: operator}, tokens={}, version="test-version",
        autochess_entries={"test": {
            "kind": "chess", "ruleset": "standard", "operator_id": operator.id,
            "activity_id": "test", "version_id": "test", "activity_name": "卫戍协议：测试",
            "tier": 5, "variants": [{
                "name": name, "description": f"<休整期结束时>层数+{amount}", "purchase_price": 4,
                "bonds": [{"source_id": "preciShip", "name": "精准"}],
            } for name, amount in (("普通", 10), ("精锐", 20))],
        }},
    )
    transform = AsyncMock(return_value=b"test-png")
    ctx = SimpleNamespace(
        cfg=cfg, data_repository=SimpleNamespace(get_bundle=lambda: bundle),
        card_service=CardService(cfg, html_to_png=SimpleNamespace(transform=transform)),
        prefer_local_artifact_path=True,
    )

    async def query_styles():
        default = await operator_queries.query_operator_basic_by_id(ctx, operator.id)
        archive = await operator_queries.query_operator_basic_by_id(
            ctx, operator.id, style="rhodes_island_archive",
        )
        cached = await operator_queries.query_operator_basic_by_id(
            ctx, operator.id, style="rhodes_island_archive",
        )
        return default, archive, cached

    default, archive, cached = asyncio.run(query_styles())
    assert default.data == archive.data == cached.data
    assert "/cards/operator_info_portrait/" in default.image_url
    assert "/cards/operator_dossier/" in archive.image_url
    assert archive.image_url == cached.image_url
    assert ":chess-" in archive.image_path
    assert transform.await_count == 2

    html = Path(archive.image_path).with_suffix(".html").read_text()
    footer = html.split("<footer>", 1)[1].split("</footer>", 1)[0]
    assert "模板设计：星之游" in footer
    protocol = html.split('<section class="protocol">', 1)[1].split("</section>", 1)[0]
    assert all(text in protocol for text in ("精准", "普通", "精锐", "价格 4", "Ⅴ"))
    assert "&lt;休整期结束时&gt;层数+20" in protocol
    assert protocol.count('src="data:image/png;base64,') == 2
