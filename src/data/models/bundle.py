from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping

from src.domain.models.operator import Operator
from src.domain.models.enemy import Enemy
from src.domain.models.skin import Skin
from src.domain.models.stage import Stage
from src.data.models.public_data import PublicData
from src.data.models.operator_catalog import OperatorCatalog
from src.helpers.bundle import *

@dataclass(frozen=True, slots=True)
class DataBundle:
    version: str
    resource_root: Path
    """该快照绑定的版本化资源根目录；磁盘懒加载必须使用此目录。"""

    # domain models
    operators: Dict[str, Operator]
    """Domain Model: 干员字典，key 为 operator_id"""
    tokens: Dict[str, Any]
    """Domain Model: 召唤物字典，key 为 token_id"""

    # indices
    operator_name_to_id: Dict[str, str]
    """干员中文名/英文代号 -> operator_id 的映射"""
    operator_index_to_id: Dict[str, str]
    """干员index_name -> operator_id 的映射"""
    token_name_to_id: Dict[str, str]
    """召唤物中文名/英文名 -> token_id 的映射（供统一搜索使用）"""

    materials: Dict[str, Dict[str, Any]]
    """材料/物品字典，key 为 item_id；搜索索引只收录可检索的材料条目。"""
    material_name_to_id: Dict[str, str]
    """材料名称 -> item_id 的映射（供统一搜索使用）"""

    stages: Dict[str, Stage]
    """关卡元数据字典，key 为 stage_id；level JSON 由详情查询按需读取。"""
    stage_alias_to_ids: Dict[str, list[str]]
    """关卡代号/名称/难度别名 -> stage_id 列表，允许同名或同代号关卡并存。"""

    enemies: Dict[str, Enemy]
    """敌方单位字典，key 为 enemy_id；包含手册资料和已解析的等级属性。"""
    enemy_alias_to_ids: Dict[str, list[str]]
    """敌人名称/编号/ID/去标点名称 -> enemy_id 列表，允许重名敌人并存。"""

    skins: Dict[str, Skin]
    """皮肤字典，key 为 skin_id（含精英化立绘与具名皮肤）"""
    skin_name_to_id: Dict[str, str]
    """具名皮肤名 -> skin_id 的映射（供统一搜索使用，精英化立绘不收录）"""

    integrated_strategy_collectibles: Dict[str, Dict[str, Any]]
    """集成战略藏品字典，key 为藏品 item_id。"""
    integrated_strategy_collectible_alias_to_ids: Dict[str, list[str]]
    """藏品名称/ID -> item_id 列表，允许不同主题下的同名藏品并存。"""

    integrated_strategy_items: Dict[str, Dict[str, Any]]
    """可查询的集成战略藏品与主题机制道具，key 为聚合后的代表 ID。"""
    integrated_strategy_item_alias_to_ids: Dict[str, list[str]]
    """集成战略物品名称/原始 ID -> 聚合后代表 ID 列表。"""

    tables: Dict[str, Dict[str,Any]]
    """保留一些表，方便详情方法内部使用（避免再读磁盘）"""

    autochess_entries: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    """卫戍协议盟约、棋子、策略资料；ID 隔离活动、版本和教程规则。"""
    autochess_alias_to_ids: Dict[str, list[str]] = field(default_factory=dict)
    """卫戍协议名称、原始 ID 和干员 ID 到资料 ID 的映射。"""

    public_data: PublicData | None = field(default=None, repr=False)
    """公开 JSON 与业务查询共享一次快照切换。"""

    operator_catalog: OperatorCatalog | None = field(default=None, repr=False)
