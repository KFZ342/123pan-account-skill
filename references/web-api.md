# 123 云盘网页接口实测记录

> © 2026 GitHub@KFZ342 · MIT License · https://github.com/KFZ342/123pan-account-skill

Base：`https://yun.123pan.com/b/api`（`yun.123pan.cn` 同样可用）
公共请求头：`Authorization: Bearer <网页令牌>`、`platform: web`、`app-version: 3`、`origin/referer: https://yun.123pan.com/`

## 0. 签名 query（最关键，缺了它一切写操作都"假成功"）

每个请求都要额外带一个 query 参数，键是 `timeSign`，值是 `时间戳-随机数-dataSign`：

```
table    = "adefghlmyijnopkrstubcvwsz"      # 数字 0..9 依次映射
now      = 东八区当前时间
digits   = YYYYMMDDHHmm 每个数字过一遍 table  → 得到字母串
timeSign = crc32(digits)                    # 十进制字符串，这就是 query 的 KEY
ts       = unix 秒
rnd      = int(1e7 * random())              # 十进制
dataSign = crc32("{ts}|{rnd}|{path}|web|3|{timeSign}")   # path 形如 /b/api/file/list/new
query    = ?{timeSign}={ts}-{rnd}-{dataSign}
```

CRC32 用标准 IEEE（Python `zlib.crc32`、Go `crc32.ChecksumIEEE` 一致），输出取十进制无符号。
`path` 是**不含域名和 query 的路径**，必须带 `/b/api` 前缀。

## 1. 列表 `GET /file/list/new`

```
?driveId=0&limit=100&next=0&orderBy=file_id&orderDirection=desc
&parentFileId=<id>&trashed=false&SearchData=&Page=1
&OnlyLookAbnormalFile=0&event=homeListFile&operateType=4&inDirectSpace=false
```

- 数据在 `data.InfoList`、`data.Next`、`data.Total`。
- 项字段：`FileId / FileName / Type / Size / Etag / S3KeyFlag / UpdateAt / DownloadUrl`。
- **`Type`：`1`=目录，`0`=文件**（注意与创建接口相反）。
- `next` 游标不可信：同一页会被重复返回，必须按 `FileId` 去重 + 无新条目即停。
- 回收站：同一个接口，`trashed=true`。

## 2. 建目录 `POST /file/upload_request`

```json
{"driveId":0, "etag":"", "fileName":"新目录", "parentFileId":0, "size":0, "type":1}
```

`type:1` 才是目录；`type:0` 是建文件（会被要求 etag）。

## 3. 改名 `POST /file/rename`

```json
{"driveId":0, "fileId":123, "fileName":"新名字"}
```

参数名必须是 `fileName`（用 `Name` 会报 5060 重名）。

## 4. 移动 `POST /file/mod_pid`

```json
{"fileIdList":[{"FileId":123}], "parentFileId":<目标目录 id>}
```

- 目标目录 == 原目录时服务端直接拒：`code 400 文件已在当前文件夹中，请选择其他文件夹`。同目录改名请只调 rename。
- 不支持一次完成"移动 + 改名"，先 mod_pid 再 rename。

## 5. 删除：进回收站 / 彻底删除

**进回收站** `POST /file/trash`：

```json
{"driveId":0, "operation":true, "fileTrashInfoList":[<列表返回的完整对象>]}
```

**彻底删除**（回收站里的对象）`POST /file/delete`：

```json
{"fileIdList":[{"fileId":123}], "event":"recycleDelete", "operatePlace":1, "RequestSource":null}
```

- `fileIdList` 里是**小写** `fileId`，跟 `mod_pid` 的 `{"FileId":...}` 不一样，写错就是"成功但不生效"。
- `event` 必须带 `recycleDelete`，`operatePlace:1` 表示回收站场景。
- 返回 `code 7301 已删除，系统释放空间需要一段时间，请稍后查看` —— 这是**受理回执**，不是错误；实测对象会在几秒内从回收站消失。
- 用错 body（例如 `{"driveId":0,"fileIds":[...]}`）同样回 `7301`，但对象一直在，属于假成功。
- 回收站列表要用网页同一套参数，否则看到的不是同一份数据：

```
GET /file/list/new?driveId=0&limit=100&next=0&orderBy=trashed_at&orderDirection=desc
&parentFileId=0&trashed=true&Page=1&event=recycleListFile&operateType=1&fileTypes[]=0
```

- 连续批量删除会触发 `code 11000 请安全验证`（风控），要停下来等人工过关或几分钟后再试。
- 还原：`/file/trash` 里 `operation:false`，且原父目录必须还存在。

## 6. 直链 `POST /file/download_info`

```json
{"driveId":0, "etag":"<列表里的 Etag>", "fileId":123, "fileName":"a.zip",
 "s3keyFlag":"<列表里的 S3KeyFlag>", "size":1048576, "type":0}
```

- 返回 `data.DownloadUrl`，形如 `https://web-pro2.cjjd18.com/download-v2/?params=<base64>`。
- `params` base64 解码即真实 CDN 地址（`...pd1.cjjd18.com/vip-download-cdn...`）。
- 请求要带 `Referer: https://yun.123pan.com/`；`download-v2` 那个中间地址会回 JSON `{"data":{"redirect_url":...}}`，别把它当文件下。
- 大文件 `Etag` 为空时取不到直链。

## 7. 上传：S3 三段式

### 7.1 申请 `POST /file/upload_request`

```json
{"driveId":0, "duplicate":2, "etag":"<文件 md5 小写>", "fileName":"a.zip",
 "parentFileId":<id>, "size":<bytes>, "type":0}
```

返回 `data`：`Reuse`（true=秒传，直接结束）、`Bucket`、`Key`、`UploadId`、`StorageNode`、`FileId`，以及可能为 `null` 的 `AccessKeyId/SecretAccessKey/SessionToken`（普通账号这里是 null，别等 STS）。

### 7.2 换预签名地址

- 单片（size ≤ 16MB）：`POST /file/s3_upload_object/auth`
- 多片：`POST /file/s3_repare_upload_parts_batch`

两者 body 相同：

```json
{"StorageNode":"...", "bucket":"...", "key":"...",
 "partNumberStart":1, "partNumberEnd":2, "uploadId":"..."}
```

`partNumberEnd` 是**开区间上界**（单片也要传 `2`），一次最多换 10 片。
返回 `data.presignedUrls`：`{"1":"https://...","2":"https://..."}`，键是片号字符串。

### 7.3 直接 PUT 裸数据

对每个预签名 URL 发 `PUT`，body 就是该片原始字节，带 `Content-Length`（片大小 16MB，最后一片为余数），**不要加签名头**，服务端已把签名烘进 URL。

### 7.4 登记 `POST /file/upload_complete/v2`

```json
{"StorageNode":"...", "bucket":"...", "fileId":123, "fileSize":<bytes>,
 "isMultipart":true, "key":"...", "uploadId":"..."}
```

漏了 `fileSize/isMultipart/key/uploadId` 文件不会真正出现。

## 8. 分享 `POST /share/create`

```json
{"driveId":0, "fileIdList":"123,456", "shareName":"a.zip",
 "expiration":"2027-02-23T08:00:00.000Z", "sharePwd":""}
```

- 端点是 `/share/create`。`/share/link/create` 和 `/share/file/create` 都是 404。
- `fileIdList` 必须是**逗号分隔的 id 字符串**；传数组、`[{"FileId":..}]`、JSON 字符串都会回 `400 FileIdList格式异常`。
- `expiration` 必须是 ISO8601（`...Z` 或 `+08:00` 结尾）。传 unix 秒/毫秒、`YYYY-MM-DD HH:MM:SS`、纯数字字符串都会回 `400 Expiration格式异常`。
- 返回 `data.shareLinkList.list[0]` 才是可打开的分享页（形如 `https://<uid>.share.123pan.cn/123pan/<ShareKey>`）；`data.ShareUrl` 实测是空串，不能直接用。
- 分享额度用尽时服务端会报错，把 `code/message` 原样带给用户。

## 实测结论汇总

- 上传 64MB：4 片、8 线程并发，约 8 秒，下载回来校验 md5 一致。
- `ls` 分页要按 FileId 去重，否则 14 条能翻成 714 条。
- 所有写操作成功后再 `ls` 复核一遍，`UpdateAt`/`Size` 对得上才算成。
- 没有 `Etag` 的历史大文件取不到直链，属于数据缺陷而非接口问题。

## 7. 节奏与风控（11000）

实测：连续彻底删除第 6～9 个对象后开始回 `code 11000「请安全验证」`，此后**所有写接口**（建目录/改名/移动/删/上传登记）一律返回 11000，读接口正常。规律是"短时间内写请求密度过高"，与单次请求体无关。

客户端据此内置三层：

1. **分桶限速**：读 4 次/秒（`PAN123_MAX_RPS`），写 1.2 秒一次 + 随机抖动（`PAN123_WRITE_INTERVAL` / `PAN123_JITTER`）；`PAN123_PROFILE=safe` 降到读 2/写 2.5 秒。
2. **冷却持久化**：命中 11000 后写 `~/.cache/123pan/rate.json` 的 `cool_until`，档位 1–4 对应 60/120/300/600 秒；冷却期内 `Throttle.wait()` 直接抛错，不发请求。跨进程有效，进程退出不清除。
3. **退避**：HTTP 5xx 用 2×attempt 秒退避，最多 30 秒；上传分片起跑错开 0～0.25 秒，线程默认 6（上限 8）。

4. **拟人节奏**（`PAN123_HUMAN=1` 默认开）：开局慢热、每 10 次左右随机停顿 3～6.5 秒、连续 60 次强制歇 12～25 秒。关键是 `last_write`/`last_read`/`sess_ops` 都持久化到状态文件，**跨进程也生效**——CLI 一条命令一个进程，如果不持久化，每次都是"第 0 次请求"，节拍等于没有。
5. **配额**：默认不限（`PAN123_DAILY_WRITES=0`）；设成正数才按天计数、到顶拒绝。限速（读写分桶、拟人抖动、冷却）不受此开关影响，仍然生效。

解除方式：网页端人工过一次安全验证 → `pan123.py backoff --clear`。**不做**换 IP / 改 UA / 并发轰接口这类规避手段，实测只会让冷却变长。


## 8. 分享 / 解压 / 系统类（2026-11 实测通过）

| 接口 | 方法 | 关键参数 | 返回要点 |
|---|---|---|---|
| `share/create` | POST | `driveId:0`、`fileIdList:"id,id"`、`expiration:"2026-12-03T08:40:00+08:00"`、`shareName`、`sharePwd`、`event:"shareCreate"`、`fileNum`、`shareModality:1/2/3`、`operatePlace:2` | `ShareId`、`shareLinkList.list[0]` 是分享页，`standBy` 是短链兜底 |
| `share/list` | GET | **小写** `limit`、`next`、`orderBy:"share_id"`、`orderDirection:"desc"` | `InfoList[]`、`Total`、`Next` |
| `share/delete` | POST | `{driveId:0, shareInfoList:[{shareId}], isPayShare:0, event:"shareCancel", operatePlace:2}` | `code 0` 即取消成功 |
| `share/traffic-info` | GET | 无 | `balanceBytes/bytesUsed/bytesTotal/orderList` |
| `file/video/play/list` | GET | `ParentFileId`、`Page`、`PageSize` | `count`、`file_infos[]`；只列该目录下的视频 |
| `cdn-link/my-info` | GET | 无 | `balanceBytes`（含 `…Give`/`…Buy`）、`thisMonthBytes`、`yesterdayBytes`、`dailyTrafficLimit`（0=不限）、`dailyIPTrafficLimit` |
| `notice/new` | GET | 无 | `count`（未读数）、`time_interval` |
| `notice/announcement` | GET | 无 | `title`、`content`（HTML，可能内嵌 base64 图）、`send_time`、`link` |
| `user/legacy-benefit/usage` | GET | 无 | `Webdav/AlbumBackup/SyncDisk/BackupFile/CloudDesktop` 布尔 + `HasLegacyBenefit` |
| `file/abnormal/count` | GET | 无 | `count` |
| `user/space/recalc/status` | GET | 无 | `status/task_id/create_time/finish_time` |
| `task/list` | GET | 无 | `enabled`、`group[]`、`actions[]` |
| `v2/goods/info/list` | GET | `goods_type`：1=会员+流量+容量，2=开发者/HTTPS/转码 | `list[].{title, goodsKey, goodsList[]}`；价格单位是**分** |
| `restful/goapi/v1/goods/list` | GET | `goodsGroupId`（商品组 id） | 与上面同源，按组查 |
| `restful/goapi/v1/file/starred/list` | GET | `Limit`、`Next`、`Page`、`DriveId` | `starredFileInfos[]`、`total` |
| `share/get` | GET | `shareKey`、`limit`、`next`、`orderBy`、`orderDirection`、`ParentFileId`、`Page`、`operateType`、`SharePwd`、`OrderId` | `InfoList[]`（别人分享的文件）、`Expired`、`IsPaidPreview` |
| `restful/goapi/v1/file/copy/save` | POST | `{shareKey, fileList:[{FileId}], parentFileId, sharePwd}` | `taskID`、`fileIds[]` |
| `restful/goapi/v1/file/copy/save/get` | GET | `taskID` | `status`（2=完成）、`errorCode`、`reason` |

### 在线解压（唯一真正跑通的三步）

1. `GET /restful/goapi/v1/archive/file/list?fileId=<压缩包>&password=` → 返回 `taskId`，`list` 可能为空；
2. `GET /restful/goapi/v1/archive/file/status?taskId=..&fileId=..&taskType=1` 轮询 → `state=2` 时 `list[]` 出现条目（`fontId/fileName/filePath/fileSize/fileType`）；
3. `POST /restful/goapi/v1/archive/file/uncompress` body `{fileId, targetFileId, password:"", taskId:<第1步的taskId>, list:[{fontId,fileName,filePath}]}` → 返回新 `taskId`；
4. `GET …/status?taskType=2` 轮询到 `state=1`，目标目录出现解压后的文件夹。

实测：213 字节的双文件 zip，解出一层目录 `probe/`，内含 `a.txt`、`b.txt`。**`taskType` 不传或传错，列表永远空**——这是之前判"解压做不通"的直接原因。

### 服务端搜索（实测）
`GET /file/list/new` 加 `SearchData=<关键词>` 即全局搜索，返回 `InfoList` 带 `ParentName`、`PinYin`、`Etag`；`Len` 是命中数，`Next=-1` 到底。必填 `driveId`、`parentFileId`、`orderBy`、`orderDirection`、`trashed`。拼音缩写不命中，只按文件名片段匹配。

### 离线下载（实测，全 POST）
| 接口 | 请求体 | 返回 |
|---|---|---|
| `/offline_download/task/list` | `{current_page,page_size,status_arr:[]}` | `list[]`：task_id/name/status/progress/size/type/upload_name、total、has_run |
| `/offline_download/task/status` | `{task_id}` | status/speed/runningTotalSize/runningDownloadSize/isFail |
| `/offline_download/task/abort` | `{task_id}` | 对已完成任务回 400 |
| `/offline_download/task/delete` | `{task_ids:[..]}` | 只删记录 |
| `/offline_download/task/preview` | `{task_id}` | 种子文件树（HTTP 任务为 null） |
| `/config/get` | `{business_key:"OfflineDownload"}` | max_run_task_num=10、once_submit_task_num=1 |
| `/v2/offline_download/task/resolve` | `{urls:[...]}` 或 `{url,info_hash}` | 仅磁力；HTTP 回 err_code 3 |
| `/v2/offline_download/task/submit` | `{ResourceList:[{url,name,size,hash,type,id}],parentFileId}` | 权益不足回 `101206` |

### 同步盘 / 工具中心 / 直链鉴权（实测）
| 接口 | 说明 |
|---|---|
| `GET /restful/goapi/v1/sync-disk/traffic` | `total`、`useTraffic`，同步盘独立配额 |
| `GET /restful/goapi/v1/tool/center/info` | 工具中心：`list[].toolItems[]`（toolName/path/tooltip） |
| `GET /cdn-link/auth` | 直链鉴权 `open`/`key` |
| `GET /cdn-link/banner-text` | 专属 CDN 主/备域名提示 |
| `POST /file/batch_download_info` | 一次拿多文件打包下载 URL（`fileIdList`） |

### 解析别人分享并转存（实测）

1. `GET /share/get?shareKey=...&limit=100&next=0&orderBy=file_name&orderDirection=asc&ParentFileId=0&Page=1&operateType=1` → `InfoList[]`，`Next=-1` 表示到底；`Expired=true` 说明分享失效；带提取码要加 `SharePwd`。
2. `POST /restful/goapi/v1/file/copy/save` body **必须是 `fileList`**：`{"shareKey":"...","fileList":[{"FileId":123}],"parentFileId":0}` → 返回 `taskID`。写成 `fileIdList` 会回 `101310 转存内容为空`（这是之前一直失败的原因）。
3. `GET /restful/goapi/v1/file/copy/save/get?taskID=` 轮询，`status=2` 完成。
4. **落点只有根目录**：`parentFileId`/`targetFileId`/`parentID` 全被忽略，实测四种写法都落在根；要进子目录，转存完再 `POST /file/mod_pid {"fileIdList":[{"FileId":x}],"parentFileId":dst}`。

5. `share/get` 传 `ParentFileId=<分享内目录 FileId>` 可以逐层列子目录（`Type=1` 是目录），整棵树的 `Size` 也能读到；这是 `share-info --tree` 的实现方式。
6. **`copy/save` 不校验 `sharePwd`**：不带码/错码仍是 `code 0`，会真的产出 fileId。安全性靠 `share/get`（`5103`）兜底，脚本先解析再转。
7. 同目录已有同名对象时服务端自动落成 `名字(1)`；`fileList` 一次可放多条（脚本默认 40 一批）。

实测：1 天期带码分享（目录含子目录）逐层导航 3 级正常；整目录转存后 `/目标/_deep(1)/sub/b.txt` 结构与内容核对一致；3 个顶层文件按 `--chunk 1` 分 3 批全部落进目标目录；`--dry-run` 只输出计划不写盘。

## 9. 账号信息接口

全部字段集中在 `GET /user/info`，不要再逐个猜：

- 空间：`SpacePermanent`（总）、`SpaceUsed`、`SpaceTemp` + `SpaceTempExpr`
- 流量：`DirectTraffic`、`ShareTraffic`
- 会员：`VipLevel`、`VipExpire`、`ContinuousPayment`、`UserVipDetailInfos[]`
- 账号：`Nickname`（手机号）、`UID`、`CreateAt`、`IsAuthentication`、`BindWechat`、`IsDeveloperEquity`、`FileCount`
- 开关：`StraightLink`、`OpenLink`、`HTTPSCount`、`OSSCount`、`IsBlockShare`、`BuyRemoveAds`、`RemoveAdsEffect`

| 接口 | 方法 | 返回 |
|---|---|---|
| `user/benefit` | GET | `data.benefitList[]`：`benefitType/desc/startTime/endTime/sourceType/isEffect` |
| `user/token_delay` | POST（空 body） | `expire_sec`，一次约 +500 秒 |
| `restful/goapi/v1/webdav/account/list` | GET | `serverAddress`、`passport`、`list[]` |
| `restful/goapi/v1/oauth2/app_permission/list` | GET（`Page`/`PageSize` **大写**） | `oauthAppPermissionInfos[]`：`appId/appName/createAt` |

**隐私**：脚本输出默认脱敏（手机号 `186****4791`、UID 打码），不要把令牌、完整手机号写进文档或对话。

## 10. 探测到但没打通（别再试）

- `file/get_path`、`file/get_path_history`、`file/export-tree`、`file/belong/info`：`/b/api` 下统一 404（前端可能走了别的服务前缀）。
- `file/safe_box*`、`file/clean/scan/task/*`、`file/duplicate/check`、`file/clean/trash`：404。
- `svc/upload/tasks/*`、`svc/download/tasks/*`、`svc/backup-disk/*`：404（传输任务列表拿不到）。
- `offline_download/task/list`：404；只有 `v2/offline_download/task/{submit,resolve,resources/list}` 存在。
- `restful/goapi/v1/cdnLink/links`：404；直链总量只能取 `cdn-link/my-info`。
- `share/download-list`：要 `UniID`（账号维度），只用于"我的分享下载记录"；**和解析/转存别人的分享无关**。
- `file/download_info`：POST 需 `FileId`，探不通。
- `file/selfDownload/info`、`file/shareDownload/info`：404，流量直接读 `user/info`。
- `order/prepayment/detail`：需 `PrepayId`，只能查已有预支付单，不能报价。
