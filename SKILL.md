---
name: 123pan-account
description: 直接操作 123 云盘的账号：列目录/递归搜索、算目录占用、上传（16MB 分片+并发）、下载到本地、取直链、建目录、改名、移动、进回收站与还原、生成/取消分享链接、解析别人的分享并转存（支持提取码、嵌套目录、分批）。给 AI 当网盘后端用，无需付费开放平台、无需挂载。用户说「管我 123 网盘」「把文件传到 123」「列一下我网盘」「给我直链」时用。
---

# 123 云盘账号操作

> © 2026 GitHub@KFZ342 · MIT License · 非官方工具，与 123 云盘官方无隶属关系。
> 开源仓库：https://github.com/KFZ342/123pan-account-skill

纯标准库 CLI，直连 123 网页接口，**免费、不挂载、不需要开发者权益包**。读、建目录、上传、下载、直链、改名、移动、进回收站都在真实账号上跑通过，`tests/smoke.py` 可一键复验；分享/转存链路已在真实账号上跑通：带码分享、3 级目录导航、整目录转存、分批 3 批、试运行，均有实测记录。

## 30 秒上手

```bash
export PAN123_TOKEN=...                                   # 见「授权」
python3 scripts/pan123.py ls /                             # 根目录
python3 scripts/pan123.py put ./a.zip /备份/a.zip           # 上传（自动分片）
python3 scripts/pan123.py get /备份/a.zip ./a.zip           # 下回来
PAN123_PROFILE=safe python3 scripts/pan123.py rm /旧目录     # 批量操作前建议先开保守档
python3 tests/smoke.py                                     # 自检全链路（约 15 秒）
```

## 授权（必须用户本人在浏览器完成）

1. `browser_use` 打开 `https://yun.123pan.cn`，用 `interaction_request_action(type="browserControl")` 把浏览器交给用户登录。
2. 登录后取网页登录态的 Bearer 令牌，由用户注入 `PAN123_TOKEN`（或从用户本机已授权的第三方工具里取那一份）。
3. 令牌过期时接口回 `code 401`，脚本会明确提示「重新登录」。**凭据只走环境变量，技能文件里没有任何账号/手机号/密码/令牌。**

## 命令

| 命令 | 说明 |
|---|---|
| `ls [路径]` | 列目录，默认根；`--json` 结构化 |
| `search 关键词 [--limit]` | 服务端全局搜索（`/file/list/new` 的 `SearchData`，文件名片段，秒回，不必遍历目录） |
| `find 关键词` | 递归按文件名搜 |
| `du [路径]` | 递归统计占用（字节 + GiB + 文件数） |
| `mkdir 路径` | 自动补齐缺失的上级目录（幂等） |
| `put 本地 远端 [-r]` | 上传：md5→`upload_request`→预签名分片→`upload_complete/v2`→**核对大小** |
| `get 远端 [-r] 本地 [--threads 4]` | 下载到本地：≥8MB 自动 4 片并发（HTTP Range），小文件单流，校验字节数 |
| `link 远端` | 只取直链（带 Referer 才能下） |
| `mv 源 目标` | 跨目录移动；同目录时自动退化为改名 |
| `rename 路径 新名` | 改名 |
| `rm 路径` | 进回收站（可还原） |
| `purge 名字` | **彻底删除**回收站里的对象（不可恢复，会二次核对是否真没了） |
| `trash [--days N] [--purge] [--dry-run]` | 列回收站；`--days N` 数超过 N 天的对象，配 `--purge` 批量彻底删除，`--dry-run` 先看清单 |
| `restore 名字` | 从回收站还原（原父目录还在才行） |
| `share 路径 [--days 7] [--pwd ab12]` | 生成分享链接；带 `--pwd` 会返回带提取码的链接 |
| `shares [--limit]` | 我的分享列表（`share/list`，参数必须小写） |
| `unshare ID` | 取消分享（`share/delete`，不可恢复） |
| `share-info 链接 [--pwd] [--tree N]` | 解析**别人的**分享：列条目；`--tree` 递归展开目录（N 层，省略=2） |
| `save 链接 [-o 目录] [--pwd] [--only 关键词] [--dry-run] [--chunk 40]` | 转存到自己网盘：空间预检 → 分批 `copy/save` → 轮询 → 移入目标目录；`--dry-run` 只出计划 |
| `unzip 路径 [-o 目录] [--only 关键词]` | **在线解压**：列表→解压→轮询，默认解到压缩包所在目录 |
| `videos [--parent 目录]` | 视频播放列表 |
| `msg` | 未读通知数 + 最新公告摘要 |
| `cdn` | 直链流量余额（赠送/购买）、本月用量、日限（`0`=不限） |
| `usage` | WebDAV / 相册备份 / 同步盘等权益是否开通 |
| `sync` | 同步盘配额：总量 / 已用 / 剩余（当前 1 TB） |
| `tools` | 工具中心清单：重复文件清理、同步空间、挂载盘、算力共享等入口 |
| `cdn-auth` | 直链鉴权开关 + 专属 CDN 域名提示 |
| `offline [--page] [--size]` | 离线下载任务列表 + 配额（同时运行 10 / 单次提交 1） |
| `offline-status ID` | 单任务状态：进度、速度、已下/总量、是否失败 |
| `offline-abort ID` | 取消进行中的任务 |
| `offline-del ID[,ID]` | 删除任务记录（不删已落盘文件） |
| `offline-add URL [-o 目录]` | 提交 http/https/磁力链接离线下载（受会员权益限制） |
| `goods [--type 1]` | 商品与价格：1=会员+流量+容量，2=开发者/HTTPS/转码（价格单位是分） |
| `account` | 账号总览：昵称/UID 脱敏、注册时间、会员、空间、文件数 |
| `quota` | 空间总量/已用/剩余/占比 + 两种流量余量 |
| `vip` | 会员等级、到期、连续包月、明细 |
| `benefits` | 权益逐条：类型、内容、起止时间、来源 |
| `webdav` | WebDAV 服务器地址与已建账号（只读） |
| `auth-apps` | 哪些第三方应用拿到过授权 |
| `renew` | 续租网页令牌（一次约 +500 秒） |
| `anomaly` | 异常文件数 |
| `recalc` | 空间重算任务状态 |
| `tasks` | 任务中心是否启用、分组/动作数 |

路径一律 `/` 分隔的绝对路径，脚本逐级解析成 `fileId`。并发数用 `PAN123_UPLOAD_THREADS`（默认 8）。

## 干活时记住这几条

1. **写操作后一定复核**：脚本已内置（上传后比对 Size、下载后比对字节数），别在脚本之外另发明"成功判断"。
2. **列表读有 20 秒缓存，写操作会自动清缓存**；要绝对新数据就换新进程跑。
3. **上传前先算 md5**，服务端 `Reuse:true` 就是秒传，不必怀疑没传。
4. **彻底删除能做，但要小心**：`purge` 发的是网页同款请求（`fileIdList` 里是**小写** `fileId`，外加 `event:recycleDelete`、`operatePlace:1`），回执 `code 7301` 是「已受理」不是失败，脚本会轮询回收站确认它真消失。连续批量删会撞 `11000 请安全验证`，一次一个、慢着来。
5. **`operation` 语义别搞反**：`true`=进回收站，`false`=还原。
6. **大文件直链要 `Etag`**：历史文件 `Etag` 为空时取不到直链，这不是接口坏了，直接告诉用户"这个文件没有可用的直链"。
7. 任何失败把接口 `code` + `message` 原样报出来，不要猜；`401` 一律归因于令牌过期。
8. **`/share/list` 参数必须小写**（`limit/next/orderBy/orderDirection`）：写 `Limit` 会一直回 `请输入Limit`，看着像没权限，其实是参数大小写。
9. **`share/create` 的 `expiration` 是 ISO8601 带时区**（`2026-12-03T08:40:00+08:00`），直接传天数会回 `Expiration格式异常`。
10. **在线解压是三步**：`archive/file/list` 拿 `taskId` → `archive/file/status` 轮询**必须带 `taskType:1`**（不带永远是空列表）→ `uncompress` 的 `taskId` 要填**列表任务的 taskId**（填 0 会 `内部错误`）→ 再用 `taskType:2` 轮询解压结果。
11. 几个"字段藏在哪"的坑：权益在 `data.benefitList`；WebDAV 是 `serverAddress/passport`；第三方授权在 `oauthAppPermissionInfos`（`createAt` 是秒级时间戳）。
12. `cdn-link/my-info` 的 `dailyTrafficLimit=0` 是**不限**，别显示成 `0 B`。
13. **转存（别人分享 → 自己网盘）跟 `share/download-list` 无关**：那份是"我的分享下载记录"。转存走 `share/get` 取文件 + `copy/save` 落盘。`copy/save` 的请求体是 **`fileList`**（不是 `fileIdList`），写错会一直回 `101310 转存内容为空`。
14. `copy/save` **只往根目录落**，传 `parentFileId/targetFileId/parentID` 都会被忽略；要存到子目录必须再调一次 `file/mod_pid`（脚本已自动做）。轮询用 `copy/save/get?taskID=`，`status=2` 才算完成。
15. 带提取码的分享要传 `SharePwd`；`share/get` 无码/错码都回 `5103`。**但 `copy/save` 服务端并不校验 `sharePwd`**（实测不带码也回 code 0 并产出 fileId），所以脚本坚持先 `share/get` 解析、解析不过就不转，别绕开这步。
16. 转存会**自动改名**：目标目录已有同名对象时服务端落成 `名字(1)`，脚本按真实落点名字回报，不要按原名去找。
17. **服务端搜索**：`/file/list/new` 带 `SearchData=关键词` 会全局匹配文件名片段（实测 `计算器` 直接命中 `计算器.py`，`Len=1`）；拼音缩写（`jsq`）**不命中**，只能按名字片段搜。分页看 `Next`，`-1` 到底。
18. **递归上传/下载**：`put -r` 先建目录再逐文件传，同名同大小同 MD5 直接跳过（重跑幂等）；`get -r` 按远端目录树在本地建同级目录。实测两层嵌套结构、内容 md5 全部一致。
19. 回收站时间字段 `TrashedAt` 可能是 `2026-11-26T...` 或 `2026-11-26 ...` 两种格式，脚本统一把 `T` 换成空格再比；刚删的对象有几秒延迟，`--days 0` 要等 2–3 秒再查才看得到。
20. **CDN 支持 Range**：直链对 `Range: bytes=a-b` 返回 `206`，所以大文件走分片并发（≥8MB 默认 4 片）；校验最终字节数，失败会重试单片并清临时文件。
21. 同步盘是独立配额（`sync-disk/traffic`，当前 1TB），和主空间 20TB 不共用；`tools` 来自 `tool/center/info`，能列出网页端所有工具入口，便于判断某功能是否对当前账号开放。
22. **离线下载接口全是 POST**：`/offline_download/task/list|status|abort|delete` 用 GET 一律 404；列表请求体是 `{current_page,page_size,status_arr:[]}`。配额在 `POST /config/get {"business_key":"OfflineDownload"}`，实测同时运行 10、单次提交 1 条。
23. 提交走 `POST /v2/offline_download/task/submit`，请求体是 `{"ResourceList":[{url,name,size,hash,type,id}],"parentFileId":0}`；缺字段会明确报 "The ResourceList field is required"。提交成功与否最终由权益决定：当前账号返回 `101206 该功能为历史会员专属权益`，脚本如实转述、不绕过。
24. `v2/offline_download/task/resolve` 只服务磁力/种子（必填 `InfoHash`），传 http URL 会 400；种子文件先 `POST offline_download/upload/seed`。任务类型字段是 `type: magnet`。
25. 转存按 `--chunk`（默认 40）分批，每批单独 `taskID`+轮询+移动，单批失败只中断当前批；空间按 `user/info` 的 `SpacePermanent-SpaceUsed` 预检，不够直接拒。

## 节奏与防风控

123 的风控是 `code 11000「请安全验证」`：触发后同账号**所有写操作**一起失效，只能等或人工过验证。脚本默认按"正常人手动操作"的节奏走，不要为了快把参数拉满。

| 项 | 默认 | 说明 |
|---|---|---|
| 读请求 | 4 次/秒 | `PAN123_MAX_RPS` |
| 写请求 | 1.2 秒一次 + 0～0.5 秒随机抖动 | `PAN123_WRITE_INTERVAL` / `PAN123_JITTER` |
| 上传线程 | 6（上限 8），每个分片起跑再错开 0～0.25 秒 | `PAN123_UPLOAD_THREADS` |
| 目录缓存 | 20 秒，写操作后自动失效 | 减少重复读 |
| 拟人节奏 | 开局 4 次请求慢热 +1.2～2.6 秒；每 10 次左右有 10% 概率停 3～6.5 秒；连续 60 次歇 12～25 秒 | `PAN123_HUMAN=0` 关掉 |
| 日上限 | **默认不限**；想自保可设 `PAN123_DAILY_WRITES=300` 之类 | `PAN123_DAILY_WRITES` |
| 会话上限 | 连续 60 个请求 | `PAN123_SESSION_OPS` |

**保守档**：`PAN123_PROFILE=safe` 一键降到读 2 次/秒、写 2.5 秒一次、抖动 1.2 秒。批量删/搬/改名前先开这个。

拟人是"像人在网页上干活"，不是伪装：不开多个账号、不换出口 IP、不伪造设备指纹。所有节奏参数都写进 `~/.cache/123pan/rate.json`，跨进程跨命令都生效——`mkdir` 之后立刻 `put` 也会按间隔等，不会因为换了进程就重新算。

**撞上 11000 怎么办**（脚本自动做的）：

1. 立刻进入冷却，时长按 60 → 120 → 300 → 600 秒逐级递增，状态写进 `~/.cache/123pan/rate.json`；
2. 冷却期内**任何命令都直接拒绝发请求**，不会一条条去撞码（撞得越多风控越重）；
3. 去网页端手动过一次安全验证，再 `python3 scripts/pan123.py backoff --clear` 解除，然后继续。

`backoff` 不带参数就是查状态：剩余秒、档位、上次触发时间、今日写操作数（如 `37/不限`；设了上限就显示 `37/300`）、会话内连续请求数。

日上限撞到时脚本直接拒绝发请求（不是报错重试），因为"一天写几百个文件"本身就不像正常用户；真有大批量迁移，分几天做比压上限划算。

**不要做的事**：不换 IP、不换 UA、不并发轰接口、不在循环里连续重试——风控只能顺着来，绕它只会把账号搞进更长的冷却。批量操作请一条条来，中间留间隔，脚本已按上面的节奏串行化。

## 常见故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `401` | 令牌过期/被踢 | 重新走授权，换新 `PAN123_TOKEN` |
| `11000 请安全验证` | 写操作太快/批量删 | 已自动进冷却；去网页端人工验证，再 `backoff --clear` |
| 「账号处于冷却期，还剩 N 秒」 | 上一次撞码的冷却还没过 | 等冷却结束或人工验证后 `backoff --clear` |
| 所有写操作"成功但不生效" | 请求没带 CRC32 签名 query | 别手写 curl，用本脚本 |
| `5060` 重名 | 改名参数用了 `Name` | 用脚本（内部是 `fileName`） |
| `400 文件已在当前文件夹中` | 同目录调了 `mod_pid` | 用脚本，它会退化成纯改名 |
| `7301 已删除，系统释放空间需要一段时间` | 彻底删除的受理回执 | 不是报错，脚本会自己核对是否真消失 |
| `11000 请安全验证` | 删除/建目录太频繁触发风控 | 去网页人工过验证或等几分钟，别连点 |
| 上传 0 字节/文件没出现 | `upload_complete/v2` 少传 `fileSize/isMultipart/key/uploadId` | 同上，用脚本 |
| 直链 403 | 下载时没带 `Referer: https://yun.123pan.com/` | 用 `link`/`get`，别裸 curl |

## 工程约定

- 先 `ls` / `find` 确认目标再动手，别猜 id。
- 批量操作前把目标列表打给用户确认；删除只找他点名的对象，不要扫目录批量删。
- 账号类命令（`account/quota/vip/benefits/webdav/auth-apps`）**只读**；不要动会员购买、支付、设备管理、授权撤销这类写操作。
- 分享是写操作：`share` 会在账号里留记录，`unshare` 是删除，别把用户的旧分享一起清掉。
- 改脚本前读 `references/web-api.md`，那里是签名、`Type` 语义、上传三段式、直链解析的全部实测细节。

## 文件

- `scripts/pan123.py` — CLI（只走网页接口 `web`，无需付费权益包）
- `tests/smoke.py` — 用自己令牌跑一遍全链路自检
- `references/web-api.md` — 网页接口实测全记录（§8 分享/解压/系统、§9 账号、§10 探不通清单）
- `~/.cache/123pan/rate.json` — 运行时冷却状态（自动生成，不含凭据）

## 版权与许可

- **版权**：© 2026 GitHub@KFZ342，保留所有权利。
- **许可**：MIT License，全文见仓库根目录 `LICENSE`。
- **开源仓库**：https://github.com/KFZ342/123pan-account-skill
- **性质**：非官方第三方工具，与 123 云盘官方无隶属或合作关系。
