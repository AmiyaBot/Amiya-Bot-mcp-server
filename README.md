# AmiyaBot MCP Server

[![GitHub Release](https://img.shields.io/github/v/release/AmiyaBot/Amiya-Bot-mcp-server)](https://github.com/AmiyaBot/Amiya-Bot-mcp-server/releases)
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)](https://www.python.org/)

AmiyaBot MCP Server 是面向《明日方舟》数据查询的 MCP 服务。它基于本地游戏资源提供结构化数据和图片卡片，并附带命令行工具 `amiyabot-cli`。

自 v1.3.0 起，服务提供[只读 JSON 数据 API](DATA_API.md)。第三方可以直接通过 HTTP GET 下载当前原始数据或查询结构化资料，无需 MCP 客户端。与现有服务共用端口和资源更新流程。

1.4.0 版本支持查询干员、技能、精英化与技能升级材料、模组、召唤物、皮肤、材料、关卡、敌人、公开招募、集成战略藏品与主题机制道具、卫戍协议盟约与策略和游戏术语。

## v1.4.0 更新

新增 13 个面向插件的 [GET 接口](DATA_API.md#插件数据-api)，可一次获取干员属性、职业关系和获取限制，按游戏 ID 发现头像、半身像、立绘、技能图标、档案和多语言语音。模拟寻访接口保留旧版机器人配置中的历史池、UP、排除项和权重。客户端负责具体玩法与玩家数据。

可先查询 `/api/v1/capabilities` 和 `/api/v1/version`。公共契约的版本号与服务发行版本独立。新增 JSON 接口支持 gzip、ETag 和条件请求，原结构化查询保持 `no-store`。

## v1.3.0 更新

- 新增 [JSON 数据 API](DATA_API.md)，可通过 `/manifest.json` 获取当前原始文件清单，按 SHA-256 增量同步，支持 gzip 和 ETag。
- 新增 23 个结构化查询接口，覆盖干员、材料、关卡、敌人、公开招募等资料。可从 `/api/v1/openapi.json` 获取接口定义。
- CLI 的 `skill` 和 `glossary` 命令支持 `--json` 输出。
- 新增罗德岛数据文献馆干员卡片样式，静态图片支持按需缩放与缓存校验。

## v1.1.3 更新

- 修复公开招募组合筛选，仅展示能够锁定四星及以上干员的标签组合。
- 不再展示可能招募到一至三星干员的组合，并更新结果图片缓存版本。

## v1.1.2 更新

- 新增可选竖版干员角色卡，采用罗德岛档案风格与手机长图排版。
- 全局配置 `PortraitAttributeCardEnabled` 默认关闭，支持 Docker 配置挂载与 Helm values 设置。
- 新版卡片优先精二默认立绘，缺少时回退初始立绘，不选择具名时装。
- 技能范围右对齐、潜能按等级单列展示，优化卫戍协议图标、价格与条件标签。

## v1.1.1 更新

- 盟约卡的所属棋子改为纵向列表，展示头像、名称、等阶和完整普通／精锐特质。
- 特质文案复用干员角色卡数据，相同文案与价格的普通／精锐条目合并展示。

## v1.1.0 更新

- 干员卡新增当期卫戍协议棋子信息：盟约、完整特质、价格和 I～VI 等阶标识；无相关信息的干员保持原排版。
- 新增盟约详情卡，展示盟约效果及所属棋子的头像、名称和等阶。
- 新增策略详情卡，展示发起人、主动／被动技能、使用限制和独立的解锁条件。
- 当期盟约与策略接入统一模糊搜索和分类选择卡。
- 放大盟约、策略大卡及搜索卡文字，改善效果说明和解锁条件的可读性。

## v1.0.9 更新

- 搜索与卡片生成解耦，`search` 不再自动渲染选择卡，减少搜索等待时间。
- 新增 `build_search_card(ids=[...])`，由 agent 根据上下文筛选候选后组装并展示卡片。
- 按选中 ID 的传入顺序计算 SHA-256 缓存键，相同候选序列可跨搜索复用。
- 客户端展示搜索候选时需调用新工具；卡片序号对应组装结果的 `data.items`。

## 功能

- 通过统一搜索查找干员、召唤物、皮肤、材料、关卡、敌人、集成战略藏品、剧目、骰子、密文板、构想、通宝、零件、卫戍协议盟约与策略
- 返回结构化数据，并为适合展示的内容生成图片卡片
- 通过 Streamable HTTP 提供 MCP 服务，可接入支持远程 MCP 的客户端
- 提供 CLI、Docker 和 Helm 三种使用方式
- 支持资源首次初始化、后台更新和版本查询
- 通过 `/manifest.json` 发现可下载的原始 JSON，支持 gzip、ETag 和增量同步
- 通过 `/api/v1/` 下的 GET 接口查询结构化数据，专用 OpenAPI 规范位于 `/api/v1/openapi.json`

当前提供 17 个 MCP 工具：

| 工具 | 用途 |
| --- | --- |
| `search` | 统一搜索入口，支持每小时同步的干员、敌人和材料常用别名；返回资源 ID 和真实类型，由 agent 根据上下文筛选候选 |
| `build_search_card` | 将筛选后的候选 ID 按传入顺序组装为分类选择卡 |
| `get_operator_basic_data` | 查询干员详情和干员卡片 |
| `get_operator_skill` | 查询干员完整技能列表及所有等级数据 |
| `get_operator_material` | 查询干员培养材料和材料卡片 |
| `get_operator_modules` | 查询干员模组和模组卡片 |
| `get_token_detail` | 查询召唤物详情和召唤物卡片 |
| `get_operator_skins` | 查询干员皮肤和指定皮肤卡片 |
| `get_material` | 查询材料详情、合成路线和关卡掉落 |
| `get_stage_data` | 查询关卡、地图、敌人和掉落信息 |
| `get_enemy_data` | 查询敌人能力、属性和关联单位 |
| `recruit_with_tag` | 根据公开招募标签查询可招募干员组合 |
| `get_integrated_strategy_collectible_detail` | 兼容旧客户端，按唯一 ID 查询集成战略藏品详情和卡片 |
| `get_integrated_strategy_item_detail` | 查询集成战略藏品、剧目、骰子、密文板、构想、通宝或零件详情和卡片 |
| `get_autochess_bond_detail` | 查询当期卫戍协议盟约效果、所属棋子和展示卡 |
| `get_autochess_strategy_detail` | 查询当期卫戍协议策略技能、解锁条件和展示卡 |
| `get_glossary` | 查询游戏术语及计算公式 |

除术语查询外，建议先调用 `search`，再将返回的 ID 传给对应的详情工具。

服务启动后会立即尝试同步旧版 AmiyaBot 全局别名表，之后每小时刷新一次。
别名参与精确、包含和相似度搜索，但不会形成独立的“别名”类型；命中项仍是
对应的干员、敌人或材料，并额外返回 `from_alias` 表示实际命中的别名。
同步失败时继续使用上一次成功的内存快照，不影响正式名称搜索。

统一搜索只返回候选数据，不自动生成选择卡。agent 应根据用户问题和对话
上下文排除明显无关的模糊匹配；需要展示候选或让用户选择时，调用
`build_search_card(ids=[...])` 并展示返回的 `card_image_url`。
上下文已能确定唯一目标时可直接查询详情，无相关候选时应调整关键词或说明未找到。
组装工具接受 1~20 个不重复 ID，图片中的序号从 1 开始，与组装结果的
`data.items` 顺序一致。选择卡使用选中 ID 按传入顺序编码为 JSON 数组后的
SHA-256 作为缓存键，不包含搜索词；相同 ID 和顺序可跨搜索复用卡片，
顺序不同则生成不同卡片。缓存保留内容指纹校验，并按条目数和字节数执行 LRU 淘汰。

## 运行 MCP 服务

可以通过 Docker、Helm 或本地安装运行 AmiyaBot MCP Server。

### Docker（推荐）

以下命令会创建持久化目录并启动 v1.4.0。

```bash
mkdir -p ./amiyabot-resources

docker run -d \
  --name amiyabot-mcp \
  -p 9000:9000 \
  -v "$(pwd)/amiyabot-resources:/app/resources" \
  hsyhhssyy/amiyabot-mcp:v1.4.0
```

首次启动时，容器会自动把游戏资源下载到挂载目录；所需时间取决于网络和磁盘性能。建议为资源、缓存和日志预留至少 20 GiB 空间。

### Helm

准备 `values.yaml`：

```yaml
config:
  baseUrl: https://amiyabot.example.com/

persistence:
  storageClass: nfs-client
  size: 20Gi

ingress:
  enabled: true
  className: nginx
  annotations:
    nginx.ingress.kubernetes.io/proxy-buffering: "off"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
    nginx.ingress.kubernetes.io/proxy-send-timeout: "3600"
  tls:
    enabled: true
    secretName: amiyabot-example-tls
```

使用上述配置安装 v1.4.0。

```bash
helm repo add amiyabot https://AmiyaBot.github.io/Amiya-Bot-mcp-server
helm repo update
helm upgrade --install amiyabot-mcp amiyabot/amiyabot-mcp \
  --version 1.4.0 \
  -f values.yaml
```

Chart 默认创建 PVC 并将其挂载到 `/app/resources`。已有 PVC 可以通过 `persistence.existingClaim` 指定；不需要 Ingress 时，将 `ingress.enabled` 设置为 `false`。Streamable HTTP 包含长连接响应，使用 NGINX Ingress 时建议关闭响应缓冲并调大读写超时，如上例所示。

如果 `config.baseUrl` 包含路径前缀，请同时确认 Ingress Controller 能正确转发该路径。Chart 默认关闭 MCP DNS rebinding protection，以兼容不同的反向代理地址；如需开启，可设置 `config.mcpDnsRebindingProtectionEnabled: true`，并确保 `baseUrl` 与实际访问域名一致。

### 本地安装

需要 Python 3.11 或更高版本、Git，以及用于图片渲染的 Playwright Chromium。

#### 一键安装

下面的命令会将 1.4.0 安装到 `~/.local/share/amiyabot-cli/venv`，并在 `~/.local/bin` 创建 `amiyabot-cli`。

```bash
curl -fsSL https://raw.githubusercontent.com/AmiyaBot/Amiya-Bot-mcp-server/v1.4.0/install.sh \
  | AMIYABOT_PIP_SOURCE="git+https://github.com/AmiyaBot/Amiya-Bot-mcp-server.git@v1.4.0" sh
```

如果 `~/.local/bin` 不在 `PATH` 中，安装脚本会显示需要加入 shell 配置的内容。

不需要图片渲染时，可以跳过 Chromium 安装：

```bash
curl -fsSL https://raw.githubusercontent.com/AmiyaBot/Amiya-Bot-mcp-server/v1.4.0/install.sh \
  | AMIYABOT_PIP_SOURCE="git+https://github.com/AmiyaBot/Amiya-Bot-mcp-server.git@v1.4.0" sh -s -- --no-playwright
```

#### 从源码安装

```bash
git clone --branch v1.4.0 --depth 1 https://github.com/AmiyaBot/Amiya-Bot-mcp-server.git
cd Amiya-Bot-mcp-server

python3 -m venv .venv
./.venv/bin/pip install -e .
./.venv/bin/playwright install chromium
```

验证安装：

```bash
./.venv/bin/amiyabot-cli --help
```

### 启动与健康检查

通过一键安装或源码安装时，使用以下命令启动 Web/MCP 服务：

```bash
amiyabot-cli web
```

Docker 和 Helm 部署会自动启动服务。服务就绪后，可以在服务所在机器上执行健康检查：

```bash
curl http://127.0.0.1:9000/rest/status
```

### 直接读取 JSON

启动服务后，可以在同一端口调用数据接口。原始表保持原文件内容，结构化查询返回 `version` 和 `data`，不生成卡片。

```bash
curl --compressed http://127.0.0.1:9000/manifest.json
curl --compressed http://127.0.0.1:9000/excel/character_table.json
curl -G --data-urlencode 'q=阿米娅' http://127.0.0.1:9000/api/v1/search
curl http://127.0.0.1:9000/api/v1/operators/char_002_amiya/skills
curl --compressed http://127.0.0.1:9000/api/v1/capabilities
curl --compressed 'http://127.0.0.1:9000/api/v1/operators/summary?limit=1000&is_obtainable=true'
curl --compressed http://127.0.0.1:9000/api/v1/operators/char_002_amiya/assets
curl --compressed 'http://127.0.0.1:9000/api/v1/gacha/pools?limit=1000'
```

[数据调用指南](DATA_API.md) 包含所有路径、参数、校验方式、错误码与部署注意事项。上述接口只提供当前数据，内部仍保留故障回退所需的资源。

### 服务端配置

程序会按从低到高的优先级合并以下 JSON 配置：

1. 安装包内置的 `data/config.json`
2. 全局配置文件
3. `resources/config.json`
4. 项目根目录的 `config.json`

Linux 全局配置默认位于 `~/.config/amiyabot-cli/config.json`；设置了 `XDG_CONFIG_HOME` 时，则位于 `$XDG_CONFIG_HOME/amiyabot-cli/config.json`。文件不存在时，程序会尝试自动创建 `{}`。

可用配置项：

| 配置项 | 用途 |
| --- | --- |
| `BaseUrl` | Web 服务的最终访问地址，用于生成卡片和静态资源 URL |
| `CommandServiceUrl` | CLI 执行单次命令时连接的服务地址 |
| `ResourcePath` | 游戏资源、缓存和日志所在目录 |
| `GameDataRepo` | 资源仓库地址 |
| `McpDnsRebindingProtectionEnabled` | 是否启用 MCP DNS rebinding protection |
| `PortraitAttributeCardEnabled` | 竖屏属性卡开关，默认 `false`；供支持竖屏排版的元素选择布局，`false` 表示使用旧版。已接入干员基础信息卡，其他卡片保持原布局 |
| `RemoteAssetDownloadConcurrency` | PRTS 等远程素材下载任务共享的最大并发数，默认 `3` |
| `SearchCardCacheMaxEntries` | 统一搜索选择卡最多缓存的结果集合数，默认 `128` |
| `SearchCardCacheMaxBytes` | 统一搜索选择卡缓存的总字节上限，默认 `268435456`（256 MiB） |
| `SearchCardCacheMaxEntryBytes` | 单个统一搜索选择卡缓存目录的字节上限，默认 `16777216`（16 MiB） |

新版干员角色卡优先使用游戏精英化映射中的精二默认立绘，映射或图片索引缺失时回退初始默认立绘，不使用商店或活动时装兜底。此规则仅作用于新版角色卡，旧版及其他卡片沿用原有立绘选择。

各模块通过应用上下文的 `context.cfg.PortraitAttributeCardEnabled` 查询开关；接收 `Config` 的模块直接读取 `cfg.PortraitAttributeCardEnabled`。应用入口使用 `src.app.config.load_from_disk()` 加载合并后的配置并共享给各模块，业务模块无需重复读文件。配置在启动时加载，修改后需重启进程。

例如，在全局配置文件中关闭竖屏属性卡：

```json
{
  "PortraitAttributeCardEnabled": false
}
```

Helm 部署对应 `config.portraitAttributeCardEnabled`，默认 `false`。后续新增全局配置项时，统一在 `src/app/config.py` 的 `Config`、`CONFIG_FIELDS` 和加载逻辑中声明，并同步内置配置与部署配置。

需要下载远程素材的任务应复用应用上下文中的下载管理器；单个请求可以独立设置超时、响应大小、允许主机和内容类型，所有请求共同受上述并发数限制：

```python
from src.app.remote_download_manager import (
    RemoteDownloadRequest,
    get_context_download_manager,
)

result = await get_context_download_manager(context).download(
    RemoteDownloadRequest(
        url="https://media.prts.wiki/path/to/asset.png",
        allowed_hosts=frozenset({"media.prts.wiki"}),
        allowed_content_types=frozenset({"image/png"}),
    )
)
```

批量任务可以调用同一管理器的 `download_many`；无需再自行创建并发信号量。

只覆盖本机 CLI 的服务地址时，可以使用：

```json
{
  "BaseUrl": "http://127.0.0.1:9000/",
  "CommandServiceUrl": "http://127.0.0.1:9000/"
}
```

服务通过域名或反向代理对外提供时，需要把 `BaseUrl` 设置为最终访问地址。`BaseUrl` 用于生成图片和静态资源链接，应包含协议、域名以及必要的路径前缀，并建议以 `/` 结尾。例如：

```json
{
  "BaseUrl": "https://amiyabot.example.com/"
}
```

使用 Docker 时，可以将该配置保存为 `config.json` 并挂载到容器中：

```bash
docker run -d \
  --name amiyabot-mcp \
  -p 9000:9000 \
  -v "$(pwd)/amiyabot-resources:/app/resources" \
  -v "$(pwd)/config.json:/app/config.json:ro" \
  hsyhhssyy/amiyabot-mcp:v1.4.0
```

## 图片与静态资源接口

图片与 MCP 同源同端口，按以下路径挂载：

| 挂载路径 | 内容 | `Cache-Control` |
|---|---|---|
| `/cards/search_selection` | 同一候选 ID 序列可更新内容的搜索选择卡 | `public, no-cache` |
| `/cards`（搜索选择卡除外） | 带资源版本或内容指纹的卡片 | `public, max-age=86400, immutable` |
| `/char-skins` | 干员立绘 | `public, no-cache` |
| `/integrated-strategy-collectible-icons` | 藏品图标 | `public, no-cache` |
| `/game-assets` | 当前资源版本的游戏素材 | `public, no-cache` |

响应 `Content-Type` 按文件扩展名给出（`.webp → image/webp`、`.png → image/png`、`.jpg → image/jpeg`），
这些图片类型不依赖宿主机的 MIME 数据库。`no-cache` 允许客户端保存图片，但再次使用前需向服务确认；
图片未变时返回 `304`，素材更新后返回新图片。静态文件接口的 `404`（文件不存在）、`405`（方法不支持）、
`416`（范围无效）等 HTTP 错误默认带有 `Cache-Control: no-store`；已有的缓存头保持不变，
404 保留真实状态码与 JSON body。

### 按需缩放

`/cards` 与 `/char-skins` 支持在 URL 后追加查询参数，按需返回等比缩放的 WEBP：

```text
http://127.0.0.1:9000/cards/<template>/<payload_key>/artifact.png?w=1080&q=85
http://127.0.0.1:9000/char-skins/char_1035_wisdel%231.webp?w=720
```

- `w`：目标宽度，16–2048 像素，等比缩小且不会放大。缺省或不是整数时返回原文件；超出范围的整数取最近边界值。
- `q`：WEBP 质量，1–100，缺省或不是整数时取 85；超出范围的整数取最近边界值。只有有效的 `w` 才会启用图片转换。
- 产物缓存在 `resources/cache/image_thumbs`，缓存命中时直接复用，源文件更新后重新生成。
  卡片与立绘各自最多保留 256 个缩略图、每类合计最多 128 MiB；空间不足时淘汰最近最少使用的产物。
  每个工作进程对每类挂载最多同时执行 2 个缓存读取或缩放任务；跨进程锁避免同一产物重复生成。
  单个缩略图最多 8 MiB，源图最多 33,554,432 像素（宽 × 高）；超限或转换失败时返回原图，
  并设置 `Cache-Control: no-store`，避免将临时降级结果长期缓存为缩略图。
- 带有效 `w` 时，`Range`、`HEAD` 与条件请求都针对转换后的 WEBP；匹配的 `ETag` 或 `Last-Modified` 条件可返回 `304`。
  没有有效 `w` 时沿用原文件的静态响应行为。

`get_operator_skins` 返回的 `立绘URL` 默认就是 `?w=720` 的展示图，宽度最多 720 像素，
高度按原图比例计算；`原图URL` 为未缩放原图。

## 接入 MCP 服务

新客户端建议通过 Streamable HTTP 连接单一 `/mcp` 端点。本机默认地址为：

```text
http://127.0.0.1:9000/mcp
```

如果 MCP 客户端与服务端不在同一台主机或同一个容器网络中，需要将 `127.0.0.1` 替换为客户端能够访问的最终域名或地址。迁移期内仍保留了旧 SSE 入口 `/mcp/sse`，新配置建议使用 Streamable HTTP。

### 通用客户端配置

常见的 MCP 客户端配置如下；不同客户端使用的字段名可能略有不同：

```json
{
  "mcpServers": {
    "amiya-mcp": {
      "transport": "streamable-http",
      "url": "http://127.0.0.1:9000/mcp"
    }
  }
}
```

部分客户端将 `transport` 的值命名为 `http` 或 `streamable_http`，请以该客户端的配置格式为准；服务端的端点路径均为 `/mcp`。

### AstrBot

AstrBot 将 Streamable HTTP 传输类型命名为 `streamable_http`（下划线），配置示例如下：

```json
{
  "transport": "streamable_http",
  "url": "http://127.0.0.1:9000/mcp"
}
```

不要在 AstrBot 中将 `transport` 写成 `streamable-http`（连字符）。当 AstrBot 不能识别该传输类型时，连接测试可能会向 `/mcp` 误发 GET 请求，并收到 `400 Bad Request: Missing session ID`。此错误通常表示客户端传输配置不匹配，不是 MCP 端点不可用。

### DeepSeek Harness

DeepSeek Harness 官方的 `@deepseek-ai/dsh-mcp-client` 已随 `dsh` CLI 提供，但默认 profile 不会启用任何 MCP 服务器。需要在 profile 的 `cordis.patch.yml` 中插入一个 MCP client 实例；这一行配置会同时启用官方 MCP 插件并连接 AmiyaBot MCP Server。

先运行一次 Harness 以初始化 `web` profile：

```bash
dsh web
```

默认配置文件位于 `~/.dsh/profiles/web/cordis.patch.yml`。如果设置了 `DSH_HOME`，则位于 `$DSH_HOME/profiles/web/cordis.patch.yml`；使用其他 profile 时，将路径中的 `web` 换成对应名称。

如果文件不存在，创建并写入以下内容；如果已有其他配置，将下面的 `insert` 项追加到现有顶层 YAML 数组中，不要覆盖原配置：

```yaml
- insert:
    - id: mcp-amiyabot
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: amiyabot
        transport: streamable-http
        url: http://127.0.0.1:9000/mcp
        toolCallTimeoutMs: 120000
```

保存后重启 Harness：

```bash
dsh web
```

Harness 会将 MCP 工具注册为带服务器命名空间的原生工具，例如 `search` 会显示为 `mcp__amiyabot__search`。可以用以下命令检查最终合并后的 profile 配置：

```bash
dsh --profile web --dump-config
```

如果 Harness 与 MCP 服务器不在同一台主机或同一个容器网络中，需要将 `url` 替换为 Harness 能够访问的最终地址，不能使用 MCP 服务器自己的 `127.0.0.1`。更多配置项参见 [DeepSeek Harness 官方 MCP client 文档](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)。

## CLI 使用

```bash
# 进入交互模式
amiyabot-cli

# 执行单次查询
amiyabot-cli op 阿米娅
amiyabot-cli material 银灰
amiyabot-cli glossary 攻击力

# 以 JSON 读取全部技能等级和术语解释
amiyabot-cli --json skill 阿米娅
amiyabot-cli --json glossary 攻击力

# 查看详细的命令服务连接过程
amiyabot-cli --verbose op 阿米娅

# 连接另一台 AmiyaBot MCP Server
amiyabot-cli --url https://amiyabot.example.com/ op 阿米娅
```

常用管理命令：

| 命令 | 用途 |
| --- | --- |
| `config-path` | 查看所有参与合并的配置文件路径 |
| `resource-version` | 查看当前资源版本 |
| `resource-update` | 在后台触发资源更新 |
| `resource-update-status` | 查看最近一次资源更新的状态和结果 |

如果本地没有资源数据，先执行：

```bash
amiyabot-cli resource-update
amiyabot-cli resource-update-status
```

Web 服务每 60 秒执行一次轻量资源可读性检查，每 15 分钟检查一次远端更新。资源异常时会立即进入自动恢复；所有更新和恢复都在 `resources/runtime/resource-updates/` 的独立事务目录中完成。只有 Git 拉取、解压、权限归一、必需 JSON 校验和候选 Bundle 构建全部成功后，服务才会通过 `resources/runtime/active-resource-release.json` 原子切换到 `resources/releases/<release-id>/`。在线版本不会被原地覆盖，清单同时保留上一有效版本用于回退。

`/health/ready` 表示当前 Bundle 与其磁盘资源均可用；异常时 Pod 会先退出 Service 流量。`/health/live` 只会在连续 3 次自动恢复失败且内存中没有有效 Bundle 后返回失败，让 Kubernetes 重启容器。Git、解压或发布事务持锁期间 liveness 不会失败。Helm 的 PreStop 最多等待 840 秒让资源事务结束，Pod 总终止宽限期默认是 900 秒。

旧版 `resources/assets/` 与 `resources/gamedata/` 会继续作为首次启动的只读来源；第一次成功更新后自动迁移到版本化发布目录。执行单次 CLI 查询时，如果本地命令服务尚未运行，CLI 会尝试自动在后台启动它。

## 升级

模拟寻访配置独立按小时同步，失败时保留上次有效配置。图片和语音仅在请求具体文件时按需下载。Docker 和 Kubernetes 部署请保留可写资源卷，核对外部 `BaseUrl` 前缀、媒体路径和出站网络，详见[插件数据服务运行说明](.docs/common/插件数据服务.md)。

- Docker：拉取目标版本镜像后，用相同的端口、配置和资源目录重新创建容器。`/app/resources` 已正确挂载时，资源和缓存会保留。
- Helm：更新仓库后执行 `helm upgrade`，并通过 `--version` 固定目标 Chart 版本。
- 一键安装：将命令中的版本号替换为目标版本后重新执行，安装脚本会升级现有虚拟环境。

建议始终使用明确的版本号，不要依赖可变镜像标签。

## 常见问题

### 图片链接无法访问

检查 `BaseUrl` 是否为 MCP 客户端可访问的地址。远程客户端不能使用服务端自己的 `127.0.0.1`。

### 返回 `421 Invalid Host header`

启用了 `McpDnsRebindingProtectionEnabled` 时，访问域名需要与 `BaseUrl` 一致。也可以在可信的反向代理环境中关闭该选项。

### 没有生成图片卡片

检查 `/rest/status` 返回的 `playwright.ready`。本地安装还可以重新执行：

```bash
playwright install chromium
```

结构化数据不依赖卡片生成，Playwright 不可用时仍可查询。

### 可以直接暴露到公网吗

服务本身不提供访问认证。公网部署时，请通过反向代理、访问控制或防火墙限制访问，并启用 HTTPS。

## 项目地址

<https://github.com/AmiyaBot/Amiya-Bot-mcp-server>
