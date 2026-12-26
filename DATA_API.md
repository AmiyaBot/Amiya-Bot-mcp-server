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

## 插件数据 API

`GET /api/v1/capabilities` 可用于启动时的能力协商。以下路径都以 `/api/v1` 为前缀，不需要 MCP 会话。JSON 响应沿用 `{"version":"资源版本","data":{}}`，完整字段和类型以 `/api/v1/openapi.json` 为准。示例基于 `055ba7c`，较长的响应仅展示相关字段。契约版本 `1.1.0` 与服务发行版本分别管理。

| GET 路径 | 查询参数 | `data` 或媒体 |
| --- | --- | --- |
| `/version` | 无 | `api_version`、`game_version`、`assets_version`、`gacha_version`、`alias_version` |
| `/capabilities` | 无 | `api_version`、`capabilities` 布尔值表、`voice_languages` 语言 ID 和显示名 |
| `/operators/summary` | `offset`、`limit`、`rarity`、`profession`、`is_obtainable`、`is_limited`、`is_unavailable` | `items`、`total`、`offset`、`limit`、`gacha_version` |
| `/operators/resolve` | `name` 必填，最多 128 字符 | `status`、`operator_id`、`candidates`、`alias_version` |
| `/operators/{operator_id}/assets` | 无 | 默认图片、`skins`、`skills`、`icons`、`materials` |
| `/illustrations/{skin_id}` | 可选 `w` 和 `q`，与 `/char-skins/` 一致 | 真实图片，首次请求可能需要等待下载 |
| `/operators/{operator_id}/stories` | 无 | `operator_id`、`handbook_id`、`items`，无档案时为空数组 |
| `/operators/{operator_id}/voices` | `language_id`、`skin_id`、`voice_id`、`resolve_audio` | `items`，每个语言和台词组合一条记录 |
| `/operators/{operator_id}/voices/{voice_id}/audio` | `language_id` 必填 | WAV，支持 HTTP Range |
| `/gacha/pools` | `offset`、`limit`、`pool_type`、`is_available` | `items`、`total`、`offset`、`limit`、`gacha_version` |
| `/gacha/pools/{pool_id}` | 路径接受 UUID 或旧数字 ID | 基本信息、`rules`、`raw_rules`、三个限制名单、`issues` |
| `/gacha/pools/{pool_id}/banner` | 无 | 卡池宣传图 |
| `/gacha/operators` | 无 | `gacha_version`、`items` 原始限制及关联结果、`issues` |

### 版本和缓存

```bash
curl --compressed "$BASE/api/v1/version"
curl --compressed "$BASE/api/v1/capabilities"
```

```json
{
  "version": "055ba7c",
  "data": {
    "api_version": "1.1.0",
    "game_version": "055ba7c",
    "assets_version": "055ba7c",
    "gacha_version": "bbd40dbb81b2af3ece3262e44b45ad0391a75437f71dd2670d43070f23ed68b6",
    "alias_version": "85852b4429e8334ec93fda9b36881d844bc72226c2366c04b2b0eaa7d4aef3ea"
  }
}
```

- 游戏表和素材随同一资源仓库提交发布。模拟配置与别名各有独立内容摘要，首次同步前可能为 `null`。`capabilities.gacha_pools` 表示已有可读取的模拟配置，`aliases_ready` 表示别名表已加载。`voice_audio` 表示服务器支持按需取音频，不能据此判断某一条是否有录音。
- 上表的 JSON 接口使用 `Cache-Control: public, no-cache`、`ETag` 和 `Vary: Accept-Encoding`。将完整 URL 和编码作为缓存键，用相同编码携带 `If-None-Match`。收到 304 时复用本地内容，200 时替换内容与 ETag。媒体用各自的校验头，支持 `Last-Modified`。语音缓存状态可独立改变。
- `/version` 适合轻量轮询。缓存精简表和卡池需同时比较游戏版本与卡池版本，严格解析需比较游戏版本与别名版本。批量翻页跨越版本时从头读取。无版本号、本地资源或仅需一条记录时，直接用该 URL 的 ETag 校验。原有结构化查询仍使用 `no-store`。

### 干员和精确答案

```bash
curl --compressed "$BASE/api/v1/operators/summary?limit=1000&is_obtainable=true"
curl --compressed "$BASE/api/v1/operators/summary?rarity=5&profession=CASTER"
curl -fsSG --data-urlencode 'name=小羊' "$BASE/api/v1/operators/resolve"
```

分页默认 `offset=0&limit=100`，每次最多 1000 条，过滤后计数。以下摘自不加筛选的精简表。

```json
{
  "version": "055ba7c",
  "data": {
    "total": 473,
    "items": [{
      "id": "char_002_amiya", "name": "阿米娅", "english_name": "Amiya", "display_number": "R001",
      "rarity": 5, "profession": "CASTER", "profession_name": "术师",
      "sub_profession": "corecaster", "sub_profession_name": "中坚术师",
      "position": "RANGED", "tags": ["输出", "术师", "远程位", "资深干员"],
      "sex": "女", "race": "卡特斯/奇美拉", "birthday": "12月23日",
      "nation_id": "rhodes", "nation": "罗德岛", "illustrator": "唯@W",
      "kind": "operator", "is_playable": true, "is_obtainable": true, "is_unavailable": true,
      "base_operator_id": "char_002_amiya",
      "form_ids": ["char_002_amiya", "char_1001_amiya2", "char_1037_amiya3"],
      "avatar_url": "/game-assets/avatar/char_002_amiya%231.png",
      "portrait_url": "/game-assets/portrait/char_002_amiya%231.png"
    }]
  }
}
```

- `kind` 分为 `operator`、`form`、`temporary` 和 `reserve`。召唤物与陷阱不进入精简表。常规题库或 Box 可筛选 `is_obtainable=true`，与 `is_playable` 一样表示独立干员资格。职业形态保留独立 ID，可以查询详情、技能、档案、素材和语音。`base_operator_id` 与 `form_ids` 表示职业关系，`original_operator_id` 与 `alter_ids` 表示异格关系。
- `profession` 接受原始职业 ID 或中文名。`nation`、`group`、`team` 同时有对应的 `*_id`。`is_classic` 来自中坚信物，`is_recruitable` 来自公开招募，`is_alter` 来自游戏表。`is_limited` 和 `is_unavailable` 分别指旧模拟配置的限定类和其他受限类。比如阿米娅可以通过剧情获得，在模拟寻访中仍受限。无卡池配置时这两项为 `null`，用它们过滤会得到 503。
- 严格解析只比较全串，归一化 Unicode 宽度、大小写和首尾空白。支持正式名、英文代号、编号、完整 ID、形态名和已收录的别名链。`status` 为 `matched` 时才有唯一答案。出现多个精确候选时为 `ambiguous`，无匹配时为 `not_found`，这两种结果的 `operator_id` 都是 `null`。模糊建议继续使用 `/search?q=...`，不能直接判定答对。

```json
{"version":"055ba7c","data":{"status":"matched","operator_id":"char_180_amgoat","candidates":[{"id":"char_180_amgoat","name":"艾雅法拉","profession":"CASTER","match_type":"alias"}]}}
```

### 素材和档案

```bash
curl --compressed "$BASE/api/v1/operators/char_002_amiya/assets"
curl --compressed "$BASE/api/v1/operators/char_002_amiya/stories"
```

```json
{
  "version": "055ba7c",
  "data": {
    "operator_id": "char_002_amiya", "default_skin_id": "char_002_amiya#1",
    "illustration_url": "/api/v1/illustrations/char_002_amiya%231",
    "skins": [{"skin_id":"char_002_amiya@winter#1","form_id":"char_002_amiya","illustration_status":"indexed","avatar_url":"/game-assets/avatar/char_002_amiya%40winter%231.png"}],
    "skills": [{"form_id":"char_002_amiya","skill_id":"skcom_magic_rage[3]","icon_id":"skcom_magic_rage[3]","name":"战术咏唱·γ型","icon_url":"/game-assets/skill/skcom_magic_rage%5B3%5D.png"}]
  }
}
```

基础干员的 `skins` 覆盖全部职业、精英化与时装，形态 ID 查询仅返回该形态。`skin_key`、`is_evolve`、`voice_pack_id` 可供选择素材。`icons` 包括职业、分支、势力、阵营、队伍、稀有度和信物，`materials` 按物品 ID 列出精英化与技能培养材料图标。没有匹配到文件时 URL 为 `null`。`illustration_status=indexed` 表示已有来源，可以按需获取，`missing` 表示缺少索引。

档案来自 `handbook_info_table.handbookDict`。`items` 逐段保留 `raw_text` 和移除控制标签后的 `text`，同标题下的多条记录独立返回。`order` 从 0 开始，`id` 由干员 ID、节序号和变体序号构成。`type` 区分 `profile`、`medical_exam`、`resume`、`clinical_analysis`、`archive`、`promotion` 和 `special`。请保留 `title`、`unlock_type`、`unlock_param`、`unlock_description`、`show_type`、`show_param` 和 `form_ids`，以便按需筛选。缺少档案与未知干员分别返回空数组和 404。

```json
{"version":"055ba7c","data":{"operator_id":"char_002_amiya","handbook_id":"char_002_amiya","items":[{"id":"char_002_amiya:0:0","order":0,"title":"基础档案","type":"profile","unlock_type":"DIRECT","form_ids":["char_002_amiya","char_1001_amiya2"]}]}}
```

### 语音和客户端取材示例

```bash
curl --compressed "$BASE/api/v1/operators/char_002_amiya/voices?language_id=JP"
curl -fsSG --data-urlencode 'skin_id=char_113_cqbw@epoque#7' --data 'language_id=JP' "$BASE/api/v1/operators/char_113_cqbw/voices"
curl --compressed "$BASE/api/v1/operators/char_002_amiya/voices?language_id=JP&voice_id=char_002_amiya_CN_001&resolve_audio=true"
```

```json
{
  "version":"055ba7c",
  "data":{"items":[{
    "voice_id":"char_002_amiya_CN_001","line_id":"CN_001","operator_id":"char_002_amiya","form_id":"char_002_amiya",
    "title":"任命助理","text":"博士，您工作辛苦了。","language":"日文","language_id":"JP","voice_actor":["黑泽朋世"],
    "skin_id":null,"audio_available":true,"audio_status":"cached","duration":3.059,"mime_type":"audio/wav",
    "audio_url":"/api/v1/operators/char_002_amiya/voices/char_002_amiya_CN_001/audio?language_id=JP",
    "audio_fetch_url":"/api/v1/operators/char_002_amiya/voices/char_002_amiya_CN_001/audio?language_id=JP"
  }]}
}
```

- `charword_table` 中的台词按各语言的 `wordkey` 关联，可能共用同一份中文文本。`language_id` 表示配音语言。当前支持 `JP`、`CN_MANDARIN`、`CN_TOPOLECT`、`EN`、`KR`、`LINKAGE`、`ITA`、`GER`、`RUS`、`FRE`、`SPA`，以能力接口为准。时装筛选只匹配专属语音包。
- 默认列表不发起外部下载。`text_only` 没有音源，`on_demand` 提供可尝试的同源 `audio_fetch_url`。可以直接 GET 该链接，也可以指定唯一 `voice_id` 和 `language_id` 加 `resolve_audio=true` 先确认。只有校验成功的 `cached` 记录才给出 `audio_url`、`mime_type` 和以秒为单位的 `duration`。
- 单条解析遇到上游缺失或故障时，`audio_status` 为 `missing` 或 `failed`，保留台词，`audio_available=false`，`audio_url=null`。直取音频对应 404 或 502。客户端可换题或继续使用文字。仅文本的额外台词也会出现在列表中。

客户端直接使用返回的链接。配置 `BaseUrl` 时得到带部署前缀的绝对 URL，未配置时得到包含 ASGI `root_path` 的根相对 URL。URL 已经编码，避免重复编码或手工替换扩展名。

```python
from urllib.parse import urljoin
import httpx

base = "http://127.0.0.1:9000/"
operator = "api/v1/operators/char_002_amiya/"
with httpx.Client(base_url=base, timeout=65) as client:
    assets = client.get(operator + "assets").raise_for_status().json()["data"]
    if assets["illustration_url"]:
        image = client.get(urljoin(base, assets["illustration_url"]), params={"w": 480})
        if image.is_success:
            print(image.headers["content-type"], len(image.content))
    voices = client.get(operator + "voices", params={"language_id": "JP"}).raise_for_status()
    for line in voices.json()["data"]["items"]:
        link = line["audio_url"] or line["audio_fetch_url"]
        if link:
            audio = client.get(urljoin(base, link))
            if audio.is_success:
                print(line["title"], audio.headers["content-type"], len(audio.content))
                break
        print(line["text"])
```

### 模拟寻访

```bash
curl --compressed "$BASE/api/v1/gacha/pools?limit=1000"
curl --compressed "$BASE/api/v1/gacha/pools/1"
curl --compressed "$BASE/api/v1/gacha/operators"
```

```json
{
  "version":"055ba7c",
  "data":{
    "id":"dd14f9a396848581feda89924bb71198","legacy_id":1,"name":"常驻寻访",
    "pool_type":"standard","pool_type_id":0,"is_available":true,"is_classic":false,
    "start_at":"2026-12-17T04:00:00+08:00","end_at":null,
    "banner_url":"/api/v1/gacha/pools/dd14f9a396848581feda89924bb71198/banner",
    "raw_rules":{"limit_pool":0,"pickup_6":"维娜·维多利亚,阿斯卡纶","pickup_s":""},
    "rules":[{"rarity":6,"base_rate":0.02,"up_rate":0.5,"effective_up_rate":0.5,
              "up_weights":{"char_1019_siege2":1,"char_4132_ascln":1},"special_weights":{}}]
  }
}
```

- 来源为[旧版模拟配置](https://cdn.amiyabot.com/api/v1/gacha)中的 `Pool` 与 `OperatorConfig`。原始 `/excel/gacha_table.json` 保持独立。列表包含当前配置仍保留的历史池，无历史资源版本查询。`id` 是 `pool_uuid`，`legacy_id` 用于迁移，`pickups` 含 ID、名称、星级、权重。时间从说明读取，采用东八区，缺失为 `null`。`is_available` 指规则可用性，与日期及宣传图能否获取无关。
- `pool_type_id` 沿用 `limit_pool`。0 到 5 依次对应 `standard`、`limited`、`joint`、`frontier`、`classic`、`special`。`is_limited`、`is_joint` 对应 1、2，`is_classic` 还考虑旧版 `is_classicOnly`。类型 3 对应前路回响。
- `rules` 按六星到一星排序。`base_rate` 是星级基础比例，`up_rate` 是该星级声明的 UP 比例，`effective_up_rate` 考虑空分组，无可抽候选时为 `null`。三至六星基础比例依次为 0.4、0.5、0.08、0.02。五星默认 UP 比例 0.5，联合行动强制 1。六星默认常驻 0.5、限定 0.7、类型 2 至 5 为 1。显式比例和原始名单见 `raw_rules`。
- 先取 `candidate_ids`，仅在该集合中读取 `up_weights` 或 `fill_weights` 的正值。组内权重按总和归一。`special_weights` 是已经计入填充结果的有符号增量。重复记录累加，`-1` 可以抵消基础权重 1，UP 占位优先。`excluded_ids` 给出同星级未进入候选集的独立干员及显式排除项。比例为零的星级不产生可抽 ID。
- 常驻填充排除 `limited_ids`、`unavailable_ids` 和五星及以上的 `classic_ids`。中坚填充仅使用中坚干员。显式 UP 和特殊权重可覆盖基础填充限制。按[旧版分组规则](https://github.com/AmiyaBot/Amiya-Bot-plugins/blob/ea3f6a084009da42771d830bc63fb0af52ad169c/src/arknights/gacha/gachaBuilder.py)返回资料，抽取、保底、余额、凭证、用户 Box 与记录由消费端处理。
- `/gacha/operators` 保留每条限制的旧 ID、`operator_name`、`operator_type` 和解析出的 `operator_id`。类型 0 或 1 归为限定，其余归为受限。同义重复记录按 ID 计算一次。缺失或歧义时不自动猜测，检查 `issues[].reason`、`candidate_ids` 和 `affects_pool`。仅临时或预备单位重名不影响可抽集合。对影响候选的错误，插件应跳过 `is_available=false` 的池。

```json
{"version":"055ba7c","data":{"items":[{"id":11,"operator_name":"阿米娅近卫","operator_type":2,"operator_id":"char_1001_amiya2","is_limited":false,"is_unavailable":true}],"issues":[{"name":"Sharp","field":"operator_name","pool_id":null,"reason":"ambiguous","candidate_ids":["char_508_aguard","char_609_acguad"],"affects_pool":false}]}}
```

## 状态码

| HTTP | 含义与处理 |
| --- | --- |
| 200 | 请求成功 |
| 304 | 使用本地缓存内容 |
| 404 | 文件未公开、ID 不存在或不属于当期数据 |
| 406 | 需协商编码的请求同时禁止 gzip 和未压缩传输 |
| 422 | 请求参数不符合约束，检查 `detail` 字段 |
| 502 | 远程媒体暂不可用或未通过校验，可保留文字、稍后重试 |
| 503 | 数据还未就绪，检查 `/health/ready` 和 `/api/v1/capabilities`，稍后重试 |

## 运行与验收

使用现有的 `amiyabot-cli web` 启动。启动和资源更新时，服务先校验公开 JSON、生成索引和预压缩数据，再与业务快照一起切换。候选资源构建失败时保留原有快照。每个进程在内存中保留当前公开文件的 gzip 内容，更新时需为新旧快照短暂共存预留空间。内部回退目录不作为历史版本接口。

独立数据域名可在反向代理中转发 `/api/v1/`、`/manifest.json`、上文列出的原始文件路径和所需的 `/game-assets/`、`/char-skins/`，允许 GET、HEAD 和跨域预检 OPTIONS。保持 URL 编码和 Range、条件请求头。不要将命令执行、日志、内部资源诊断等管理接口一并发布到数据域名。部署、同步和故障排查见[插件数据服务运行说明](.docs/common/插件数据服务.md)。

在仓库内准备好游戏资源后，可运行契约测试。全量回归需要先启动当前源码的服务，并使 Playwright Chromium 可用。

```bash
python -m pytest tests/test_public_api.py tests/test_plugin_api.py -q
MCP_SERVER_URL=http://127.0.0.1:9000/mcp python -m pytest tests/ -q
```
