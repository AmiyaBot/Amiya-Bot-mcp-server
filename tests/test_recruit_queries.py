from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app.services.recruit_queries import query_recruit


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _operator(name: str, rarity: int, tags: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"char_{name}",
        name=name,
        rarity=rarity,
        tags=tags,
        is_recruit=True,
    )


def _context(tmp_path: Path, operators: list[SimpleNamespace]) -> SimpleNamespace:
    bundle = SimpleNamespace(
        version="test-bundle",
        operators={operator.id: operator for operator in operators},
    )
    return SimpleNamespace(
        cfg=SimpleNamespace(ResourcePath=tmp_path, BaseUrl="https://example.test/"),
        data_repository=SimpleNamespace(get_bundle=lambda: bundle),
        card_service=SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace())),
    )


@pytest.mark.parametrize("lower_rarity", [1, 2, 3])
async def test_recruit_hides_combinations_containing_lower_rarity_candidates(
    tmp_path: Path,
    lower_rarity: int,
) -> None:
    context = _context(
        tmp_path,
        [
            _operator("低星", lower_rarity, ["输出"]),
            _operator("四星", 4, ["输出"]),
        ],
    )

    result = await query_recruit(context, ["输出"])

    assert result.data == {"tags": ["输出"], "groups": []}
    assert result.message == "没有找到可以锁定稀有干员的组合"
    context.card_service.get.assert_not_awaited()


@pytest.mark.parametrize("rarity", [1, 3])
async def test_recruit_hides_combinations_with_only_low_rarity_candidates(
    tmp_path: Path,
    rarity: int,
) -> None:
    context = _context(tmp_path, [_operator("低星", rarity, ["输出"])])

    result = await query_recruit(context, ["输出"])

    assert result.data == {"tags": ["输出"], "groups": []}
    assert result.message == "没有找到可以锁定稀有干员的组合"
    context.card_service.get.assert_not_awaited()


async def test_recruit_shows_combination_with_only_four_star_candidates(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path, [_operator("四星", 4, ["输出"])])

    result = await query_recruit(context, ["输出"])

    assert result.message is None
    assert [group["tags"] for group in result.data["groups"]] == [["输出"]]
    assert [
        operator["operator_name"]
        for operator in result.data["groups"][0]["operators"]
    ] == ["四星"]
    context.card_service.get.assert_awaited_once()


async def test_recruit_multi_tag_groups_use_complete_candidate_pool(
    tmp_path: Path,
) -> None:
    context = _context(
        tmp_path,
        [
            _operator("三星输出", 3, ["输出"]),
            _operator("四星近卫输出", 4, ["近卫干员", "输出"]),
            _operator("五星近卫", 5, ["近卫干员"]),
        ],
    )

    result = await query_recruit(context, ["近卫干员", "输出"])

    assert [group["tags"] for group in result.data["groups"]] == [
        ["近卫干员", "输出"],
        ["近卫干员"],
    ]
    assert [
        operator["operator_name"]
        for operator in result.data["groups"][0]["operators"]
    ] == ["四星近卫输出"]


async def test_recruit_six_star_requires_top_operator_tag_in_each_group(
    tmp_path: Path,
) -> None:
    context = _context(
        tmp_path,
        [
            _operator("六星", 6, ["高级资深干员", "输出"]),
            _operator("四星", 4, ["输出"]),
        ],
    )

    result = await query_recruit(context, ["高级资深干员", "输出"])

    groups = {tuple(group["tags"]): group for group in result.data["groups"]}
    assert [
        operator["operator_name"]
        for operator in groups[("高级资深干员", "输出")]["operators"]
    ] == ["六星"]
    assert [
        operator["operator_name"]
        for operator in groups[("输出",)]["operators"]
    ] == ["四星"]
