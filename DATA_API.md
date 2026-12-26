# AmiyaBot 明日方舟 JSON 数据 API

所有数据接口均为 HTTP GET，共用现有服务的域名和端口。示例使用本机地址，部署在路径前缀下时，请把前缀包含在 `BASE` 中。接口仅提供当前数据，`v1` 表示查询接口的契约版本。

## 快速开始

```bash
BASE=http://127.0.0.1:9000
curl -fsS "$BASE/api/v1/openapi.json"
curl -fsSG --data-urlencode 'q=阿米娅' --data 'limit=1' "$BASE/api/v1/search"
curl -fsS "$BASE/api/v1/operators/char_002_amiya/skills"
```

搜索结果示例中的 `version` 是资源仓库的提交标识，会随资源更新而变化。

```json
{
  "version": "3c9222f",
  "data": {
    "items": [
      {"id": "char_002_amiya", "name": "阿米娅", "type": "干员"}
    ]
  }
}
```

专用 OpenAPI 规范 `/api/v1/openapi.json` 仅列出数据接口。原服务的 `/openapi.json` 还包含运维与命令接口。

## 原始文件与增量同步

读取 `/manifest.json`，从 `files` 选取需要的相对路径。将每段路径分别进行 URL 编码后拼接到服务根地址。文件名区分大小写，`#` 要编码为 `%23`。下载的 JSON 保留资源原始结构和字节内容。

| 清单字段 | 含义 |
| --- | --- |
| `version` | 当前资源版本。无版本标识的本地资源使用 `local` |
| `updatedAt` | 公开文件中最新的修改时间，UTC ISO 8601 格式 |
| `files` | 文件路径到校验信息的映射，清单本身不计入 |
| `files[path].size` | 解压后的原文件字节数 |
| `files[path].sha256` | 原始字节的 SHA-256 十六进制摘要，重新序列化 JSON 后摘要可能变化 |

| 路径示例 | 内容 |
| --- | --- |
| `/excel/character_table.json` | 角色配置表 |
| `/excel/skill_table.json` | 技能配置表 |
| `/excel/item_table.json` | 物品表 |
| `/excel/stage_table.json` | 关卡表 |
| `/excel/uniequip_table.json` | 模组表 |
| `/levels/enemydata/enemy_database.json` | 敌人数据库 |
| `/levels/...` | 关卡配置，具体路径见清单或关卡详情的 `level_path` |

服务只索引 `gamedata` 中的 `excel`、`levels`、`battle`、`building`、`art`、`story`、`levelscripts`、`bakemuzzledata` 目录下的 JSON 及根文件 `buff_table.json`。隐藏文件、符号链接、脚本、资源包和运行时目录不进入索引。图片沿用现有的[静态资源接口](README.md#图片与静态资源接口)。

### 使用 Python 下载并校验单张表

```python
import gzip
import hashlib
import json
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:9000"

def read_file(path):
    url = BASE + "/" + quote(path, safe="/")
    request = Request(url, headers={"Accept-Encoding": "gzip"})
    with urlopen(request, timeout=30) as response:
        content = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            content = gzip.decompress(content)
        return content

manifest = json.loads(read_file("manifest.json"))
name = "excel/character_table.json"
expected = manifest["files"][name]
raw = read_file(name)
if len(raw) != expected["size"] or hashlib.sha256(raw).hexdigest() != expected["sha256"]:
    raise RuntimeError("文件与清单不一致，请重新获取清单后重试")
print(json.loads(raw)["char_002_amiya"]["name"])
```

### 缓存与更新

- 清单和原始文件支持 GET、HEAD、gzip 和未压缩传输。响应使用 `Cache-Control: public, no-cache`、`Vary: Accept-Encoding` 和 `ETag`。客户端可以缓存内容，再次使用时需验证。
- 以相同的 `Accept-Encoding` 传入上次的 `If-None-Match`。命中时返回 HTTP 304 和空响应体。压缩版与未压缩版的 ETag 不同。
- 批量同步时，先比较清单中的 SHA-256，仅下载变化的文件，并处理新清单中已移除的路径。多个请求可能跨越一次发布。校验不一致或遇到 404 时，重新获取清单，只重试需要更新的文件。
- 每个请求读取同一份快照。成功响应的 `X-Data-Version` 表示资源版本。浏览器跨域调用可读取该响应头和 `ETag`。

## 结构化查询

以下路径均以 `/api/v1` 为前缀。成功响应包含 `version` 和 `data`。搜索命中后的详情查询使用完整 ID，不能用显示名称或截断的 ID 代替。查询复用 MCP 的数据计算，跳过卡片、Markdown 和远程图片下载。部分数据含素材 URL 或图标 ID。别名和当期活动可独立变化，结构化响应使用 `Cache-Control: no-store`。

列表按 ID 升序，支持 `offset` 和 `limit`。起始偏移量默认为 0，单页默认 100 条，可选 1～1000。列表的 `data` 包含 `items`、`total`、`offset`、`limit`。超出末页时返回空数组。

| GET 路径 | 参数或返回内容 |
| --- | --- |
| `/search` | 必填 `q`，1～64 个字符。按正式名、代号和别名搜索。可选 `limit` 为 1～50，默认 10。无匹配时 `data.items` 为空 |
| `/operators` | 干员列表，含 ID、名称、星级和职业 |
| `/operators/{operator_id}` | 名称、分类、属性、天赋、最高等级技能、召唤物及可用的当期卫戍协议资料 |
| `/operators/{operator_id}/skills` | 全部技能和等级、技力与描述。没有技能时 `技能` 为空数组 |
| `/operators/{operator_id}/materials` | 精英化、技能通用升级和专精材料 |
| `/operators/{operator_id}/modules` | 模组等级、效果、任务和材料。没有模组时 `模组` 为空数组 |
| `/operators/{operator_id}/skins` | 干员标识及 `skins` 列表，包括默认立绘和具名时装 |
| `/skins/{skin_id}` | 单件时装及所属干员，例如 `/skins/char_002_amiya@winter%231` |
| `/tokens/{token_id}` | 召唤物属性、技能和可用的所属干员信息 |
| `/materials` | 材料和物品列表，可按 `classify_type` 在本地筛选 |
| `/materials/{material_id}` | 材料说明、配方树和关卡掉落，例如 `/materials/30013` |
| `/stages` | 关卡列表，含代号和难度 |
| `/stages/{stage_id}` | 规则、地图、敌人、掉落及原始关卡路径，例如 `/stages/main_08-17` |
| `/enemies` | 敌人列表 |
| `/enemies/{enemy_id}` | 等级属性、能力、关联单位，例如 `/enemies/enemy_1007_slime` |
| `/recruit` | 省略参数返回 `available_tags`。重复传入 1～5 个 `tags` 查询可锁定四星及以上的组合，无组合时 `groups` 为空 |
| `/integrated-strategy/items` | 集成战略藏品和主题机制道具列表 |
| `/integrated-strategy/items/{item_id}` | 详情、变体与获取条件，聚合条目使用搜索或列表给出的代表 ID |
| `/autochess/bonds` | 当期常规盟约列表，休赛期为空 |
| `/autochess/bonds/{bond_id}` | 当期盟约激活条件、效果及所属棋子 |
| `/autochess/strategies` | 当期常规策略列表，休赛期为空 |
| `/autochess/strategies/{strategy_id}` | 策略技能、使用限制和解锁条件 |
| `/glossary` | 返回全部术语及解释。可选 `q` 最多 128 个字符，支持用逗号分隔多个词 |

```bash
curl -fsS "$BASE/api/v1/operators?offset=0&limit=20"
curl -fsSG --data-urlencode 'tags=高级资深干员' --data-urlencode 'tags=输出' "$BASE/api/v1/recruit"
curl -fsSG --data-urlencode 'q=攻击力,防御力' "$BASE/api/v1/glossary"
```

### 状态码

| HTTP | 含义与处理 |
| --- | --- |
| 200 | 请求成功 |
| 304 | 使用本地缓存内容 |
| 404 | 文件未公开、ID 不存在或不属于当期数据 |
| 406 | 原始文件请求同时禁止 gzip 和未压缩传输 |
| 422 | 请求参数不符合约束，检查 `detail` 字段 |
| 503 | 数据还未就绪，检查 `/health/ready` 并稍后重试 |

## 运行与验收

使用现有的 `amiyabot-cli web` 启动。启动和资源更新时，服务先校验公开 JSON、生成索引和预压缩数据，再与业务快照一起切换。候选资源构建失败时保留原有快照。每个进程在内存中保留当前公开文件的 gzip 内容，更新时需为新旧快照短暂共存预留空间。内部回退目录不作为历史版本接口。

独立数据域名可在反向代理中仅转发 `/api/v1/`、`/manifest.json`、上文列出的原始文件路径，允许 GET、HEAD 和跨域预检 OPTIONS。不要将命令执行、日志、内部资源诊断等管理接口一并发布到数据域名。

在仓库内准备好游戏资源后，可运行契约测试。全量回归需要先启动当前源码的服务，并使 Playwright Chromium 可用。

```bash
python -m pytest tests/test_public_api.py -q
MCP_SERVER_URL=http://127.0.0.1:9000/mcp python -m pytest tests/ -q
```
