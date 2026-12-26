
import json
import logging

from src.app.services.resource_update import (
    format_resource_update_status,
    launch_resource_update_worker,
    read_resource_update_status,
)
from src.app.config import load_from_disk
from src.app.config import resolve_merged_config_paths
from src.app.context import AppContext
from src.app.services.glossary_queries import query_glossary
from src.app.services.operator_queries import query_operator_basic, query_operator_material, query_operator_skill
from src.adapters.cmd.registery import register_command

logger = logging.getLogger(__name__)


@register_command("config-path")
async def cmd_config_path(ctx: AppContext, args: str) -> str:
    """
    输出所有参与合并的配置文件路径
    用法: config-path
    """
    return "\n".join(str(path) for path in resolve_merged_config_paths())


@register_command("resource-version")
async def cmd_resource_version(ctx: AppContext, args: str) -> str:
    """
    查询当前资源版本
    用法: resource-version
    """
    if ctx is None or ctx.data_repository is None:
        return "❌ 数据仓库未初始化"

    bundle = ctx.data_repository.get_bundle()
    version = getattr(bundle, "version", None) or "unknown"
    version_date = ctx.data_repository.get_bundle_version_date() or "unknown"
    return f"✅ 当前资源版本: {version}\n提交日期: {version_date}"


@register_command("resource-update-status")
async def cmd_resource_update_status(ctx: AppContext, args: str) -> str:
    """
    查询最近一次资源更新时间和结果
    用法: resource-update-status
    """
    if args.strip():
        return "❌ 用法: resource-update-status"

    cfg = ctx.cfg if ctx is not None else load_from_disk()
    status = read_resource_update_status(cfg)
    return format_resource_update_status(cfg, status)


@register_command("resource-update")
async def cmd_resource_update(ctx: AppContext, args: str) -> str:
    """
    手动触发一次后台资源更新
    用法: resource-update
    """
    if args.strip():
        return "❌ 用法: resource-update"

    cfg = ctx.cfg if ctx is not None else load_from_disk()
    result = launch_resource_update_worker(cfg)
    if not result.ok:
        raise RuntimeError(result.message)
    return f"✅ {result.message}"


@register_command("op")
async def cmd_operator(ctx: AppContext, args: str) -> str:
    """
    查询干员信息
    用法: op <干员名>
    例子: op 阿米娅
    """
    if not args:
        return "❌ 请提供干员名称\n用法: op <干员名>"

    parts = args.split(maxsplit=1)
    operator_name = parts[0]
    operator_name_prefix = parts[1] if len(parts) > 1 else ""

    logger.info(f"查询干员: {operator_name}")
    result = await query_operator_basic(
        ctx,
        operator_name=operator_name,
        operator_name_prefix=operator_name_prefix,
    )
    output_format = getattr(ctx, "output_format", "markdown") if ctx is not None else "markdown"
    if output_format == "json":
        return json.dumps(result.to_response(), ensure_ascii=False, indent=2)

    if result.candidates:
        return f"❌ {result.message}: {', '.join(result.candidates)}，请提供更精确的名称。"
    if result.message:
        return f"❌ {result.message}"

    if result.markdown:
        return result.markdown
    return str(result.data or "")

@register_command("material")
async def cmd_operator_material(ctx: AppContext, args: str) -> str:
    """
    查询干员精英化与技能升级材料
    用法: material <干员名>
    例子: material 银灰
    """
    if not args:
        return "❌ 请提供干员名称\n用法: material <干员名>"

    parts = args.split(maxsplit=1)
    operator_name = parts[0]
    operator_name_prefix = parts[1] if len(parts) > 1 else ""

    logger.info(f"查询干员材料: {operator_name}")
    result = await query_operator_material(
        ctx,
        operator_name=operator_name,
        operator_name_prefix=operator_name_prefix,
    )
    output_format = getattr(ctx, "output_format", "markdown") if ctx is not None else "markdown"
    if output_format == "json":
        return json.dumps(result.to_response(), ensure_ascii=False, indent=2)

    if result.candidates:
        return f"❌ {result.message}: {', '.join(result.candidates)}，请提供更精确的名称。"
    if result.message:
        return f"❌ {result.message}"

    if result.markdown:
        return result.markdown
    return str(result.data or "")

@register_command("skill")
async def cmd_operator_skill(ctx: AppContext, args: str) -> str:
    """
    查询干员的完整技能与全部等级信息
    用法: skill <干员名>
    例子: skill 阿米娅
    """
    if not args:
        return "❌ 请提供干员名称\n用法: skill <干员名>"

    operator_name = args.strip()

    logger.info("查询干员完整技能列表: %s", operator_name)
    result = await query_operator_skill(
        ctx,
        operator_name=operator_name,
    )
    if getattr(ctx, "output_format", "markdown") == "json":
        return json.dumps(result.to_response(), ensure_ascii=False, indent=2)
    if result.candidates:
        return f"❌ {result.message}: {', '.join(result.candidates)}，请提供更精确的名称。"
    if result.message:
        return f"❌ {result.message}"
    if result.markdown:
        return f"✅ 查询成功！\n\n{result.markdown}"
    return f"✅ 查询成功！\n\n{json.dumps(result.data, ensure_ascii=False, indent=2)}"

@register_command("glossary")
async def cmd_glossary(ctx: AppContext, args: str) -> str:
    """
    查询术语解释
    用法: glossary <术语名>
    例子: glossary 攻击力
    """
    if not args:
        return "❌ 请提供术语名称\n用法: glossary <术语名>"

    try:
        if not ctx or not ctx.data_repository:
            return "❌ 数据仓库未初始化"

        query_term = args.strip()

        matched_terms = query_glossary(ctx, query_term)
        if getattr(ctx, "output_format", "markdown") == "json":
            return json.dumps({"data": matched_terms}, ensure_ascii=False, indent=2)
        if not matched_terms:
            return f"❌ 未找到相关术语: {query_term}"

        result = "✅ 查询结果：\n"
        for term_name, term_info in matched_terms.items():
            result += f"\n📌 {term_name}:\n"
            if isinstance(term_info, dict):
                result += str(term_info)
            else:
                result += str(term_info)

        return result

    except Exception as e:
        logger.exception("查询术语失败")
        return f"❌ 查询失败: {e}"
