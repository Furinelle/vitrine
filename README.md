# Vitrine · Cloudflare 自托管图库

部署在 Cloudflare Workers 上的二次元插画图库，配合 [hanabi](https://github.com/Furinelle/hanabi) 使用：hanabi 审批通过的作品连同原图、标签一起入库，公开页面按来源、标签、关键词浏览，管理后台负责编辑、下线和相似图审核。

当前版本 **v0.2.0** · Rust（workers-rs，编译为 WASM）+ R2 + D1 · 跑在 Workers 免费版上。

## 概览

### 架构

```mermaid
flowchart LR
    H[hanabi] -->|"1. prepare（Bearer）"| W
    H -->|"2. 预签名 PUT 直传"| R2[("R2<br/>原图")]
    H -->|"3. commit"| W
    U[访客] -->|浏览 / 筛选| W["Worker<br/>Rust · workers-rs"]
    A[管理员] -->|"Cloudflare Access + 登录"| W
    W --- D1[("D1<br/>作品 · 标签 · 指纹")]
    W --- R2
    O["Oracle 服务器<br/>相似图计算 · 冷存储"] -->|指纹与分组结果| W
    W -.->|R2 未命中时回源| O
```

- **Worker**（[`src/lib.rs`](src/lib.rs)）：公开 API、管理后台 API、入库接口和 `/media` 图片出口，静态页面在 `public/`。
- **R2** 存原图，**D1** 存作品、图片、标签、指纹和审核记录，共 24 个迁移。
- **Oracle 服务器**上跑两件 Worker 免费版做不了的事：每天计算相似图分组（原生 Rust 程序 + CLIP），以及 R2 超过 8 GB 时把最早的原图搬到本地盘做冷存储。

### 技术栈

| 方面 | 用到的 |
|---|---|
| Worker | Rust、workers-rs、wasm-bindgen |
| 存储 | Cloudflare R2、D1（SQLite）、Cache API |
| 安全 | Cloudflare Access、HMAC 签名 cookie、CSRF 同源校验、限速绑定、CSP / HSTS |
| 前端 | 原生 HTML / CSS / JavaScript |
| 离线计算 | Rust（`vitrine-similar`）、Python（CLIP、局部图匹配、冷存储） |
| 测试 | cargo test、Node 前端测试、Python 集成测试（临时 D1 / R2） |

### 设计要点

- **图片不经过 Worker**：入库分三步，先 `prepare` 校验清单并返回预签名地址，客户端直传 R2，再 `commit`。单次请求 CPU 约 3–11 ms，避开免费版 10 ms 上限（超限会报 1102）。签名里带 SHA-256，`commit` 时再核对大小、哈希和文件头魔数。
- **幂等入库**：`Idempotency-Key` 相同且内容相同的重试直接复用已提交的回执，内容不同返回 409；元数据、审计和回执在同一个 D1 batch 里提交。
- **去重分两层**：入库时按指纹找严格相同的图，只保留画质最高的一份；相似图和局部截图由 Oracle 每天计算分组，在后台人工审核。指纹由 hanabi 和 Oracle 算好再上传，Worker 不解码图片。
- **删除可恢复**：删图先把原图备份到 `review-trash/`，D1 只控制可见性；有频道映射时同步删除 Telegram 消息，删除失败不回滚图库。
- **免费额度内运行**：缩略图用 Cache API 存在边缘；公开标签统计按目录版本缓存；R2 快满 10 GB 免费额度时自动冷存储到 Oracle，`/media` 在 R2 未命中时回源。

### 测试

91 个 Rust 单元测试，另有 Node 前端测试和 19 个 Python 测试脚本。`npm run check` 跑格式、clippy、单元测试、前端测试和 WASM 构建；`npm run test:integration` 在临时 D1 / R2 上跑完整 HTTP 回归，覆盖浏览、安全、后台、去重并发、撤销和 96 MiB 流式入库。

## 文档目录

[版本与部署状态](#版本与部署状态) · [部署](#部署) · [API](#api) · [与 hanabi 的行为](#与-hanabi-的行为) · [本地开发](#本地开发) · [公开访问版本](#公开访问版本)

## 版本与部署状态

当前源码版本 **v0.2.0**，通过 GitHub Release 提供源码；不是 npm 或 crates.io 软件包。包括公开图库、同源管理后台、可撤销审核、Oracle 相似图计算及原生流式入库。发布记录见 [部署与验收](docs/public-release-2026-10-08.md)。

2026-10-11 v0.2.0 已部署到生产 Worker `69de2943-9efd-4958-ad94-4d7c6251ddef`，线上 WASM 与该版本 release 构建逐字节相同，三条临时入库计时日志已移除。部署保留原 D1/R2、变量、密钥、限速与运行时设置，没有远端迁移；Oracle 分组器及脚本与源码一致，无需重建或重启。GitHub 源码发布与生产部署仍是独立操作。

## 部署

```bash
cd vitrine
npm ci

# 1) 创建 D1 + R2（账号内执行一次）
npx wrangler d1 create vitrine
npx wrangler r2 bucket create vitrine-media

# 2) 把输出的 database_id 填进 wrangler.jsonc 的 d1_databases[0].database_id
#    新部署同时把 database_name / bucket_name 改成上面的资源名。
#    现有 gallery.fontaine.blue 生产环境保留原 D1/R2 名称，避免迁移数据。

# 3) 远端建表
npm run db:remote

# 4) 入库密钥
npx wrangler secret put INGEST_TOKEN
# 粘贴一长串随机 token

# 5) 部署
npm run deploy
```

生产入口为 `https://gallery.fontaine.blue`，写到 hanabi：

```toml
[gallery]
endpoint = "https://gallery.fontaine.blue"
# token 建议放环境变量 HANABI_GALLERY_TOKEN，勿提交仓库
token = ""
```

```bash
export HANABI_GALLERY_TOKEN='与 INGEST_TOKEN 相同'
```

## API

### `POST /api/ingest/prepare` · `POST /api/ingest/commit`

Hanabi 的默认入库方式。图片字节不经过 Worker，单次请求 CPU 约 3–11 ms，避免免费版 10 ms 上限在批量审批时触发 1102。

Header：`Authorization: Bearer <INGEST_TOKEN>`、`Idempotency-Key`（与 multipart 相同语义）。Body 为 JSON：

| 字段 | 说明 |
|---|---|
| `meta` | 与 multipart 的 `meta` 相同的 JSON **字符串** |
| `files[]` | `name`、`content_type`、`size`、`sha256`（64 位小写十六进制），可选 `fingerprint`（与 `PUT /api/catalog/fingerprints` 同格式，省略 `r2_key`；其 `content_sha256`、`bytes` 必须与该文件一致） |
| `ingest_id` | 仅 commit：prepare 返回的值 |

1. `prepare` 校验清单（数量、大小、MIME）后返回 `ingest_id` 和每页的 `uploads[]`（`url`、`headers`）。同一 `Idempotency-Key` 已提交过时直接返回原回执，没有 `uploads`。
2. 调用方按 `headers` 原样 `PUT` 到 `url`（15 分钟有效）。签名包含 `x-amz-checksum-sha256`，内容与清单不符时 R2 返回 `400 BadDigest`。
3. `commit` 逐页读取对象，核对大小、R2 记录的 SHA-256 和文件头魔数，不符返回 422；之后与 multipart 走同一 D1 batch、审计与对账逻辑，响应格式相同。

带 `fingerprint` 的页面，指纹与图片在同一 D1 batch 写入；提交成功后逐页查找其他在线作品中的严格同图（与相似图分组相同的 `strict` 判定），只保留画质最高的一份：先比像素数，再比文件大小，都相同则保留先入库的。其余副本走与 admin 相同的可恢复单图删除（备份到 `review-trash/`、更新 D1、删除对应 Telegram 消息），决策 ID 为 `dedup-…`；在 admin 恢复过的副本不会被再次删除。去重失败不影响入库结果，可用 `POST /api/catalog/dedup`（Bearer，`{"r2_key": "..."}`）对单张图重跑。相似但不严格相同的图片仍进入 admin 相似图审批。

预签名需要 secrets `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY`（只授权 `vitrine-media` 的对象读写）和变量 `R2_S3_HOST`、`R2_BUCKET_NAME`。上传后未 commit 的对象不会被自动清理。

### `POST /api/ingest`

Header: `Authorization: Bearer <INGEST_TOKEN>`  
Body: `multipart/form-data`

| 字段 | 说明 |
|---|---|
| `meta` | JSON：`source`, `source_id`, `source_url`, `title`, `author_name`, `author_url`, `tags[]`, `origin` |
| `files` | 一张或多张图片（可重复字段名） |

可带 `Idempotency-Key`；相同 key 与内容重试复用已提交回执，不同内容返回 409。R2 上传完成后，元数据、成功审计及回执在同一 D1 batch 提交。如果提交确认丢失，会补读本次成功审计或现有回执；仅确认成功才返回成功，补读失败仍返回失败且保留原图。D1 错误无法可靠区分回滚与提交后响应丢失，因此失败尝试可能留下未引用的 R2 对象，不会自动清理这些结果不明的对象；调用方应使用原 key 重试。此处使用普通 D1 绑定，按 [D1 文档](https://developers.cloudflare.com/d1/worker-api/d1-database/) 读取 primary，不启用读副本 Sessions。

入库限制：最多 40 个文件、单文件 50 MiB、单次请求总计 100 MiB。可选 `telegram_publication`（`chat_id`、`message_ids`、`publish_state=full|partial`）会写入 D1 `telegram_publications`。

### `GET /api/catalog`

Header: `Authorization: Bearer <INGEST_TOKEN>`

列出仍在线的作品图片。批量同步使用 `after=<image id>`（首批为空）主键游标，响应含 `catalog_id` 与 `next_cursor`；`fingerprints=1` 同时返回当前指纹的规范化 JSON SHA-256 摘要 `fingerprint_digest`，缺失时为 null，供 Hanabi 只上传变化项。未带 `after` 的旧 OFFSET 协议保留兼容。可加 `work_id=<source:id>` 只读取该作品的完整分页组，供 Hanabi 相似图审批展示图库原图。现有 `POST /api/catalog/prune` 按图片 key 做可恢复删除；同一 `decision_id` 仅允许相同保留 key 和删除集合重放（集合顺序可变），更换计划返回 409 且不删除对象。

### 目录快照与离线差异

`tools/catalog_snapshot.py` 复用目录 Bearer API，只 GET 元数据，不下载媒体、不写 Worker/D1/R2。凭据沿用 `HANABI_GALLERY_TOKEN` 环境变量，或显式指定已有 env 文件（不在命令行传 token）：

```bash
python3 tools/catalog_snapshot.py snapshot --env /path/to/existing.env --output catalog-before.jsonl
# 下一次核验时保存另一份完整文件
python3 tools/catalog_snapshot.py snapshot --env /path/to/existing.env --output catalog-after.jsonl
python3 tools/catalog_snapshot.py diff catalog-before.jsonl catalog-after.jsonl > catalog-changes.json
```

可用 `--endpoint https://your-gallery.example` 指定 HTTPS origin。HTTP 仅允许 loopback fixture；不跟随重定向。`diff` 完全离线，不需要凭据，按 `catalog_id` 返回新增、移除及字段变化与数量摘要。比较字段限于现有 catalog 的作品/来源/标题、图片 key/页码/大小/类型/SHA-256 和指纹摘要；不会泛化导出额外 API 字段。

JSONL 按图片 ID 严格递增，每份文件含格式/来源/版本头、图片行及数量/SHA-256 完整性尾。读完所有游标且前后 generation 相同才原子替换目标文件；重复 ID、异常游标、请求/解析失败、超限或版本变化都会清理 owner-only 临时文件并保留旧文件。摘要只覆盖图片行，便于核对内容。被 SIGKILL/断电中止时可能遗留 `0600` 的 `.partial` 文件，旧完整文件不会被提前替换；这些残片不能通过完整性校验，可手动清理。`diff` 拒绝截断、摘要/数量不符或来源不同的文件。

前后 generation 检查依赖现有变更触发器，并非跨请求数据库事务；持续入库时可能需要稍后重试，校验后发生的新变更会留到下一份快照。此工具不验证 R2 对象是否存在或媒体字节是否正确，也不是媒体、Telegram mapping 或完整数据库备份。每页最多 100 项，另有两次轻量版本查询；单次响应上限 8 MiB、图片行总量上限 128 MiB。

离线回归：`python3 tools/test_catalog_snapshot.py`（临时文件及本地 HTTP fixture，无真实凭据/生产访问）；也包含在 `npm run test:offline`。

### `PUT /api/catalog/fingerprints`

Header: `Authorization: Bearer <INGEST_TOKEN>`

Oracle / Hanabi 指纹同步写入感知哈希（hex，最多 50 条）。相同内容为真正 no-op，不更新 timestamp、不增加版本；`upserted` 仍表示接受条数。CLIP PUT 同样跳过内容相同的写入。Worker 不解图。路径在 `/api/catalog` 下，只接受 Bearer。

### `GET /api/admin/similar` · `POST /api/admin/similar/delete`

Cookie。读取 Oracle 预先计算的相似结果；Worker 不再现场计算或聚类。目录变化后，Worker 只按缓存候选的 key 核验当前在线成员、特征与保留项；仍有效的旧候选可继续审批，无法核验的候选暂不显示。新增候选由下一轮 Oracle 扫描发现；尚无可用结果时返回 `pending: true`。相似页按张去重。候选按与保留图的接近程度排序，最接近的在前，最多 100 组；用「保留整组」跳过的组在截断前剔除，不占名额。只删一部分时，留下的两张及以上图片记为已跳过，下一轮不再成组。删除请求必须包含 `items: [{r2_key, decision_id}]`，每项 `decision_id` 为稳定的 `sim-UUID`，重试复用原 ID，并携带该组未选择删除的 `keep_r2_keys`。删除事务校验保留图片的 key、作品和版本，避免并发/迟到计划把最后一张也删掉。响应逐项返回 `results` 与 `partial/deleted/failed`，客户端保留未完成批次。Telegram 失败或无法确认时返回精确 targets，不将其报告为已删除。删除走 `image-review` 回收站；有频道 mapping 时 Worker 用 `TELEGRAM_BOT_TOKEN` 调 `deleteMessage`。Bot 失败不回滚图库删除。`GET /api/admin/fingerprints/status` 看覆盖率。

同一作品内的页面也参与 CLIP 分组（抖音图文常把同一张图或它的差分、换背景版本连发），但同作品的页面只进人工审批，永远不进自动清理。Oracle 另用像素验证「局部图」：CLIP 接近且形状不同的图对（同作品 ≥0.75、跨作品 ≥0.90），把小图按各种缩放在大图上滑动求归一化互相关，覆盖不到大图 90%、且最高分 ≥0.9（或 ≥0.8 且覆盖至少 15%）的记为截取；每张原图和从它截出的局部图组成一组，标注为 `crop <分数>`，保留原图。

`junk` 列出疑似杂图（App/设置/聊天截图、教程图、文字图、空白或全黑图、梗图、游戏截图等）：用已存的 CLIP 向量与 `src/junk_prompts.json` 中的正常插画描述和杂图描述做零样本分类，杂图描述的概率合计 ≥0.6 即列出（与哪条描述都不像的图约为 0.52），按分数从高到低最多 300 张。描述由 `tools/junk_prompts.py` 在 Oracle 的 CLIP 环境里生成，改描述后重新生成该文件。admin「杂图审批」页默认勾选 ≥0.9 的图，删除走与相似图相同的 `/api/admin/similar/delete`；`POST /api/admin/similar/skip` 带 `singles: [r2_key...]`（最多 300 个）把图记为「不是杂图」，每张存为只含自身的跳过记录，此后不再列出。

### Oracle 相似图计算

`GET /api/catalog/similar/snapshot` 默认只读取版本和结果是否最新，`?counts=1` 才读取按版本缓存的输入数量；`GET /api/catalog/similar/input` 用 `after` / `next_cursor` 游标按版本分页导出 fingerprints / clip / skips（跳过记录没有声明数量，也不改变版本）；上次结果之后有新的跳过记录时 `result_fresh` 为 false，下一轮重算补位；`POST /api/catalog/similar/result` 原子接收该版本的完整结果，过期返回 409。三个接口都只接受已有 catalog Bearer 凭据，不对访客公开。结果请求上限 4 MiB。

`cargo build --release --locked --bin vitrine-similar` 构建原生计算程序，复用与 Worker 旧实现相同的严格去重和相似聚类算法。Oracle 的 `tools/similar_compute.py` 每天北京时间 08:15 运行，先检查版本；没有变化且已完成扫描时直接结束。有变化时补齐缺失 CLIP（Oracle 四核），再读取输入、验证局部图（`tools/crop_match.py`，缩略图和每对结果缓存在 Oracle，每天只验证涉及新图的图对）并计算分组和杂图。后台统计按数据版本缓存，等待结果每 5 分钟检查一次；D1 日额度耗尽时停止自动重试。部署、资源上限和回滚见 [Oracle runner](deploy/oracle-similar/README.md)。

### `PUT /api/catalog/publications`

Header: `Authorization: Bearer <INGEST_TOKEN>`

回填精确的频道 publication 映射。仅接受在线作品；相同 payload 幂等，冲突返回 409。

### `POST /api/catalog/retract`

Header: `Authorization: Bearer <INGEST_TOKEN>`

按作品 ID 撤回刚入库的一条作品：备份 R2 到 `review-trash/<decision_id>/...`，删除 images/work_tags，软删除 works 与 telegram_publications。不要求 keep 作品，也不要求 Telegram mapping。已撤回且没有当前图片的作品返回 `replayed=true`；仅人工下线仍须完成撤回。供 Hanabi `/undo` 撤回「发送并入库」。

### `POST /api/catalog/prune-works`

Header: `Authorization: Bearer <INGEST_TOKEN>`

按整部作品删除相似审核中落选的作品：先备份 R2 到 `review-trash/<decision_id>/...`，再在同一 D1 batch 中写入 `catalog_work_prune_receipts`、删除 images/work_tags、软删除 works。每个落选作品必须已有完整的在线 Telegram mapping，否则 409 且不做任何变更。同一 `decision_id` 重放会重试删除已记录的原 R2 key 并返回存储的 Telegram targets。

Hanabi 拿到 targets 后删除对应频道消息，再调用 `POST /api/catalog/prune-works/telegram-result` 把 receipt 标为 complete。没有 mapping 的历史作品只能先精确回填，不能走这条破坏路径。现有 `/api/catalog/prune` 图片 key 接口保持兼容，但相似审核不再使用它。

### 后台 `/admin`

同源管理页：改标题/作者/标签，删/恢复单图，下线整部作品（只写 `works.deleted_at`，不动频道），以及「相似图」按张去重。登录用现有 `INGEST_TOKEN`，Worker 发 HttpOnly cookie。频道删帖另需 `npx wrangler secret put TELEGRAM_BOT_TOKEN`。首次部署须按顺序应用迁移 `0001`–`0023`；已有实例先核对实际迁移状态，保留 D1 备份与回滚方案，再由操作者执行 `npm run db:remote`。

后台在 Cloudflare Access 后面：应用「Vitrine 后台」覆盖 `gallery.fontaine.blue/admin` 和 `/api/admin`，策略为仅本人（邮箱验证码，会话 720 小时）。过了 Access 仍要用 token 登录，另有登录限速、签名 cookie 与 CSRF。采集和运维脚本走 `/api/catalog`、`/api/ingest`、`/api/storage`（Bearer），不经过 Access。

zone `fontaine.blue` 有一条自定义规则（拦截 `gallery.fontaine.blue/cdn-cgi/image/*`，让缩图都走 `/media` 的可见性校验）和一条限速规则（`gallery.fontaine.blue/media/*` 每 IP 每 10 秒超过 200 次即拦 10 秒；免费版只有这一条，且在 Worker 之前生效）。Worker 内另有三个限速绑定：登录 5、公开 API 120、图片 600，均为每分钟每 IP。它们按机器本地计数，只对复用连接的客户端可靠，逐请求新开连接可以绕过。Worker 的 workers.dev / preview 入口已关闭，生产只用自定义域。

R2 桶 `vitrine-media` 另有公开自定义域 `img.furina.ai`（图床直链、log.furina.ai 的 `bench/` 图片），它直接读 R2，不经过 D1 可见性校验。清理桶内对象时保留 `bench/` 和 `images.r2_key` 引用的对象。

### `GET /api/admin/session` · `POST /api/admin/login` · `POST /api/admin/logout`

Login body：`{ "token": "<INGEST_TOKEN>" }`。只认 cookie，不认 Bearer。写操作要求 `Origin` 同源。

### `PATCH /api/admin/works/<URL 编码的 work_id>`

Cookie。可改 `title`、`author_name`、`author_url`、`tags`。缺省字段不动；`tags` 一旦出现即整表替换。

### `POST /api/admin/works/<URL 编码的 work_id>/hide`

Cookie。只软删除作品并保留图片。已下线返回 `replayed: true`。人工下线会在后续重新入库时保留，必须明确恢复；不要用 `retract` 代替。

### `GET /api/admin/works?status=active|hidden` · `GET /api/admin/works/<work_id>`

仅管理员 cookie 可以读取下线列表和详情。下线媒体只允许管理员读取，响应 `private, no-store`；回收站备份仍不可访问。

### `POST /api/admin/works/<work_id>/restore`

仅恢复手工下线且图片元数据、原图完整性、版本均匹配的作品。不恢复已 prune/retract 的内容，也不复用过期单图快照。重复调用幂等。后台切换作品、关闭编辑器、退出前会保护未保存的修改。

### `GET /api/works?source=&tag=&q=&month=&limit=&offset=&cursor=`

按 `created_at DESC, id DESC` 稳定排序。`month=YYYY-MM` 只返回该收藏月份（北京时间）的作品。`tag` 可用逗号分隔多个标签（最多 64 个），返回带有其中任一标签的作品，每件作品只出现一次；单个标签的行为不变。新网页使用 `next_cursor` 继续浏览，避免新入库/下线移动 offset 导致漏项；旧 offset 客户端保持兼容。搜索中的 `%` / `_` 按普通文字处理。

### `GET /api/works/<URL 编码的 work_id>`

公开返回 `work` 元数据及 `images` 完整图片列表，按原页码排序；已下线作品返回 404。公开元数据不含内部采集 `origin`。网页用此接口浏览多图作品，无需把图库管理令牌交给浏览器。

### `POST /api/catalog/image-review`

使用管理 Bearer token **或** 后台 cookie（仅此 catalog 接口认 cookie），提交 `decision_id`、`r2_key` 和 `action=prepare|delete|restore`。后台调用时加 `allow_missing_telegram: true`。`retract` / `prune-works` 仍只认 Bearer。单图删除保留不可变 R2 原图与恢复副本，通过 D1 控制可见性；`/media` 只提供仍在线的图片，备份不公开。图片使用 ETag 重验证，撤销不再与迟到的物理删除竞争。

整作品撤回、清理或重新入库会使旧单图快照失效，返回 409。`restore` 也可取消仍为 `prepared` 的删除；调用方必须等远端确认后再完成本地撤销。迁移 0006 增加作品版本与媒体索引，旧无版本快照保守拒绝。

### `GET /api/tags` · `GET /api/sources` · `GET /api/months`

标签支持 `q`、`limit`（最多 1000）、`offset` 和 `order=name`，通过 `next_offset` 遍历全部在线标签；网页一次取全部标签，在前端分组和搜索。`/api/months` 接受与 `/api/works` 相同的 `source`、`tag`、`q`，返回按北京时间划分的各收藏月份作品数（新到旧），按筛选条件和目录版本缓存。网页用它的合计算出页数：每页 15 件，按一大、四中、十小排成展厅；展厅上方按作品（游戏）分章，选中作品或角色后出现该作品的角色行，章节就是标签筛选。

### `GET /media/<r2_key>`

可加 `?width=160|640|1280|1920` 读取预设缩略图。原图与缩略图都先检查 D1 在线状态。原图在浏览器缓存 1 小时；缩略图在浏览器缓存 7 天，并由 Worker 用 Cache API 在边缘保存成品（响应头 `X-Thumb-Cache: HIT|MISS`），命中时不再经过图片转换和 R2。浏览器不再直接请求 `/cdn-cgi/image/`；gallery 域名已拦截旧裸变换入口（规则 `e41a69a481324622bd194a9c1eeedd12`），以免旧缓存绕开 Worker。`npm run test:public` 只读验收正式站，包括真实缩图尺寸，避免将返回原图的 200 误认为优化成功。

### R2 冷存（Oracle）

R2 免费存储是每账号 10 GB-month。`deploy/oracle-cold/cold_store.py archive` 每 6 小时在 Oracle 运行一次：桶超过 8 GB 时，按 D1 `images.created_at` 从最早入库的图库原图开始，复制到 Oracle `/var/lib/vitrine-cold/objects/<r2_key>`，核对大小、SHA-256 和单段上传的 MD5 ETag 后，调用 `POST /api/storage/archive` 删除 R2 副本，直到降到 7.5 GB。Worker 删除前会再次确认 R2 ETag 未变、冷存副本大小一致。`review-trash/`、`bench/` 等非图库对象不搬。

`/media/<r2_key>` 在 R2 未命中时向 `COLD_STORE_URL`（Cloudflare Tunnel `vitrine-cold.fontaine.blue` → Oracle `127.0.0.1:8797`）回源，可见性检查、缩略图和缓存头不变。删除备份到 `review-trash/` 及其恢复会在冷存内用硬链接复制；作品恢复的原图校验也会查冷存。冷存接口和 `/api/storage/*` 都用 `INGEST_TOKEN` Bearer 鉴权。永久删除只删 R2，已归档的冷存文件会留在 Oracle 盘上，但 D1 没有对应图片后 `/media` 不再返回它。

部署：`cold_store.py` 放到 `/home/ubuntu/vitrine-cold/`，安装 `vitrine-cold.service`（常驻读服务）、`vitrine-cold-archive.service` 与 `.timer`，以及 `cloudflared-vitrine-cold.service`（配置 `/etc/cloudflared/vitrine-cold.yml`）。离线测试：`python3 deploy/oracle-cold/test_cold_store.py`（读服务部分需要 Linux xattr）。

## 与 hanabi 的行为

| 操作 | 频道 | 图库 |
|---|---|---|
| ✅ 发送到频道 | 发 | 否 |
| 📦 发送并入库 | 发 | 是（帖子自带 tags） |
| ❌ 丢弃 | 否 | 否 |
| `/approve` 一键批准 | 发 | 否 |
| 手动发单作品链接直发 | 发 | 是（若已配置 gallery） |

## 本地开发

Worker 实现已迁到 **Rust / workers-rs**（`src/lib.rs`）。`src/index.ts` 与 `public/` 仍保留作对照与前端静态页。

```bash
# 依赖
npm ci
# 需已安装 Rust + wasm32-unknown-unknown + worker-build
# rustup target add wasm32-unknown-unknown
# cargo install worker-build

npm run db:local    # 仅本地应用 D1 迁移 0001–0017
npm run build:dev   # worker-build --dev → build/worker/shim.mjs
npx wrangler dev

# 质量检查（不部署）
CARGO_BUILD_JOBS=2 npm run check  # Rust、前端、Oracle 离线回归和 WASM 构建
CARGO_BUILD_JOBS=2 npm run test:recovery  # 实际 WASM 的提交确认丢失、重试和删除回执故障注入
CARGO_BUILD_JOBS=2 npm run test:integration  # 独立临时 D1/R2 的完整 HTTP 回归
npm run build       # release Worker 构建；不部署
```

开发只使用 `npm run db:local`。`0004_telegram_publications.sql` 建立频道映射及整作品清理回执，后续迁移补齐单图审核、特征、相似缓存、目录版本和查询索引。

`npm run db:remote` 仅由获授权的操作者执行。已有生产实例须先导出/备份 D1、核对目标和待应用迁移；本地开发和自动回归均不得使用远端迁移。

## 公开访问版本

- 公共页面使用独立 `public/gallery.css`；管理后台继续使用既有 `public/styles.css`，避免公开页重构影响管理布局。
- 稳定的按行网格、固定图片占位、自动分页、筛选浏览历史、作品与页码分享链接、键盘/触摸切图、深浅外观、失败重试及标签索引。图库不区分 R18，入库与后台都不再读写该标记（`0023` 已删除 `works.is_r18`）。
- 前后台共用 theme.css / theme.js。悬浮控件以 WebGL 采样视口内已加载的同源缩略图，沿胶囊边缘折射；未采样文字使用 CSS 背景模糊。无 WebGL 时保留 CSS 材质；减少透明度/高对比时使用实色。图库本身不加模糊、不裁切。
- 登录按 IP/Cloudflare 机房限制 5 次/分钟，公开列表/详情/标签/来源 API 为 120 次/分钟。该机制并非全局硬配额，不能替代 Cloudflare DDoS 防护。配置绑定必须随 Worker 一起部署。
- 静态资源与 Worker 响应均提供 CSP、防 iframe、nosniff、Referrer/Permissions Policy 与 HSTS；后台 cookie 使用 HMAC-SHA256、HttpOnly、Secure（HTTPS）、SameSite=Lax。更新后旧会话需要重新登录，入库 Bearer token 不变。
- JSON 写入上限 1 MiB，登录 16 KiB，包括无 Content-Length 的分块请求；入库保留现有 40 文件/50 MiB 单文件/100 MiB 总量，读取内容前先验文件大小。只将 12 字节魔数读入 WASM，以原生 DigestStream 计算 SHA-256，并将原生文件流上传 R2；multipart 解析仍由 runtime 管理。免费 Workers 的 CPU 上限仍可能使大请求报 1102，本地大文件通过不代表生产配额问题彻底消失。

本地回归使用可丢弃的独立 D1/R2 state，**不得指向生产**：

```bash
npx wrangler d1 migrations apply DB --local --persist-to /tmp/vitrine-test-state
npm run build:dev
npx wrangler dev --local --ip 127.0.0.1 --port 18787 \
  --local-upstream 127.0.0.1 --upstream-protocol http \
  --persist-to /tmp/vitrine-test-state --var INGEST_TOKEN:local-image-review-test
# 在另一个终端
VITRINE_TEST_STATE=/tmp/vitrine-test-state python3 tools/test_image_review.py
python3 tools/test_public_security.py
python3 tools/test_admin_security.py
node tools/test_frontend.mjs
```

使用锁定的 Wrangler 4.148.0；4.114.0 的本地代理会在分块请求被提前拒绝后退出，不能用来验收此边界。测试 token 仅用于本地。Cloudflare 真正图像变换需部署后验证尺寸、字节数、ETag 与可见性；loopback 开发服务只返回原图。迁移范围以仓库和部署记录为准；不要把 GitHub 源码发布当作已应用生产迁移。

开发依赖 `sharp` 暂锁补丁版 0.35.5，以修复 [GHSA-wq5f-xc86-pv6w](https://github.com/advisories/GHSA-wq5f-xc86-pv6w)。待 Wrangler/Miniflare 上游采用修复版本后可移除 override。此依赖不进入生产 Rust Worker。

输入框、按钮与正文使用正常中文系统字体（苹方/微软雅黑等）；标题采用 Ma Shan Zheng，字标采用 Cormorant Garamond。约 38 KiB 的固定文字子集随站点托管，OFL 许可证见 `public/fonts/`；未包含的动态标签回退到系统字体。浏览器无需连接 Google Fonts。

完整 HTTP 验收统一运行 `npm run test:integration`：自动创建独立配置、临时 D1/R2、测试令牌，不加载项目 `.dev.vars`，执行浏览/安全/后台生命周期/去重并发/撤销/目录增量协议/96 MiB 流式入库回归，完成后清理测试数据。相似结果由 Oracle 上的原生 Rust 程序计算；D1 写入触发器递增数据版本，分页导出和结果发布都校验同一版本。旧候选须通过当前特征和保留项核验才能删除；删除事务仍校验同一目录版本，已完成回执可继续重放。

公开标签和来源统计在 Cache API 中按目录版本保存；标签查询在同一份完整统计上筛选、排序、分页，避免每次搜索重做全库聚合。作品隐藏/恢复及元数据修改使缓存失效。`0013_catalog_read_cost.sql` 追加可见作品排序索引与直接 work_tags 修改的失效触发器。`0015_tag_counts.sql` 用触发器维护每个标签的可见作品数，缓存未命中时只读 `tag_counts` 每个标签一行，不再联表扫描 work_tags 与 works；`tools/test_tag_counts.py` 在本地 SQLite 上核对触发器与联表结果一致。

标签按 `tag_key` 归并：去掉不可见字符后，全角转半角、统一小写、去掉空格和标点（含 `:` `/`）、繁体逐字转简体（对照表 `src/tag_fold.rs` 由 `tools/gen_tag_fold.swift` 从系统 ICU 生成）。`0016_tag_keys.sql` 的 `tag_keys` 记录每个键对应的唯一写法：导入和管理页改标签时，同一批处理里先登记首次出现的写法，后续变体都存成它；`/api/works?tag=` 也先经它换成存储写法。游戏标签是中英双语的：`tools/tag_aliases.json` 为每个游戏写中文全名和英文名，中文、日文写法归到中文名，英文写法和缩写归到英文名；`0017_tag_links.sql` 的 `tag_links` 把两者配对，触发器让任何写入其中一个的作品同时带上另一个。已有标签用 `tools/tag_merge.py` 生成合并清单和 SQL（别名表里的按表归并并写入配对、为已有作品补上配对标签，其余每组保留可见作品最多的写法），审阅后由操作者对远端执行；`tools/test_tag_merge.py` 与集成测试 `test_tag_keys.py` 覆盖合并与导入归并。正式迁移状态以部署记录为准。

标签库（`0019`–`0021`）：`tag_items` 记录每个标签的类型、所属（作品或角色）、日文名、英文名和 CP 成员。`0021_tag_closure.sql` 的视图 `tag_closure` 沿“所属”和“成员”推出每个标签蕴含的全部标签，`tag_links` 是它的物化副本，供 0017 触发器在写入时补标。日常维护在后台 `/admin/tags`：编辑类型、所属、名称和成员，批量归类，合并或改名（旧写法继续归到新标签），屏蔽；每次修改后按 `tag_closure` 刷新 `tag_links` 并给已有作品补标。数据库因此是标签库的最新版本，批量整理前先用 `EXPORT_SQL` 导出，再 `python3 tools/tag_merge.py --export library.json` 写回两个 JSON 文件，否则脚本会覆盖后台的修改。集成测试 `test_tag_admin.py` 覆盖这些接口。

新作品带来的未分类标签由每日定时任务整理（Claude 桌面应用的定时任务，任务名 `vitrine-tag-curate`）：`tools/tag_curate.py collect` 从线上取出未分类标签及同作品的其他标签，`research` 交给 Grok 联网搜索并写出建议，Claude 逐条复核后写 `decisions.json`，`apply` 再按当前线上数据重新校验（只删用在两件以下作品上的标签，其中含假名的日语标签直接删除，其余的删除进入待审核清单，由站长用 `drops`、`approve-drops`、`reject-drops` 处理，否决过的不再提议；目标、所属、成员必须存在；不成环；显示名不与他人冲突；已在标签库的不动），用普通查询读出标签相关的表、在本地副本上演练（不用 `wrangler d1 export`：导出期间 D1 拒绝其他查询，网站会返回 500），通过后记下 D1 Time Travel 书签再写入并核对计数。运行记录和报告在 `~/Library/Application Support/vitrine-curate/runs/`；存疑和被拒的标签 30 天内不再提交。`tools/test_tag_curate.py` 覆盖校验与 SQL。
