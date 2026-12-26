# src/app/bootstrap.py
from pathlib import Path
import logging

from src.app.renderers.jinja_html_renderer import JinjaHtmlRenderer
from src.app.context import AppContext
from src.app.config import load_from_disk
from src.app.card_service import CardService
from src.app.cache_permissions import repair_cache_file_permissions
from src.data.repository.data_repository import DataRepository

logger = logging.getLogger(__name__)

async def build_context_from_disk(cfg, *, include_public_data: bool = False) -> AppContext:

    cache_root = cfg.ResourcePath / "cache"
    repaired = 0
    failed = 0
    for path in (
        cache_root / "cards",
        cache_root / "char_skin",
        cache_root / "integrated_strategy_collectible_icons",
    ):
        path_repaired, path_failed = repair_cache_file_permissions(path)
        repaired += path_repaired
        failed += path_failed
    logger.info(
        "缓存文件权限检查完成: repaired=%s failed=%s",
        repaired,
        failed,
    )

    data_repo = DataRepository(
        cfg=cfg,
        # 交互式和离线 CLI 无需为 HTTP 下载预压缩所有原始文件。
        include_public_data=include_public_data,
    )
    try:
        await data_repo.startup_prepare(False)
    except Exception:
        # 服务先进入 NotReady，由后台资源维护循环在进程存活期间自动修复。
        logger.exception("启动时加载游戏资源失败，已转入自动恢复")

    card_service = CardService(cfg)

    ctx = AppContext(
        cfg=cfg,
        data_repository=data_repo,
        card_service=card_service
    )

    if ctx.search_card_cache is not None:
        await ctx.search_card_cache.prune()

    return ctx
