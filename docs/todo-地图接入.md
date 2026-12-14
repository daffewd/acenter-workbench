# 待办 · 旅游地图接入（腾讯位置服务）

> 目的：旅游 tab 右栏显示「这一天」的行程地图。因为所有地图接口都按日限额度，所以走「服务端出图 + 三层缓存 + 额度闸 + 调用日志」，key 不下发到前端。
> 最后核对：2026-11-02（配额口径来自 `lbs.qq.com/dev/console/quotaImprove`，参数口径来自静态图 V2 文档）

## 1. 结论：只用到 2 类接口

| 用途 | 接口 | 个人开发者额度 | 并发 | 我们的用法 |
|---|---|---|---|---|
| 出图 | `/ws/staticmap/v2` | 6000 PV/日 | 5 | 每次「某行程某一天」出 1 张图，落盘缓存 |
| 地点名 → 坐标 | `/ws/place/v1/suggestion` | 6000 PV/日 | 5 | 首选：带城市名做候选搜索，取第一个结果 |
| 兜底 | `/ws/geocoder/v1` | 6000 PV/日 | 5 | 候选搜不到时才打一次 |
| **禁用** | `/ws/place/v1/search` | **200 PV/日** | 5 | 额度太低，批量解析一开就烧光 → 代码里只留标签占位，不调用 |
| 未使用 | `/ws/direction/v1/*` | 6000 PV/日 | 5 | 目前连线是「站点直连」，没做真实路线；要用再开 |

个人开发者的量对我们完全够：一条行程一天最多十来个地点，首次解析一次、之后全走缓存；图片按参数指纹缓存，翻来翻去不重复扣。

## 2. 三层防线（`system/todo/map_tencent.py`）

1. **额度账本** `data/todo/map_quota.json`：{date, used:{ep:n}, prev}，调用前先 `_reserve()`，到上限直接拒（不发请求，避免 403 刷屏）；跨天自动清零并把昨天存进 `prev`。
   - 自己再压一道 `daily_cap`（默认 staticmap/suggestion/geocoder 各 400/日），双保险。
2. **调用记录** `data/todo/map_calls.jsonl`：一行一次真实请求（时间/接口/查询词/结果/耗时/是否命中缓存），只追加不覆盖。
   查最近的：`GET /map/log?n=50` 或 `GET /map/status`（自带最近记录）。
3. **本地缓存**
   - 地点→坐标：`map_geo` 表，**命中与未命中都记**（miss 也缓存，避免同一个错地名反复烧额度）；`src` 区分 `cache / live / miss / api`。
   - 静态图：`data/todo/mapimg/<sha1前20>.png`，指纹 = 坐标串 + 尺寸 + scale + zoom + provider；命中直接回本地文件。
4. **节奏**：同接口最小间隔 `1/qps`（锁 + 时间戳），比官方并发 5 更保守。

## 3. 接口（都在 todo 子应用 58004）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/map/status` | ready / hint / 尺寸 / 额度快照 / 最近调用 |
| POST | `/map/config` | `{key, scale, size:{w,h}, daily_cap:{...}}`，写 `data/setting/map.json` |
| GET | `/map/day/<tid>?day=0&w=244&h=252&force=1` | 出图；`day=0` = 全程 |
| GET | `/map/img/<name>` | 回本地 PNG（浏览器只打这个地址，key 不出服务端） |
| GET | `/map/log?n=50` | 最近调用记录 |

## 4. 参数口径（静态图 V2，踩过的坑）

- `size=宽*高`，宽 50–1680、高 50–1200；**scale=2 时建议 ≤900*900**（返回像素 = size×2）。
- `scale=2` 要求 `4≤zoom≤17`；用 `bounds` 时缩放由服务端自己算。
- `bounds=南纬,西经;北纬,东经`（纬度在前），优先级高于 center+zoom。
- `markers` 可重复，每组 = 样式集 `|` 坐标集；**总数 ≤50**。
  - `size`：large / mid / small / tiny
  - `color`：**只认 10 个颜色名** black/brown/green/purple/yellow/blue/gray/orange/red/white —— 写 `0xRRGGBB` 不生效（十六进制只有 path / labels 支持）
  - `label`：`[0-9]`、`[A-Z]`、单个中文
- `path`：最多 256 条、每条 ≤800 点；`color` 支持 24/32 位十六进制，32 位末两位是 alpha。
- 一个点都没有时不要调（`center`/`bounds` 都是「有条件必填」，靠 markers 隐式定位也行，但我们直接不出图）。

颜色映射（与时间轴圆点对应的近似色）：景点=green、餐饮=orange、交通=blue、住宿=purple、购物=red、活动=yellow、其他=gray。

## 5. 已测 / 未测

| 项 | 结果 |
|---|---|
| 额度闸 | cap 改 3 → 前 3 次通过，第 4 次返回「今日额度已用完」✅ |
| 无 key | `/map/day` 返回 `need_key:true`，额度 0 消耗；前端显示「粘贴 key」输入框 ✅ |
| 无效 key | 腾讯回 `status:311`（key 格式错误）→ 识别为 `src:api`，**不写缓存、立即中断循环** ✅ |
| URL 拼装 | 离线比对文档：size/maptype/format/scale/bounds/markers(颜色名+label)/path 全部合规 ✅ |
| **真 key 端到端出图** | ✅ 2026-11-03 12:50：D1 3 点出图（488×504）、全程 12 点出图（640×504） |
| 缓存复算 | ✅ 同一参数第二次请求 0.6s、`cached:true`、`geo_calls:0`、staticmap 额度不再 +1 |
| 额度显示 | ✅ 右栏底部「今日额度 静态图 7/400 · 地点 15/400」 |

### 121 的真因：Key 上没有分配额度（已解决）

11-02 22:46 起三个接口全部 `status:121 此key每日调用量已达到上限`，但账户额度页显示池子都是 6000。
用控制台接口逐层核对后确认：

- **账户额度**（`/console/functionsquota`）= 池子：静态图 6000、关键词提示 6000、地址解析 6000、地点搜索 200，`today_consume` 全是 0。
- **Key 额度**（`/kimberley/user/order/orderstat?mkey=…`）= 这个 key 从池子里分到的量：**每个接口 `pv: 0`**。
- 腾讯语义：池子里有、key 上是 0 → 请求被拒，报的就是 121（文案容易让人以为是「今天用完了」，实际是「没分配」）。

**解法**：控制台「配额管理 → 账户额度 → 一键分配」→ 选 Key → 提交。分配后 1~2 分钟生效，
再测 `staticmap` 直接返回 `image/png`。已用 CDP 真实鼠标点击完成，复核后 key 上 `pv=6000`。

> 读这些数据不用开浏览器：`python tools/probe_lbs_quota.py`（cookie 放 `data/setting/lbs_cookie.txt`）。
> 接口细节见第 7 节。

### 其它踩到的坑（都已在代码里处理）

- `geocoder` 对「庙街」这种过短地名回 **348 参数错误**（换成完整地址就正常）→ 归为「这个写法解不出来」，
  跳过换下一种拼法，**不算 key 的问题、不写 miss**，更不能中断整条链。
- `suggestion` 带 `region=香港` 会把跨城出发地（「深圳北站」）筛掉 → 查不到时去掉城市再搜一次。
- 点多了标注会糊：>6 点自动降成 `small`，>10 点降成 `tiny`。
- `120/121` 归为「额度类」（换接口继续试 + 熔断 10 分钟），`311/199/110-113` 归为「配置类」（立即停）。
- 额度类失败**绝不写 miss 缓存**（假 key 那轮把三个地名锁死过，已清理，负缓存现在有 30 天 TTL）。

## 6. 怎么启用

三种都行：

1. 卡片里直接填：没 key 时右栏占位框里有输入框，粘贴后点「保存」（写 `data/setting/map.json`，立刻出图）。
2. 改文件：`data/setting/map.json` 的 `key`（改完前端刷新即可，服务端每次读盘）。
3. 接口：`POST /map/config {"key":"..."}`。

key 申请：腾讯位置服务控制台 → 应用管理 → 添加 key → **勾选「WebServiceAPI」**、域名白名单可留空（服务端调用不带 Referer）。
🔴 **建了 key 还要把额度分给它**：「配额管理 → 账户额度 → 一键分配」选 Key 提交。没分配时 key 上 `pv=0`，
调用会回 121（文案是「此key每日调用量已达到上限」，极易误判成今天用完了）。分配后 1~2 分钟生效。

## 7. 控制台额度接口（`tools/probe_lbs_quota.py`）

控制台是纯前端应用，数据走内部 JSONP 接口，host `https://lbsconsole.map.qq.com`，**每条都要带 `output=json`**（漏了会回 `10005 backend apiconsole error`）：

| 用途 | 接口 |
|---|---|
| 当前账号 | `/console/getuserinfo` |
| 账户额度（池子） | `/console/functionsquota?function_type=0` → `quotas[]`：`path_name / pool_pv / pool_qps / custom_pv / today_consume` |
| 应用与 Key | `/console/listapplication` → `app_keys[]` |
| Key 额度（分到的量） | `/kimberley/user/order/orderstat?mkey=<KEY>&key_word=&function_type=0` → `funcs[]`：`path_name / pv / qps / pv_free_max / today_consume` |
| 接口字典 | `/console/getapilist` → `api_id / service_desc / api_url` |

- 必须用 **GET**（同一路径用 POST 一律 `10005`）；未登录统一 `{"info":{"error":60003,"msg":"session expired"}}`。
- cookie 三来源：`LBS_COOKIE` 环境变量 / `data/setting/lbs_cookie.txt`（只贴 cookie 串）/ `data/setting/lbs_curl.txt`（贴 Copy as cURL 整段，自动抠）。
- 想看控制台自己怎么发请求：`node tools/lbs_console_crawl.js`（CDP 录请求+响应，比猜参数快）。
- 控制台的「一键分配」是 TDesign 组件，`el.click()` 打不开下拉，要用**真实鼠标事件**：
  `WB_CLICKS='text=一键分配|.did-content-key .t-input__inner|.t-select-option|.did-footer button:last-child' node tools/shot_dock.js out.png`。

## 8. 已知限制

- 只出静态图，不能拖拽缩放；要交互地图得内嵌 JS GL，需要 key 且要处理域名白名单，另说。
- 连线是站点直连（`path`），不是真实道路。
- 海外地点（如香港）腾讯底图有覆盖但精度一般；地名叫不准时会落到 `missing`，前端只在 `stops` 列表里显示，不硬编坐标。
- 「全程」视图如果跨城（如深圳北站 → 香港岛，相距 30km+），按 whole-trip 取景会把城市内的十来个点压成一小团；「这一天」才是好用的视角。
