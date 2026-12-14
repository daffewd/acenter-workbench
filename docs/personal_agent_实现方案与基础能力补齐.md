# 个人智能体实现方案与工作台基础能力补齐

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.2（新增跨境配置案件、网络与访问基建、政策来源分级） |
| 日期 | 2026-11-05 |
| 关系 | 配套 [personal_agent_个人智能体需求文档.md](./personal_agent_个人智能体需求文档.md)；本文回答「怎么做、还缺什么」 |
| 范围 | 个人智能体 P0 实现 + 工作台基础能力补齐（PC / 手机 / 云端协同 / 信息抓取 / 数据接入 / 安全运维 / 跨境案件 / 网络基建） |
| 原则 | 先补地基，再上 Agent；先 LAN + 飞书，再谈云端；先只读，后写入；先规则，后模型 |

---

## 0. 结论先行

个人智能体不是一个孤立的新应用，它依赖 10 项工作台基础能力。缺一项，Agent 就会退化成「会聊天的搜索框」：

| # | 基础能力 | 现状 | 对 Agent 的影响 | 优先级 |
|---|---|---|---|---|
| 1 | 统一数据访问层 | 缺 | Agent 要对接 20+ 个应用、口径不一、无 `as_of` | P0 |
| 2 | 统一事件与调度 | 部分（通知中枢有事件，调度分散） | 晨报、周报、事件触发不稳定 | P0 |
| 3 | 审批与审计 | 部分（飞书按钮有，通用审批缺） | 写入动作没有闸门 | P0 |
| 4 | 身份与设备信任 | 部分（账号密码 + 手机会话） | 远程访问、设备吊销、2FA 不足 | P0 |
| 5 | 手机端 Agent | 缺（只有只读卡片 + 待办） | 手机无法对话、审批、补记录 | P0 |
| 6 | 信息采集管线 | 部分（有来源，无统一管线） | 信息 Agent 只能「搬运」，不能「与我何干」 | P1 |
| 7 | 数据接入连接器 | 缺（健康/银行/日历/招聘来源少） | 健康、财富、职业数据不完整 | P1 |
| 8 | 备份、可观测、运维 | 部分（有备份脚本、有日志） | 出错无法恢复、无法定位 | P1 |
| 9 | 跨境配置案件系统 | 缺（身份/开户全靠人脑与聊天记录） | 香港身份、跨境银行、海外配置无法跟踪 | P1 |
| 10 | 网络与访问基础设施 | 缺（有代理，无台账/无健康检查） | 境外网站与 KYC 类访问不稳定、不可审计 | P1 |

**推荐路线**

```
P0  数据网关 → 调度/事件 → 审批/审计 → Agent Runtime → 手机 Agent 页 → 飞书审批
P1  TLS/远程访问 → 信息采集管线 → 健康导入/招聘扩展 → 自动备份/可观测
    → 跨境政策情报 → 跨境案件跟踪 → 网络资产台账
P2  零知识云中继 → 加密同步/离线队列 → 本地模型 → 文件/邮件/OCR
    → 材料清单与预约跟踪 → 固定出口 IP → 加密文件保险箱
```

**核心取舍**

- **不先做云**：先用 Tailscale/WireGuard 或 Cloudflare Tunnel 解决「不在家也能用」，成本远低于自建云。
- **不复制数据**：数据网关是只读聚合层，源数据仍归各应用。
- **不让 Agent 直连数据库**：只走数据网关与各应用 API，避免口径分裂。
- **不把密码交给 Agent**：账号管理继续保持人工专用；Agent 只读元数据。
- **不做全自动薅羊毛**：只做比价、提醒、优惠日历；领取和下单由人完成。
- **不做代办**：跨境身份与开户只做信息、材料清单、时间线、预约提醒、成本台账；不代填、不代签、不代交。
- **不用住宅代理伪装身份**：网络基建服务的是「稳定访问」，不是「绕过 KYC」。

---

## 1. 工作台基础能力现状矩阵

### 1.1 已有能力（可直接复用）

| 能力 | 位置 | 当前形态 | 可复用点 |
|---|---|---|---|
| 应用注册与端口管理 | `app/apps.json`、`server.py` | 20+ 子应用，统一 Dock/窗口/健康探测 | Agent 作为新应用接入 |
| 本地鉴权 | `system/auth/`、`server.py` | 用户名密码、会话 token、登录日志、移动端口令 | 复用登录态与 `/m` 白名单 |
| 手机端 | `static/mobile/`、`/m` | 只读应用卡片、待办读写、文章阅读、电视遥控 | Agent 页、快记、审批的基础壳 |
| 通知中枢 | `system/notify/` | 事件入口、限流、去重、免打扰、卡片模板 | Agent 只投事件，不碰飞书 |
| 飞书桥 | `system/feishu/` | 长连接、主动推送、卡片按钮回传 | 审批与提醒通道 |
| LLM 收口 | `data/setting/llm.json` | 多 provider、应用级模型分配、fallback | Agent 免重启切换模型 |
| 金融 Agent 先例 | `agent/tradingagents`、`system/finacal/.../agent_analysis.py` | 独立 venv、子进程、JSON 行事件、报告归档 | 深度分析子任务 |
| 账号加密 | `<PERSONAL_ROOT>\accounts\app\server.py` | SQLCipher + 本地密钥 + 隐藏密钥文件 | 密码不出账号应用 |
| 备份脚本 | `tools/backup_db.py` | 手工/脚本级 SQLite 备份 | 扩展为定时备份 |
| 事件宏观数据 | `system/events/` | akshare / 东财 / 新闻联播 / 世界银行 / 公告 | 信息 Agent 数据源 |
| 热榜聚合 | `system/hotlist/` | NewsNow 多源热榜 | 舆情数据源 |

### 1.2 部分具备（需要补强）

| 能力 | 已有 | 缺口 |
|---|---|---|
| 事件总线 | 通知事件入口 `/api/notify/event` | 只服务通知，不是通用事件；无订阅、重试、回放 |
| 调度 | 各应用自带定时任务 | 无中央调度、无错过补跑策略、无统一观测 |
| 审批 | 飞书卡片按钮 + 媒体发布闸门 | 无通用 `approvals` 模型、无 dry-run、无撤销 TTL |
| 移动端 | 只读卡片 + 待办写 + 遥控 | 无 Agent、无健康快记、无财务只读页、无离线 |
| 鉴权 | 用户名密码 + 会话 | 无 2FA、无设备列表/吊销、无 TLS |
| 信息 | 新闻/热榜/事件/职业抓取 | 无统一归一化、去重、全文抽取、主题订阅、可信度 |
| 数据接入 | 健康手动、资产手动、东财持仓抓取 | 无手环/体脂秤；银行流水与健康 CSV 已支持本地导入（见 2.19）；招聘多源、云同步待做 |
| 备份 | 有脚本 | 无定时、无异地、无恢复 UI、无演练 |

### 1.3 完全缺失

| 能力 | 说明 | 影响 |
|---|---|---|
| 统一数据网关 | 跨应用只读指标目录与快照 API | Agent 工具开发重复、口径不一致 |
| 通用审批中心 | 任意应用可提交待批准动作 | 写入类 Agent 无法安全上线 |
| 设备信任体系 | 设备注册、可信标记、吊销、异地提醒 | 远程访问风险高 |
| 手机 Agent 端 | 对话、简报、审批、快记 | 手机只能看，不能完成闭环 |
| 云端协同 | 中继、加密同步、离线队列 | PC 关机即失联；多设备状态不一致 |
| 信息采集管线 | 抓取→归一→去重→抽取→分类→相关度→提醒 | 信息 Agent 只能做摘要，不能做情报 |
| 数据血缘/目录 | 指标定义、公式、来源、更新时间 | 数字对不上时无法定位 |
| 统一可观测 | 请求 ID、延迟、错误、token、告警 | 故障只能翻日志 |
| 跨境配置案件系统 | 身份/银行/税务/汇款/续签的阶段、材料、预约、机构、费用 | 全靠人脑与聊天记录，节点必漏 |
| 网络与访问基建 | 境外 SIM/eSIM、固定出口、DNS、备用线路、代理台账 | 境外站点访问不稳，问题无法定位，合规无法审计 |
| 政策来源分级 | 官方 / 监管 / 机构 / 顾问 / 社媒 的证据等级 | 代办与社媒口径被当成政策，误导决策 |

---

## 2. 基础能力补齐方案

### 2.1 统一数据访问层（DataHub）

**目标**：Agent、手机端、云端同步只通过一个只读数据网关取数；源数据仍归各应用。

**服务**：`system/datahub/`，端口 `58023`，独立 venv 或纯 stdlib（优先 stdlib），只监听 `127.0.0.1`。

```
system/datahub/
├── server.py                 # /api/data/*
├── catalog.json              # 指标目录
├── adapters/
│   ├── health.py             # 调 health API
│   ├── finacal.py
│   ├── assets.py
│   ├── career.py
│   ├── todo.py
│   ├── news.py
│   ├── hotlist.py
│   ├── events.py
│   └── apps.py               # 工作台应用状态
└── cache.py                  # 30s/5min TTL + ETag
```

**指标目录示例**

```json
{
  "metrics": [
    {
      "name": "health.daily",
      "title": "健康日报",
      "unit": "mixed",
      "source": "health",
      "endpoint": "/api/dashboard",
      "ttl": 300,
      "fields": ["sleep_hours", "weight", "exercise_minutes", "blood_pressure"],
      "risk": "L3"
    },
    {
      "name": "wealth.net_worth",
      "title": "净资产",
      "unit": "CNY",
      "source": "assets+finacal",
      "ttl": 3600,
      "fields": ["cash", "investments", "property", "liabilities", "net_worth"],
      "risk": "L3"
    }
  ]
}
```

**API**

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/data/catalog` | GET | 指标目录、字段、来源、风险等级 |
| `/api/data/metric/<name>` | GET | 单指标快照，`?days=30` |
| `/api/data/batch` | POST | 批量取数，最多 10 个指标，供晨报使用 |
| `/api/data/health` | GET | 数据网关自身与各适配器状态 |

**统一响应包**

```json
{
  "ok": true,
  "metric": "health.daily",
  "as_of": "2026-11-04T07:20:00+08:00",
  "source": "health",
  "stale": false,
  "data": { "sleep_hours": 7.2, "weight": 70.1 },
  "missing": ["blood_pressure"],
  "error": null
}
```

**硬约束**

- 只读：适配器使用 SQLite `mode=ro` 或应用只读 API；不提供写接口。
- 不复制源数据：缓存只存响应，TTL 到期即弃。
- 每个指标必须有 `as_of`、`source`、`stale`、`missing`。
- 单个数据源超时 2.5s，失败返回 `error`，不阻塞批量。
- 数据分级随指标携带，供脱敏网关使用。

**P0 适配指标**

`health.daily`、`health.records`、`wealth.portfolio`、`wealth.net_worth`、`wealth.risk_state`、`career.stats`、`career.items`、`todo.today`、`info.digest`、`apps.status`。

**验收**

- 10 个指标全部可读，p95 < 300ms（本机）。
- 任一应用离线时，批量接口仍返回其他指标，缺项标 `error`。
- 代码层无任何写操作。
- 指标数字与源应用页面一致（抽样 20 个字段）。

---

### 2.2 统一事件总线与调度中心

**目标**：把「各应用自己定时」变成「一个调度中心 + 统一事件」。

**服务**：`system/scheduler/`，端口 `58024`。

```
system/scheduler/
├── server.py                 # /api/jobs, /api/events
├── jobs.py                   # 任务定义与注册
├── store.py                  # SQLite job store（复用 APScheduler）
└── dispatch.py               # 事件分发、重试、去重
```

**任务类型**

| 类型 | 示例 | 说明 |
|---|---|---|
| cron | 07:30 晨报、15:30 收盘、周日 20:00 周复盘、月末净资产 | 持久化，重启重建 |
| interval | 每 15 分钟心跳检查 | 只检测，不跑重活 |
| event | `health.record_added`、`career.fetch_done`、`finacal.risk_alert` | 由应用发布 |
| manual | 用户点「立刻复盘」 | 直接触发 |

**事件契约**

```json
{
  "type": "health.record_added",
  "key": "health:record:2026-11-04:weight",
  "occurred_at": "2026-11-04T08:00:00+08:00",
  "source": "health",
  "payload": {"metric": "weight", "value": 70.1, "unit": "kg"},
  "dedup_ttl": 600
}
```

**API**

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/events/publish` | POST | 应用发布事件，仅回环 |
| `/api/events/subscribe` | POST | Agent 注册 webhook + 过滤条件 |
| `/api/jobs` | GET/POST | 查看/新增任务 |
| `/api/jobs/<id>/run` | POST | 手动触发 |
| `/api/jobs/<id>/pause` | POST | 暂停 |

**错过与重试**

- 关机期间的任务记 `missed`，启动后只生成「补发摘要」，不重放全部步骤。
- 每个任务带 `idempotency_key`；同一 key 10 分钟内只执行一次。
- 失败重试 3 次，指数退避；仍失败则写 `dead_letter` 并通知。
- 免打扰时段不推送，攒到下一个窗口。

**验收**

- 晨报连续 7 天准时；关机错过只补一次。
- 同一事件重复发布 5 次，只处理 1 次。
- 任一任务失败不影响其他任务。

---

### 2.3 通用审批与审计中心

**目标**：任何应用都能提交「待批准动作」，Agent 不例外。

**位置**：先内置在 `system/agent/`，P1 抽到 `system/approvals/` 供其他应用复用。

**审批对象**

```json
{
  "id": "ap_20261104_001",
  "app": "agent",
  "action": "todo.create_task",
  "risk": "L2",
  "title": "添加任务：今晚 23:00 前入睡",
  "payload": {"title": "23:00 前入睡", "date": "2026-11-04"},
  "dry_run": {"would_create": 1, "affected": []},
  "impact": "仅新增 1 条待办，可撤销",
  "expires_at": "2026-11-04T22:00:00+08:00",
  "undo": {"type": "delete_task", "ref": "dry_run.would_create_id"},
  "status": "pending"
}
```

**流程**

```
Agent 产出动作
  → 风险评估
  → dry-run（能预演必须预演）
  → 写 approvals
  → 桌面「待批准」+ 飞书卡片
  → 批准 / 拒绝 / 改期 / 过期
  → 执行 → 写 audit → 返回撤销入口
```

**审计表**

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `run_id` | 所属运行 |
| `actor` | agent / user / scheduler |
| `action` | 工具名 |
| `target` | 作用对象 |
| `before_json` / `after_json` | 变更前后 |
| `approval_id` | 审批来源 |
| `at` | 时间 |
| `hash_prev` | 可选哈希链，防篡改 |

**验收**

- 未批准动作 0 副作用。
- 撤销在 TTL 内成功。
- 每次执行能查到「谁、何时、为什么、改了什么」。

---

### 2.4 身份、设备与安全

**现状**：用户名密码、会话 token、移动端白名单、登录日志；无 2FA、无设备管理、无 TLS。

**补齐**

| 能力 | 实现 | 优先级 |
|---|---|---|
| 设备注册 | 每台设备一个 `device_id`，记录名称、最后在线、可信状态 | P0 |
| 设备吊销 | 设置页一键踢出；吊销后 token 立即失效 | P0 |
| 2FA | TOTP（Google Authenticator 兼容），登录时可选强制 | P1 |
| TLS | 本地 Caddy/nginx 反代，或 Tailscale Serve 自动证书 | P1 |
| 登录异常 | 新设备/异地/短时间多次失败 → 飞书提醒 | P1 |
| 密钥隔离 | `accounts` 继续 SQLCipher + 本地密钥；Agent 不读密码 | P0 |
| 脱敏网关 | 所有 LLM 请求先过 `redact()`，L4 直接阻断 | P0 |
| 审计 UI | 登录、审批、执行、权限变更 | P1 |

**远程访问优先级**

1. **Tailscale / WireGuard**：设备组网，无公网端口，最省事。
2. **Cloudflare Tunnel**：有域名时可用，注意 Access 策略。
3. **自建中继**：P2 才考虑，且只做加密转发。

> 不建议把 Flask 直接暴露到公网；也不建议用永久明文 token 放在 URL。

---

### 2.5 手机端实现

**现状**：`/m` 只有只读卡片、待办读写、文章阅读、电视遥控；有 manifest，无 service worker。

**P0 手机 Agent 页**

```
static/mobile/
├── index.html          # 现有
├── m.js                # 现有
├── agent.html          # 新增：今日/对话/审批/目标
├── agent.js            # 新增：SSE 对话、审批、快记
├── agent.css           # 新增
└── sw.js               # 新增：离线壳缓存（不缓存敏感数据）
```

**页面结构**

- 底部四个 tab：今日 / 对话 / 待批准 / 我的。
- 今日：一句话结论、三目标状态、数据缺失提醒。
- 对话：流式输出，显示正在调用哪个应用。
- 待批准：动作、影响、批准/拒绝/改期。
- 我的：健康快记（体重/睡眠/运动）、净资产只读、设置。

**API（全部加进 `MOBILE_ALLOW`）**

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/m/agent/brief` | GET | 今日简报 |
| `/api/m/agent/chat` | POST | SSE 流式对话 |
| `/api/m/agent/approvals` | GET | 待批准 |
| `/api/m/agent/approvals/<id>` | POST | 批准/拒绝 |
| `/api/m/health/record` | POST | 健康快记（写 health，带撤销） |
| `/api/m/finacal/summary` | GET | 持仓/风险只读摘要 |

**移动端约束**

- 只允许 `GET/POST`，禁止批量删除。
- 请求体上限 64KB；SSE 单次最长 60s。
- 敏感数据不写 `localStorage`；只存短期内存。
- Service Worker 只缓存 HTML/CSS/JS 壳，不缓存简报/持仓/健康数据。
- PWA 安装需要 HTTPS；LAN 下可先用「添加到主屏幕」。
- 手机端不做交易、不做发布、不做删除。

**离线与补传（P1）**

- 健康快记、待办勾选写入 IndexedDB 队列。
- 恢复网络后按 `idempotency_key` 补传；冲突以服务端 `updated_at` 为准。
- 顶部显示「离线，X 条待同步」。

**验收**

- 手机完成「收到飞书审批 → 打开 Agent → 批准 → 看到执行结果」全链路。
- 手机能补一条体重记录，桌面端 5 秒内可见。
- PC 离线时，手机显示缓存的最后简报并明确标注时间。

---

### 2.6 电脑-手机-云端协同

**三阶段，不要一步到位**

| 阶段 | 方案 | 能力 | 成本 |
|---|---|---|---|
| T0（P0） | LAN 直连 + 飞书 | 同一 Wi-Fi 可用；推送靠飞书 | 已有 |
| T1（P1） | Tailscale/WireGuard + TLS | 不在家也能访问；设备级鉴权 | 低 |
| T2（P2） | 零知识中继 + 加密同步 | 多设备状态一致、离线可用、异地备份 | 中 |

**T1 远程访问**

- 手机安装 Tailscale，登录同一 tailnet。
- 工作台绑定 Tailscale IP 或通过 `tailscale serve` 提供 HTTPS。
- 保留现有 `/m` 鉴权 + 设备白名单；新增设备需在桌面批准。
- 不开放公网端口；不在路由器做端口映射。

**T2 零知识中继（可选）**

只同步「可同步数据」，不同步原始敏感库：

| 数据 | 是否同步 | 说明 |
|---|---|---|
| 目标、权重、规则 | 是 | 小、关键、需一致 |
| Agent 记忆块、日记摘要 | 是 | 加密后同步 |
| 待办/计划 | 是 | 已有 todo，可接 |
| 简报缓存 | 是 | 只读快照 |
| 健康原始记录 | 默认否 | 本地优先，用户可单独开 |
| 持仓/交易原始数据 | 默认否 | 本地优先 |
| 账号/密码 | 否 | 永不离开账号应用 |

**同步协议（单用户，够用即可）**

```
GET  /sync/pull?since=<cursor>&device=<id>
POST /sync/push   { records: [{id, type, version, updated_at, device_id, ciphertext}] }
```

- 每条记录 `version` 自增；冲突时高版本优先，目标/规则类冲突进入人工合并。
- 删除用 tombstone，不用物理删除。
- 传输加密 + 端到端加密：中继只存密文。
- 密钥存 OS 密钥库（Windows DPAPI / iOS Keychain）。
- 离线队列：失败重试，最多 7 天。

**云端备份**

- 每晚对 `data/**/*.db` 做 SQLite `.backup`，压缩加密。
- 保留 7 天日备 + 4 周周备 + 12 月月备。
- 目的地：用户自有 WebDAV/S3/OneDrive；默认不传第三方。
- 恢复 UI：选备份 → 预览 → 恢复 → 校验；每季度做一次演练。

**验收**

- 手机在外网通过 Tailscale 打开 Agent，无需公网 IP。
- PC 关机时手机展示「最后同步时间 + 缓存简报」。
- 两台设备改同一目标，冲突可识别且不丢数据。
- 中继上抓包只能看到密文。

---

### 2.7 信息采集管线（补齐信息抓取缺口）

**现状**

- `news`：国内 + 国际新闻快讯。
- `hotlist`：NewsNow 多平台热榜。
- `events`：akshare / 东财 / 新闻联播 / 世界银行 / 公告。
- `career`：Boss 直聘 + 微信公众号。
- `media`：热榜选题 + 成稿流水线。

**缺的不是「源」，是「管线」**

```
抓取 → 归一化 → 去重/聚类 → 全文抽取 → 分类/实体 → 主题相关度 → 索引 → 提醒
```

**服务**：`system/ingest/`，端口 `58025`。

```
system/ingest/
├── server.py
├── connectors/
│   ├── rss.py            # RSS/Atom
│   ├── news_api.py       # 现有新闻源
│   ├── hotlist.py        # 热榜
│   ├── events.py         # 宏观/公告
│   ├── career.py         # 招聘
│   ├── price.py          # 价格/优惠（P1）
│   ├── social.py         # 社媒（P2，需登录态）
│   └── email.py          # 邮件/ newsletter（P2）
├── normalize.py          # 统一 RawItem
├── dedupe.py             # URL 规范化 + SimHash + 标题相似
├── extract.py            # trafilatura/readability 正文
├── classify.py           # 规则优先，LLM 只做主题/实体
├── relevance.py          # 与三大目标的相关度
├── index.py              # SQLite FTS5
└── compliance.py         # robots/频率/版权/登录态
```

**统一条目 schema**

```json
{
  "raw_id": "hash(source+url+published_at)",
  "source": "reuters",
  "source_type": "news",
  "url": "https://...",
  "title": "...",
  "summary": "...",
  "content": "...",
  "author": "...",
  "published_at": "2026-11-04T06:30:00Z",
  "fetched_at": "2026-11-04T07:00:00+08:00",
  "lang": "en",
  "region": "global",
  "topics": ["macro", "fed"],
  "entities": ["Federal Reserve"],
  "cluster_id": "evt_...",
  "credibility": 0.82,
  "license": "rss-summary"
}
```

**相关度公式（可解释）**

```
score = 0.35 * topic_match
      + 0.20 * source_trust
      + 0.20 * recency
      + 0.15 * actionability
      + 0.10 * novelty
```

- `topic_match`：用户关注主题（健康/财富/职业/城市/行业）。
- `source_trust`：来源历史准确率 + 是否一手源。
- `actionability`：是否影响本周决策/有截止时间。
- `novelty`：是否已被其他源覆盖、是否重复。
- 只推 `score ≥ 阈值` 且通过免打扰的内容；每天最多 N 条。

**需要补的来源（按合规与可访问性分批）**

| 类别 | 候选 | 方式 | 优先级 |
|---|---|---|---|
| 国内新闻 | 新华社、央视、第一财经、财新、界面、澎湃、36氪、虎嗅 | RSS/公开 API | P1 |
| 国际新闻 | Reuters、AP、BBC、CNBC、MarketWatch、FT/WSJ 摘要 | RSS/公开摘要 | P1 |
| 行业技术 | GitHub Trending、Hacker News、Product Hunt、arXiv、InfoQ、机器之心 | 公开 API/RSS | P1 |
| 社媒舆情 | 微博热搜、知乎热榜、雪球、X List、小红书 | 公开页/登录态 | P2 |
| 价格优惠 | 京东/淘宝/拼多多公开价、信用卡权益、订阅 | 手动关注 + 公开页 | P1 |
| 职业 | Boss、猎聘、智联、拉勾、LinkedIn、国企/事业单位/公考公告 | 公开页/API/手动 | P1 |
| 政务 | 人社、公积金、社保、税务、车管所 | 公告页 | P2 |
| 本地 | 天气、交通、房价 | 公开 API | P2 |

**合规与边界**

- 遵守 `robots.txt` 与平台条款；不绕过登录、不破解付费墙、不高频抓取。
- 默认只存「标题 + 摘要 + 链接 + 必要正文片段」；全文仅个人阅读用途，设保留期。
- 每个连接器有独立频率限制、失败退避和开关。
- 登录态 Cookie 只存本地，不进入 LLM；不跨账号复用。
- 抓取失败不影响其他源；健康状态在设置页可见。

**验收**

- 接入 10 个来源，字段完整率 ≥ 95%。
- 同一事件多源报道能聚为 1 个 cluster。
- 每条推送能回答「来源、时间、与我何干、建议动作」。
- 任一连机器故障，其他源正常。
- 不出现重复推送（同 cluster 24h 内最多 1 次）。

---

### 2.8 数据接入连接器（缺口细化）

| 领域 | 现在 | 缺口 | P1 方案 | P2 方案 |
|---|---|---|---|---|
| 健康 | 手动记录 | 手环、体脂秤、睡眠 App、体检报告 | CSV/JSON 导入（Apple Health/华为/小米导出） | 设备 API/蓝牙网关、报告 OCR |
| 财富 | 东财持仓抓取 + 手动资产 | 银行流水、券商对账单、基金、保险、税务 | 券商/银行 CSV 导入；基金净值 API | 邮件账单解析（只读 IMAP）、保险保单 |
| 职业 | Boss + 公众号 | 猎聘、智联、拉勾、LinkedIn、国企/事业单位/公考 | 公开页/手动导入；职位去重 | 登录态采集、自动跟进（仍人工投递） |
| 日程 | 飞书桥 | 本地日历、会议准备 | 飞书日历 API + ICS | 多日历合并、冲突建议 |
| 邮件 | 无 | 账单、Offer、面试、订阅 | 只读 IMAP（授权后） | 自动分类 + 草稿（不自动发送） |
| 价格 | 无 | 商品历史价、优惠券、权益 | 手动关注 + 公开价 | 平台 API/联盟接口 |
| 住房 | 房价数据 | 房贷、租买、置换 | 手动录入 + 公开房价 | 挂牌监控 |
| 文档 | 无 | 票据、合同、体检报告 | 本地文件归档 | 本地 OCR + 结构化 |
| 账号 | SQLCipher 账号库 | Agent 不可用密码 | 保持人工专用；只读元数据 | 受限凭据代理（仍不暴露明文） |

**统一接入约定**

- 所有导入先落「原始文件区」`data/imports/`，保留来源、时间、哈希。
- 解析失败不覆盖已有数据；生成「待确认导入」而不是直接写库。
- 外部数据必须带 `source` 与 `as_of`；冲突时显示两个值，让用户选。
- 设备/账号授权可随时撤销；撤销后停止拉取，不删除历史（除非用户要求）。

---

### 2.9 统一 LLM 层补齐

| 缺口 | 方案 |
|---|---|
| Prompt 无版本 | `system/agent/prompts/`，每个 prompt 带版本、适用 Agent、评测集 |
| 无评测 | 30 条固定场景 + 每周 5 条人工核对；改动前后对比 |
| 无 token 账本 | 每次调用写 `runs/steps`：provider、model、prompt_tokens、completion_tokens、ms、cost |
| 无限速处理 | 队列 + 退避 + 降级模板；免费模型并发 1 |
| 无本地模型 | 预留 OpenAI 兼容 adapter（Ollama/LM Studio），L3 数据优先本地 |
| 无结构化输出校验 | JSON Schema 校验 + 失败重试 1 次 + 降级为文本 |
| 无缓存 | 对稳定任务（摘要、分类）做输入哈希缓存，TTL 1–24h |

**调用链**

```
Agent → Prompt 组装 → 脱敏网关 → 模型路由 → 限速队列 → 调用
     → Schema 校验 → 失败重试/降级 → 记账 → 返回
```

---

### 2.10 备份、可观测与运维

| 能力 | 现状 | 补齐 |
|---|---|---|
| 数据库备份 | `tools/backup_db.py` 手工脚本 | 每日定时 + 7/30/365 保留 + 加密 + 异地可选 |
| 恢复 | 手工 | 设置页恢复 UI + 预览 + 校验 + 演练 |
| 应用健康 | 工作台端口探测 | 聚合仪表盘：端口、延迟、最近错误、重启次数 |
| 日志 | 各应用独立 | 统一 `request_id`，跨应用串联；敏感字段脱敏 |
| 指标 | 无 | 应用在线率、接口 p95、Agent 成功率、token 成本、通知送达率 |
| 崩溃恢复 | 手动重启 | 子进程退出自动重启 + 退避 + 告警 |
| 版本/回滚 | 手工 | 记录版本 + 一键回滚（至少 Agent/DataHub/Scheduler） |
| 依赖安全 | 无 | 每月检查 venv 依赖；锁定版本 |

**验收**

- 任意一个 DB 从备份恢复到可用 < 10 分钟。
- 任一子应用崩溃 30 秒内自动拉起，连续失败则停止并告警。
- 一次 Agent 运行能用一个 `run_id` 串起所有日志。

---

### 2.11 跨境网络与访问基础设施

#### 2.11.1 要解决什么

用户的跨境流程（查官方政策、约银行、开券商、看海外账户、研究海外标的）失败，多数不是「信息不够」，而是**网络不可用、出口不稳定、问题无法定位**。这一层只解决三件事：

1. **可达**：境外官网、银行/券商站点、政策页面能稳定打开。
2. **可解释**：打不开时能判断是线路、DNS、出口国家、目标站限流中的哪一层。
3. **可审计**：哪次敏感访问走了哪条线路、哪个出口，留痕可查。

明确不做：不做「伪装所在地通过 KYC」、不做轮换住宅代理、不做自动注册/自动验证账号。

#### 2.11.2 资产台账（`cb_network_asset`）

| 字段 | 说明 |
|---|---|
| `kind` | `sim` / `esim` / `fixed_exit` / `proxy` / `dns` / `backup_line` |
| `provider` | 运营商 / 云厂商 / 服务商 |
| `jurisdiction` | 归属地（如 HK、SG、JP） |
| `identifier_tail` | 号码或 IP 的**后 4 位**，不存完整号码/ICCID/账号 |
| `plan` / `cost` / `currency` | 套餐与月费，进成本台账 |
| `renewal_on` | 到期日，提前 30/7/1 天提醒 |
| `bound_services` | 绑定用途：接收验证码、银行访问、券商访问、备份线路 |
| `compliant_exit` | 是否为合规固定出口（布尔）；`proxy` 类型默认 false |
| `status` | `active` / `expiring` / `suspended` / `retired` |
| `note` | 人工备注 |

号码只存后 4 位的原因：完整号码可被用于接收验证码/找回账号，属于 L3 高敏，不进 Agent 上下文。

#### 2.11.3 线路分层与使用规则

| 场景 | 允许线路 | 禁止 |
|---|---|---|
| 查香港入境处/政府公告 | 直连或合规固定出口 | 公共免费代理、轮换住宅代理 |
| 银行/券商官网查询与预约 | 合规固定出口，会话留痕 | 用代理改变出口国家来「匹配」开户地 |
| 接收短信验证码 | 本人持有的境外 SIM/eSIM | 代收码平台、他人号码 |
| 一般资讯/社媒研究 | 任意可用线路 | 用登录态高频抓取、绕过付费墙 |
| 备用 | 本地宽带 / 手机热点 / 第二条 eSIM | 单点依赖一条线路 |

**Kill switch（软实现）**：跨境中心生成一份「敏感域名单」（政府、银行、券商、税务），并输出代理规则的 bypass 列表；当检测到当前出口与目标不匹配时，只提示「请切换到 X 线路再操作」，不自动改系统代理。真正的强 kill switch 依赖 Clash/系统代理能力，属于可选增强，不在 P1 范围。

#### 2.11.4 健康检查（`cb_network_check`）

```json
{
  "asset_id": 3,
  "target_group": "hk_gov",
  "method": "https_head",
  "ok": true,
  "latency_ms": 420,
  "exit_country": "HK",
  "dns_ok": true,
  "checked_at": "2026-11-05T09:00:00+08:00",
  "error": null
}
```

- 只做 `HEAD`/首页 GET，单目标 5s 超时，不登录、不提交表单。
- 目标组：`hk_gov`（入境处/ GovHK）、`hk_bank`（3 家候选银行）、`hk_broker`、`tax`、`media`。
- 每 6 小时一轮；失败连续 3 次 → 飞书告警「线路异常」，并给出建议线路。
- 输出只用于排障，不用于自动切换身份或出口国家。

#### 2.11.5 API 与 UI

```
GET  /api/cb/network/assets?kind=&status=
POST /api/cb/network/assets              # 新增资产（L2，默认待批）
PATCH/api/cb/network/assets/{id}         # 续费日/状态（L2）
POST /api/cb/network/check               # 触发一次检查（body 可指定 target_group）
GET  /api/cb/network/checks?asset_id=&days=7
GET  /api/cb/network/renewals?days=30    # 到期提醒清单
```

UI 放在跨境中心「网络」页：资产卡片（运营商/归属地/到期/月费/合规出口）、线路状态灯、检查历史、续费日历。

---

### 2.12 跨境配置案件系统

#### 2.12.1 定位

一个**案件跟踪器**，不是一个**代办器**。它把「香港身份 → 跨境银行 → 海外配置 → 续签/申报」串成有阶段、有材料、有预约、有费用、有提醒的链路，所有对外动作仍由用户本人完成。

服务形态：`system/crossborder/`，端口 `:58026`，零第三方依赖（纯标准库），前端随服务托管在 `static/`，Dock 新增「跨境中心」。

**落地状态（2026-11-05）**：已实现案件/阶段/材料状态/预约/机构/费用/政策/网络资产与体检 API，前端四页（总览/案件/政策/网络），并登记 `app/apps.json`。政策自动抓取连接器（P1-7）尚未接入，当前支持手工录入线索 + 官方链接核实。

```
system/crossborder/
├── server.py            # 全部路由 + 状态机 + SQLite，:58026
├── static/
│   ├── index.html
│   ├── style.css
│   └── app.js
└── data/crossborder.db
```

> 阶段模板与 Agent 可推进边界写在 `server.py` 的 `TEMPLATES` / `AGENT_ALLOWED`：`submit_by_user`、`pending`、`activate`、`renewal` 与 `kyc_by_user` 之后只允许 `actor=user`。

#### 2.12.2 案件模型

| 表 | 关键字段 | 说明 |
|---|---|---|
| `cb_case` | `id, kind, jurisdiction, path, title, status, target_date, risk_level` | `kind`：`residency` / `bank` / `broker` / `tax` / `remittance` / `renewal` |
| `cb_stage` | `case_id, key, name, order_no, status, planned_at, done_at, entry/exit_criteria` | 阶段状态机 |
| `cb_document` | `case_id, stage_key, doc_type, status, expires_on, vault_ref` | **只存元数据**；`status`：`missing/collected/verified/expired`；`vault_ref` 指向本地加密保险箱 |
| `cb_appointment` | `case_id, provider_id, kind, scheduled_at, location, status, result` | 预约、到场、结果；提醒 7/3/1 天 |
| `cb_provider` | `name, type, jurisdiction, license_no, license_source_url, verified_at, tier, risk_flags` | 银行/券商/律所/持牌顾问/代办 |
| `cb_cost` | `case_id, item, currency, amount, status, paid_at, receipt_ref` | 预算与实际支出 |
| `cb_policy_event` | `jurisdiction, topic, source_tier, source_url, official, published_at, fetched_at, claim, effective_at, expires_at, diff, status` | 政策变更与证据 |
| `cb_compliance_review` | `case_id, gate, result, reviewer, note, reviewed_at` | 合规复核留痕 |

**状态机（通用）**

```
draft → researching → eligibility_checked → materials_in_progress
      → ready_for_user_action → submitted_by_user → pending_decision
      → approved | rejected → active → renewal_due → closed
```

Agent 只能在 `draft → researching → eligibility_checked → materials_in_progress` 这几段自动推进；`ready_for_user_action` 之后每个状态变化由用户手动标记，Agent 只提醒。

#### 2.12.3 阶段模板

**香港身份（`hk_residency`）**

| 阶段 | 产出 | 依据来源 |
|---|---|---|
| `eligibility` | 资格初筛：年龄/学历/收入/资产/家庭/时间 | T0 入境处各计划页面 |
| `path_compare` | TTPS / QMAS / 就业 / 企业家 / CIES 对比：匹配度、缺口、周期、成本、续签条件 | T0 + T1 |
| `materials` | 材料清单与齐全状态（不存原件） | T0 申请指南 |
| `submit_by_user` | 用户自行提交，记录提交日与回执号（回执号只存后 6 位） | 用户录入 |
| `pending` | 等待期提醒（补件、面试、获批） | 用户录入 + 官方通知 |
| `activate` | 签证激活、身份证办理、住址/电话落地 | T0 |
| `renewal` | 续签节点与 7 年永居倒计时 | T0 |

**跨境银行开户（`hk_bank`）**

| 阶段 | 产出 |
|---|---|
| `precheck` | 身份、地址证明、收入证明、资金来源、税务居民身份是否齐全（只显示状态） |
| `shortlist` | 3 家候选银行与门槛对比（最低存款、月费、远程开户可行性、所需到场） |
| `appointment` | 预约时间、网点、联系人、所需原件清单 |
| `kyc_by_user` | 用户本人到场/视频完成 KYC；Agent 只记录状态 |
| `active` | 账户启用、网银/令牌、首次入金合规提示 |
| `maintenance` | 最低余额、地址更新、CRS 自我证明续期、年审提醒 |

#### 2.12.4 合规闸门（写入前必须过）

| 闸门 | 规则 | 不过时 |
|---|---|---|
| CB-G1 来源 | 路径/门槛/费用结论必须引 T0/T1；T4 只能作为线索 | 标「未核实」，不进入建议 |
| CB-G2 材料 | 只记状态，不接收/不生成/不改写材料；发现「包装/代办造假」直接拒绝 | 阻断并提示法律风险 |
| CB-G3 KYC | 禁止代填、代签、代理伪装位置；敏感站点访问走合规固定出口并留痕 | 阻断 |
| CB-G4 资金 | 汇款建议必须提示外汇与反洗钱合规；不提供拆单/地下钱庄方案 | 阻断 |
| CB-G5 税务 | 必须提示 CRS/FATCA 与税务居民申报义务，建议持牌税务师复核 | 降级为「需专业复核」 |
| CB-G6 承诺 | 禁止输出「包过/稳过/零门槛」 | 改写为条件式表述 |

#### 2.12.5 与社媒抓取、信息管线的结合

```
社媒/论坛/代办广告（T4）
  → 只入 cb_policy_event(status='lead')，不进建议
  → 抽取 claim：辖区、计划、门槛、费用、周期
  → 自动去 T0/T1 官方源核实（关键词 + 计划名）
  → 核实一致 → status='verified'，生成「政策变更」事件
  → 核实不一致 → status='disputed'，附官方原文链接，仅在「传言核查」页展示
  → 核实不到 → 保持 lead，7 天后自动归档
  → verified 且影响资格/材料/期限 → 写入案件任务 + 飞书提醒
```

社媒在这里的价值是**发现线索**，不是**提供结论**。任何进入案件的时间线、费用、门槛，都必须能点回官方页面。

#### 2.12.6 API 与页面

```
GET/POST      /api/cb/cases
GET/PATCH     /api/cb/cases/{id}
POST          /api/cb/cases/{id}/stages/{key}/advance   # 仅前四段允许 Agent 推进
GET/POST      /api/cb/documents
GET/POST      /api/cb/appointments
GET/POST      /api/cb/providers
GET/POST      /api/cb/costs
GET           /api/cb/costs/summary?case_id=
GET           /api/cb/policy/feed?jurisdiction=&topic=&tier=
POST          /api/cb/policy/refresh
POST          /api/cb/policy/{id}/verify               # 人工指定官方来源核实
GET           /api/cb/overview                         # 全部案件 + 最近节点 + 到期事项
```

页面（跨境中心）：

1. **总览**：进行中案件、最近 30 天节点、材料缺口、到期续费、预算占用。
2. **案件**：阶段时间线（已完成/进行中/阻塞/待用户动作）、材料清单状态、预约、费用。
3. **政策**：政策变更流（按辖区/话题/来源等级筛选）、传言核查、官方原文链接。
4. **网络**：资产台账、线路状态、续费日历、检查历史。
5. **机构**：候选银行/券商/律所/顾问，牌照号与官方核验链接，尽调记录。

#### 2.12.7 验收

- 任一案件能回答「现在到哪一步、缺什么、下一步谁做、什么时候到期」。
- 材料清单能显示齐全/过期，但**打不开任何原件内容**。
- 政策流中 T4 线索在未核实前不会出现在案件的依据里。
- 任何案件都不会出现「Agent 已代提交/已代开户」的状态。

---

### 2.13 跨境政策情报与来源分级

#### 2.13.1 来源分级

| 等级 | 来源 | 用途 | 可信度 |
|---|---|---|---|
| `T0` | 入境处、GovHK、金管局、税务局、OECD CRS、内地外汇局/国家移民管理局 | 结论依据、门槛、费用、期限 | 最高 |
| `T1` | 政府新闻公报、宪报、监管通告、官方 FAQ 更新 | 政策变更确认 | 高 |
| `T2` | 银行/券商/保险公司官网条款与收费表、持牌机构公告 | 开户门槛、费用、材料 | 中高 |
| `T3` | 持牌律所/会计师事务所/移民顾问的公开文章 | 解释与经验，不作硬结论 | 中 |
| `T4` | 小红书/知乎/微博/YouTube/论坛/代办广告 | **仅线索** | 低 |

**冲突规则**：低等级不得推翻高等级；同级冲突标记 `disputed` 并展示双方原文；任何进入案件依据的条目必须有 `source_url` + `published_at` + `fetched_at`。

#### 2.13.2 采集与变更检测

- 复用 2.7 信息采集管线，新增 connector：`hk_gov`、`hk_bank`、`hk_broker`、`tax`、`social_lead`。
- 抓取纪律：只抓公开页面；`robots.txt` 遵守；单站点 ≤ 1 次/小时；不登录、不绕过反爬、不抓付费内容。
- 变更检测：同一 URL 正文做规范化后哈希；变化 → 生成 `cb_policy_event`，记录 `diff` 摘要，必要时推送。
- 有效期：政策条目带 `effective_at`/`expires_at`；过期自动标 `stale`，需要复核才继续作为依据。
- 摘要生成：先抽取结构化 claim（辖区、计划、条件、金额、期限），再由 LLM 归纳；**金额与期限必须回原文核对**。

#### 2.13.3 输出约束

- 每条政策结论必须附：等级、官方链接、发布日期、抓取时间、是否已核实。
- 「代办说」「网上说」一律改写为「线索（未核实）」，并给出官方核验入口。
- 不输出「保过」「零门槛」「无需到场」这类无法核实的承诺，除非官方原文明确写明条件且已引用。

---

### 2.14 P0 落地状态（2026-11-05）

本机已完成的地基（全部纯标准库、只监听 `127.0.0.1`，数据独立）：

| 服务 | 端口 | 目录 | 数据 | 已实现 |
|---|---|---|---|---|
| DataHub 数据网关 | 58023 | `system/datahub/` | 无库（仅内存 TTL 缓存） | 19 个指标、统一响应包、批量取数（≤10）、单源 2.5s 超时、本地 CSV 接入（健康/银行流水）、`/api/health`、控制台页 |
| 调度中心 | 58024 | `system/scheduler/` | `data/scheduler.db` | cron/interval/event/manual、错过补跑只补一次、3 次重试、死信、事件去重与订阅、L0-L5 审批、dry-run、TTL、执行/撤销、sha256 链式审计 |
| Agent Runtime | 58022 | `system/agent/` | `data/agent.db` | 域路由、工具注册表、DataHub 取数、写动作转审批、SSE、会话/消息/记忆、晨报/周复盘、LLM 可选+熔断降级 |
| 情报采集 Ingest | 58025 | `system/ingest/` | `data/ingest.db` | 6 个连接器、归一化、raw_id 去重、SimHash+标题聚类、规则分类、可解释相关度、FTS5 中文检索、主题订阅 |
| 运维观测 Ops | 58027 | `system/ops/` | `backups/ops/` | 应用端口/服务健康、调度与死信、审计链、采集连接器、磁盘汇总为 warnings；SQLite 在线备份 + 完整性校验 + manifest + 保留 14 代；备份校验与恢复演练 |
| 手机端 | `/m/agent` | `static/mobile/agent.*` | — | 对话、待批准（批准/拒绝）、快捷问题；主进程 `/api/m/agent/*` 白名单代理 |

**指标清单（DataHub）**

`health.daily`、`health.records`、`wealth.net_worth`、`wealth.portfolio`、
`wealth.risk_state`、`career.stats`、`career.items`、`todo.today`、`info.digest`、
`info.hotlist`、`info.pipeline`、`apps.status`、`crossborder.cases`、`crossborder.network`、
`ops.status`、`scheduler.jobs`、`calendar.upcoming`。

**关键约束的落地方式**

- 只读：适配器只有 GET；不直连业务库（账号库完全不碰）；缓存只存响应，TTL 到期即弃。
- 口径统一：每个指标带 `as_of` / `source` / `stale` / `missing` / `error`；单源失败不阻塞批量。
- 写入闸门：Agent 的写工具不直接执行，先 `POST /api/approvals` 生成待批准；
  L4/L5 直接 `blocked`，未批准时执行接口拒绝，执行后才写审计。
- 审计可校验：`GET /api/audit/verify` 重算哈希链，断裂会返回 `broken_at`。
- 模型可降级：`data/setting/llm.json` 的 `apps.agent` 优先；失败 180s 熔断，回退规则回答。

**实测（本机 HTTP 验收）**

- DataHub：17/17 指标可读（新增 `ops.status` / `scheduler.jobs` / `calendar.upcoming`，详见 2.17）；
  `health.daily` 正确标 `stale`（数据更新至 2026-10-31）；批量 4 项在 3s 内返回；任一源失败只影响对应项。
- Scheduler：任务清单/审批创建→批准→执行、审计链校验、事件重复发布仅处理 1 次、
  死信记录均通过；测试数据已清空。
- Agent：规则模式与模型模式均能出摘要；模型模式实测 4.2s 返回待办摘要（逾期 2 / 高优先级 2 /
  当日到期 0，与待办页口径一致）；「提醒我明天…整理材料」生成 `pending` 审批且不写库。
- Scheduler → Agent 链路：种子任务「晨报 07:30」「周复盘 周日 20:00」手动触发均 `ok`（HTTP 200），
  无死信；`apps.status` 实测 17/29 在监听。
- 手机端：页面与代理代码已就绪；**主进程 `server.py` 新增路由需重启工作台后生效**
  （静态文件 `/m/agent` 与 `/m/agent.*` 可直接访问）。

**尚未做（按原计划属 P1/P2）**

- TLS / Tailscale 远端接入（2FA、设备吊销、登录异常提醒已于 2.17 落地）；
- 信息采集管线：**本地来源已接入（见 2.15）**；外部 RSS/登录态源、价格监控、全文抽取属 P1-4/P2-4；
- 定时备份：**已接入（见 2.16）**；异地副本、请求 ID/延迟/token 统计等深度可观测仍属 P1-5 后续；
- 云端中继与离线队列；固定出口 IP、加密文件保险箱；
- 飞书审批卡片直连（现有桥可复用，需再接一个审批事件订阅）。

---

### 2.15 P1 情报采集管线落地状态（2026-11-06）

**服务**：`system/ingest/`，端口 `58025`，纯标准库 + SQLite WAL + FTS5，只监听 `127.0.0.1`，数据 `data/ingest.db`。

**结构**

```
system/ingest/
├── server.py          # HTTP API + 采集编排（:58025）
├── connectors.py      # 6 个连接器（拉取 + 归一化）
├── normalize.py       # 文本清洗、URL 规范化、时间解析、raw_id
├── dedupe.py          # 64 位 SimHash + 标题 Jaccard / 覆盖度聚类
├── classify.py        # 主题关键词 + 机构/英文专名实体
├── relevance.py       # 可解释打分（五因子）
├── store.py           # SQLite + FTS5（items/clusters/subscriptions/runs/connector_state）
├── sources.json       # 主题、连接器限额、RSS 源（默认空）
└── data/ingest.db
```

**连接器（默认只接本机）**

| 连接器 | 来源 | 类型 | 可信度 | 说明 |
|---|---|---|---|---|
| hotlist | :58011 热榜聚合 | social | 0.60 | 微博/知乎/百度/头条/抖音/B站，只存标题/链接/摘要 |
| xwlb | :58019 新闻联播 | news | 0.90 | 央视网原链 + 播出日期 |
| media | :58005 媒体成稿 | media | 0.55 | 自有成稿与选题（非一手新闻，分低） |
| career | :58017 职业岗位 | job | 0.75 | 招聘岗位只读列表 |
| policy | :58026 跨境政策 | policy | 0.85 | 政策条目与官方链接 |
| rss | `sources.json` 配置 | news | 0.80 | 默认空；外网不可用时失败隔离，不影响本轮 |

**管线步骤**

```
拉取 → 归一化（去 HTML/压缩空白/URL 规范/时间转 +08:00）
     → raw_id 精确去重（来源 + URL + 标题 + 日期）
     → SimHash + 标题 Jaccard/覆盖度 → cluster（同事件多源报道只出一条）
     → 主题分类（标题权重 ×2，正文命中需 ≥2 词）+ 实体抽取
     → 相关度打分 → 写 items + FTS5 → 更新 cluster → 记录 connector_state/runs
```

**打分公式（与 2.7 一致）**

`0.35 × 主题匹配 + 0.20 × 来源可信 + 0.20 × 时效 + 0.15 × 可行动 + 0.10 × 新颖`

每项单独落库，摘要里生成 `why`（来源 / 主题 / 建议动作），满足 G-10「每条推送含来源、时间、与我何干」。

**API**

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/ingest/health` | GET | 连接器状态、统计、最近一轮、错误 |
| `/api/ingest/run` | POST | 触发采集，`sources` 可选，含锁防并发 |
| `/api/ingest/digest` | GET | 按事件簇聚合的高分摘要（Agent 用它） |
| `/api/ingest/clusters` | GET | 事件簇列表 + 每组前 3 条代表条目 |
| `/api/ingest/items` | GET | 条目流，支持 topic/source/q/hours/分页 |
| `/api/ingest/search` | GET | FTS5 中文检索（二字滑窗切词） |
| `/api/ingest/subscriptions` | GET/POST | 主题订阅（主题/关键词/最低分/每日上限） |
| `/api/ingest/subscriptions/<id>/toggle|delete` | POST | 启停 / 删除订阅 |
| `/api/ingest/purge` | POST | 按保留期清理正文（标题/摘要/链接保留） |

**接入点**

- DataHub 新增指标 `info.pipeline`（14 个指标），Agent 信息域与综合摘要直接引用；
- Scheduler 新增任务「情报采集」`5 */2 * * *`（每 2 小时），手动触发实测 `ok / 200`；
- Agent 路由新增「情报 / 值得看 / 采集」关键词，问「今天有什么情报」走信息域；
- 前端 `app/ingest/`（摘要 / 事件簇 / 条目 / 搜索 / 来源与订阅），已注册 `apps.json`（autostart）。

**实测（本机 HTTP）**

- 首轮采集 119 条 / 9 个来源 / 约 3.0s；第二轮 0.3s，全部命中 `raw_id` 去重（新增 0、跳过 119）；
- 摘要返回 8 条（`evt_YYYYMMDD_*` 簇 id），首条 0.845「美股存储板块大跌」；
- 中文检索「香港」「美联储」可命中 tokens 索引；
- Agent 问「今天有什么情报值得看？」路由为「信息」，模型 5.3s 返回 8 条摘要 + 新闻联播条目；
- 调度任务 #4 手动执行 `ok`，审计链校验通过。

**约束**

- 不做登录态抓取、不绕付费墙、不高频请求；只接公开 API/RSS。
- 只存标题、摘要、链接与必要正文片段；正文保留 180 天（`purge` 可调）。
- RSS 默认留空：外网不稳定时避免整轮采集被单个源拖住；需要时在 `sources.json` 增加即可。

**未做（P1-4 / P2-4）**

- 外部 RSS 常态化源与全文抽取（正文页抓取、阅读模式解析）；
- 价格监控 / 优惠日历订阅及推送（事件已具备，尚未接通知中枢）；
- 健康、银行流水、日历连接器（2026-11-06 已完成本地 CSV / ICS 接入，见 2.19）；登录态社媒源（需单独授权与合规评估）。

---

### 2.16 P1 备份与可观测落地状态（2026-11-06）

**服务**：`system/ops/`，端口 `58027`，纯标准库 `ThreadingHTTPServer`，只监听 `127.0.0.1`；备份落 `backups/ops/`（在工作台根目录，不在任何业务应用的 data 里）。

**结构**

```
system/ops/
├── server.py          # 观测聚合 + HTTP API（:58027）+ 静态托管 app/ops/
├── backup.py          # 在线备份 / 完整性校验 / manifest / 保留代 / 恢复演练
├── ops_config.json    # keep / max_db_mb / extra_db_dirs
└── backups/ops/<YYYYMMDD_HHMMSS>/   # 每代一个目录，含各库副本 + manifest.json
```

**观测口径（`GET /api/ops/overview`）**

| 模块 | 取数方式 | 说明 |
|---|---|---|
| 应用 | `app/apps.json` + socket 端口探测（线程池 10） | 总数/在线数、自启动未监听项 |
| 基础服务 | 并行 GET `:58023/:58022/:58024/:58025/api/health`（2.5s） | 状态、延迟、关键字段 |
| 调度 | `:58024` 的 jobs / runs / dead-letter / audit verify | 任务、失败运行、死信、审计链 |
| 采集 | `:58025/api/ingest/health` | 今日条数、事件簇、失败连接器 |
| 备份 | `backups/ops` 的 manifest | 代数、最近一代、占用 |
| 磁盘 | `shutil.disk_usage(ROOT)` | 使用率 ≥90% 告警 |

`warnings` 是唯一「要不要处理」的出口：自启动应用未监听、基础服务不可用、死信、审计链断裂、最近任务失败、连接器失败、今日 0 条、超 36h 未备份、磁盘 ≥90%。页面顶部「需要处理」直接渲染这份列表。

**备份策略**

- 发现范围：工作台各应用 `data/*.db` + `extra_db_dirs`（默认含 `<PERSONAL_ROOT>/assets/app/data`、`<PERSONAL_ROOT>/career/app/backend/data`）；跳过 `.git/node_modules/backups/.venv` 等。
- 用 `sqlite3` 在线备份 API（`src.backup(dst)`），先 `wal_checkpoint(PASSIVE)`，WAL 模式下得到一致快照；备份库切换 `journal_mode=DELETE`，避免还原时缺 `-wal`。
- 每个库备份后立刻 `PRAGMA integrity_check` 并记录各表行数；单库超过 `max_db_mb`（默认 800）进 `skipped`，**不算失败**（4.3GB 的 `stock_wealth.db` 属历史行情库，不随个人数据每日复制）。
- 目录按 `YYYYMMDD_HHMMSS` 分代，保留最近 `keep`（默认 14）代；每代写 `manifest.json`（dbs / errors / skipped / total_bytes）。
- 恢复演练：把备份复制到临时目录，校验完整性并比对当前库行数，**不覆盖在线库**。

**API**

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/ops/overview` | GET | 健康、调度、采集、备份、磁盘、warnings 汇总 |
| `/api/ops/backups?limit=` | GET | 备份代数、大小、manifest 摘要 |
| `/api/ops/backup/run` | POST | 立即备份（进程内锁防并发，`label` 可选） |
| `/api/ops/backup/verify` | POST | 指定一代逐库校验（`{"id":"bk_..."}`） |
| `/api/ops/backup/restore_drill` | POST | 恢复演练（临时副本，不动在线库） |

**接入点**

- 注册 `apps.json`（第 31 个应用，autostart）；
- 调度中心新增任务「自动备份」`10 3 * * *`（每日 03:10 POST `:58027/api/ops/backup/run`，payload `{"label":"daily"}`）；
- 顺带修正种子任务「心跳检查」的方法为 GET（原来对只读 `/api/data/health` 发 POST，每 15 分钟 404 进死信）。

**实测（本机 HTTP）**

- 一次备份：8 个库 / 43.7MB / 约 5.3s，全部 `integrity=ok`；`stock_wealth.db` 按上限跳过并单列 `skipped`；
- 校验同一代：8/8 通过（行数 1 / 0 / 452 / 807 / 29787 / 10 / 200 / 50）；
- 恢复演练：8/8 通过，临时副本行数与在线库一致；
- 调度任务 #5 手动执行 `ok / HTTP 200`；overview 实测 1.3s，warnings 为空；
- `apps.status` 31 个应用登记、无重复 id；前端 `/`、`/style.css`、`/app.js` 均 200。

**未做（P1-5 后续 / P2）**

- 异地/云端副本（当前只在本机 `backups/ops`）；加密备份；
- 请求 ID、p95 延迟、LLM token/费用统计等深度可观测；
- 备份自动校验与「备份不可读」告警（目前校验/演练需手动触发）。

> 2026-11-06 已补齐以上三项（异地加密归档、请求级 P95/慢请求观测、备份自动校验与告警），见 2.18。

---

### 2.17 P1-1/P1-2/P1-3 落地状态（2026-11-06）

**P1-1 鉴权强化：TOTP 两步验证 + 设备信任**

- 表结构：`users` 新增 `totp_secret` / `totp_enabled`，`init_db` 对老库自动 `ALTER`，默认关闭、不影响既有登录；
- 算法：纯标准库 RFC 6238（HMAC-SHA1 / 30s / 6 位 / base32），校验允许前后各 1 个时间窗（手机时钟漂移）；
- 登录：密码正确后若已开启 → 未带验证码返回 `401 + needs_otp`（**不计失败**，避免误锁）；错码才计失败，
  `login_log.reason` 记「动态验证码错误」；成功后才清空限流计数；
- 接口（`system/auth/auth_api.py`）：
  - `GET /api/auth/2fa`：本人状态；待验证阶段回传密钥/otpauth URI/二维码 SVG；
  - `POST /api/auth/2fa/setup`：需当前密码，生成待验证密钥；
  - `POST /api/auth/2fa/enable`：校验 6 位码后正式开启；
  - `POST /api/auth/2fa/disable`：需密码 + 当前动态码；
  - `POST /api/auth/admin/users/<uid>/2fa/reset`：管理员逃生口（手机丢失/换机），同时吊销该用户全部会话；
- 前端：鉴权设置页新增「两步验证」卡片（二维码 + 手动密钥 + 验证码确认弹窗），账号列表显示 `2FA` 徽标与
  「重置 2FA」；桌面登录页与手机登录页在 `needs_otp` 时展开验证码输入框；
- 设备信任：沿用既有 `devices` / `sessions`（设备列表、移除设备、踢单条会话、仅本机/移动端白名单已可用）；
- 新设备登录提醒：成功后异步投递通知（同一设备当天只推一次，失败静默）；
- **需重启工作台主进程生效**（`server.py` 加载的 `auth_core` / `auth_api` / 通知模板仍是旧版）。

**P1-2 通知接入（运维 / 情报 / 鉴权）**

- 新事件（`system/notify/config.py` + `data/setting/notify.json` + 设置页事件列表）：
  - `ops.alert`：自检告警，同一问题当天只推一次；
  - `ops.backup`：每次备份摘要（成功 info、失败 error），error 级不受免打扰拦截；
  - `ingest.high_score`：一轮采集最多一张「高分速递」，相关度阈值 `sources.json → high_score`（默认 0.8）；
  - `auth.new_device`：陌生设备登录提醒；
- 投递：`system/ops/notify_bridge.py`（备份结束即投 + 每 15 分钟 overview 扫描）、
  `system/ingest/intel_notify.py`（整轮结束后汇总）、`auth_core._notify_new_device`（后台线程）；
  全部绕开系统代理直连 `127.0.0.1:58990`，失败不影响主流程；
- 卡片：`cards.py` 新增 `ops_alert` / `intel_digest` 模板；**主进程未重启前自动回落 generic 卡片，仍能送达**。

**P1-3 更多数据连接器（本地可用部分）**

- DataHub 指标 14 → 17：`ops.status`（应用在线/基础服务/最近备份/磁盘/warnings）、
  `scheduler.jobs`（任务清单/失败任务/死信）、`calendar.upcoming`（本地 ICS 日程）；
- `calendar.upcoming` 读取 `data/imports/*.ics` 与 `data/imports/calendar/*.ics`，支持 RFC 5545 折行、
  UTC / 本地 / 全天三种 `DTSTART`，按开始时间排序并去重；无文件时返回 `missing=calendar_file`；
- 健康 CSV 导入、银行流水已补（见 2.19，指标扩至 19）；招聘多源依赖登录态 / 外网，仍属待做。

**实测**

- TOTP：临时库单元验收（开启 / ±1 窗口 / 错码限流 / 关闭 / 管理员重置）+ Flask 接口验收全部通过，
  错误码与 `needs_otp` 行为符合预期；
- 通知：本地假中枢收到 `ops.backup×2`（成功/失败）、`ops.alert×2`（同批 warning 第二轮不重推）、
  `ingest.high_score×1`；卡片模板 error/warn/info 配色与内容正确；
- DataHub：17/17 指标可读；`ops.status` 实测 31 应用 / 20 在线 / 4 基础服务全通 / 磁盘 86.9%；
  `scheduler.jobs` 5 任务全启用、0 死信；`calendar.upcoming` 无导入文件时按预期返回 `missing`；
- 服务重启：Ingest(:58025)、Ops(:58027)、DataHub(:58023) 已重启生效；**主进程未重启**。

**未做**

- TLS / Tailscale 远端接入（需选型与证书）；
- 招聘多源（需登录态 / 外网与对应应用改造）；
- 飞书审批卡片直连（需飞书审批定义与回调链路）。

---

### 2.18 P2 落地状态：备份自校验 / 请求级观测 / 异地加密归档（2026-11-06）

**P2-1 备份自动校验与告警**

- `backup.py` 新增 `auto_verify(run_dir, manifest)`：备份落盘后**回读**每个备份文件，
  重新 `PRAGMA integrity_check`，并把每张表的行数与 manifest 记录比对
  （能抓到文件缺失、内容截断、行数不一致这类「写入时正常、事后不可读」的问题）；
- `run_backup` 末尾自动执行，结果写入 `manifest.verified` / `manifest.verify_summary`
  （`ok` / `checked` / `failed` / `results`）；校验失败同时追加 `errors` 并把 `ok` 置 false；
- 手工 `verify_backup` 复用同一套逻辑，避免「自动校验」和「手工校验」口径不一致；
- `notify_bridge.notify_backup`：`verified=false` 时发 **error 级** `ops.backup` 卡片，
  正文带「自动校验通过/未通过」，失败库清单进 `lines`；
- `overview` 增加 warning「最近一次备份自动校验未通过，备份可能不可读」；
- 前端备份列表状态列显示 `自动校验通过 / 自动校验失败 / 未自动校验`（历史代无该字段时为「未自动校验」）。

**P2-2 请求级可观测**

- 新模块 `system/obs/reqstats.py`：内存环形缓冲（默认 2000 条），不落盘；
  路由数字段归一化成 `:n`（避免高基数路由打散统计），静态资源与观测接口自身跳过；
- 主进程 `server.py`：`_auth_guard` 起点记 `g.req_t0`（鉴权耗时也算进请求耗时），
  `after_request` 记账；新增只读接口 `GET /api/obs/requests?window=300`
  （默认近 5 分钟，返回 total/rps/avg/P50/P95/slow/4xx/5xx/最慢请求/高频路由）；
- 权限：`/api/obs/*` 仅本机可用（鉴权门里单独判断），远端仍走 401/302，不暴露路由与调用量；
- Ops `collect_requests` 把快照并入 `overview.requests`，并产生两条 warning：
  近 5 分钟有 5xx、P95 ≥ 1000ms 且请求数 ≥ 10；
- Ops 前端「服务链路」页新增「请求观测（近 5 分钟）」区块：总量/QPS/P50/P95/慢请求/4xx/5xx、
  高频路由、最慢请求（带 HTTP 状态与「几秒前」）。

**P2-3 异地加密备份（本地归档 + 可配置同步目录）**

- 新模块 `system/ops/offsite.py`：
  - 把一代备份目录打成 zip（`ZIP_DEFLATED`，compress 默认 6），整包 **AES-256-GCM** 加密；
  - 文件格式 `OPSBK1 magic + 12B nonce + ciphertext+tag`，AAD 固定；篡改/截断会被 tag 直接拒绝；
  - 密钥只存本机 `data/ops/offsite.key`（32B 十六进制，0600），**绝不**随归档复制到同步目录；
  - 优先用 `cryptography` 的 C 实现；缺包时退回仓库内纯 Python AES-GCM
    （`system/password/aes_gcm_pure.py`），慢但可用；
- 落点：本地 `backups/ops_offsite/bk_*.zip.enc` + 同名 `.meta.json`
  （sha256、源备份 id/ok/verified、同步结果、最近一次解密校验结果）；默认保留 7 代；
- 配置（`system/ops/ops_config.json → offsite`）：
  `enabled`（默认 true）、`sync_dir`（外置盘或已同步网盘目录，**留空则只保留本地加密归档**）、
  `keep`、`compress`；`sync_dir` 不存在只记错误、不自动创建，避免写错盘；
  不做任何云端上传，异地落点完全由用户配置；
- 备份接口集成：开启后每次 `/api/ops/backup/run` 结束自动生成归档（失败只回报，不影响备份结果）；
- API：

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/ops/backup/offsite` | GET | 归档列表 + 配置（enabled / sync_dir / keep）+ 密钥路径 |
| `/api/ops/backup/offsite` | POST | 为指定代（`{"id":"bk_..."}`）或最近一代生成加密归档 |
| `/api/ops/backup/offsite/verify` | POST | 解密 + sha256 + zip 可读 + 读取内部 manifest（`{"name":"bk_...zip.enc"}`） |
| `/api/ops/backup/offsite/download?name=` | GET | 下载加密归档（文件名仅取 basename，防路径穿越） |

- 前端备份页新增「异地加密归档」区块：开关/同步目录/密钥名提示、`生成加密归档`、
  每条归档的 `解密校验通过/失败`、同步状态、`校验` 与 `下载`。

**实测（本机 HTTP，2026-11-06）**

- P2-1：手工校验历史代 `bk_20261106_031004` → 8/8 通过；完整备份 `bk_20261106_131547`（label=selftest）
  → `verified=true`、`verify_summary.checked=8`、`failed=[]`、`errors=[]`；
- P2-3：42MB 备份目录 → zip 后 10.09MB 加密文件；`verify_archive` 解密 + zip + sha256 全部通过；
  备份接口返回 `offsite.ok=true` 并自动生成 `bk_20261106_131547.zip.enc`；
- P2-2：`/api/obs/requests` 在 6 次请求后返回 `total=6 / p95=1.0ms / s5xx=0`，
  高频路由只有 `/api/health`；Ops `overview.requests.ok=true`；
- Ops `overview` 同时包含 `requests` 与 `offsite`（enabled=true、count=2、latest 为最新归档），warnings 为空；
- 重启生效：Ops `:58027`、工作台主进程 `:58990`（pythonw `server.py --public`），登录态保留。

**仍未做（P2 之外）**

- TLS / Tailscale 远端接入；
- 招聘多源（健康 CSV、银行流水已于 2.19 完成）；
- 飞书审批卡片直连；
- 归档直接上传对象存储（当前设计只做「本地加密 + 用户配置的同步目录」，不接管云端凭证）。

---

### 2.19 健康 CSV / 银行流水多源接入（2026-11-06）

**定位**：继续走 DataHub「本地文件只读接入」这条路，不写业务库、不改健康/资产应用；
用户把导出的 CSV 放到固定目录，Agent / 手机端即可通过统一指标读取。

- 新模块 `system/datahub/local_imports.py`：
  - 文件发现：`data/imports/health/**/*.csv`、`data/imports/bank/**/*.csv`（最多 24 个文件，
    单文件 200MB、单次 20 万行上限，超出截断并在 `skipped` 说明）；
  - 编码与格式：UTF-8(BOM) / GB18030 自动识别，逗号/制表符/分号自动定界，
    表头允许前置说明行（支付宝/银行导出常见）；
  - 解析结果按（路径, mtime, 大小）缓存在内存，文件不变不重复解析。

**健康 CSV（`health.imports`，19 个指标之一）**

| 来源 | 识别方式 | 归一化 |
|---|---|---|
| Apple 健康 `export.csv` | 表头含 `startDate/endDate` 或数据行含 `HKQuantityTypeIdentifier` | 体重→kg、步数→步、睡眠类别仅统计 `Asleep*` 并按起止时长折小时、静息/心率→bpm、血压、饮水、运动时长 |
| 华为/小米/通用宽表 | 表头有 ≥2 个指标列（日期 + 体重/步数/睡眠/心率…） | 支持 `体重(斤)`、`睡眠(分钟)`、`饮水(L)` 等单位换算 |
| 长表 | 日期 + `类型/指标` + `数值`(+`单位`) | 类型别名映射到统一指标 |

- 聚合口径：步数/睡眠/饮水/运动/热量按日 **求和**，心率/血压按日 **平均**，体重取当日 **最后一条**；
- **多设备去重**：同一指标同一天可能来自 Apple 与华为，按「记录最多的来源」为主来源，
  避免步数/睡眠翻倍（`types[].source` 标注实际采用来源）；
- 输出 `types`（最新/均值/最小/最大/样本数）、`daily`（体重/步数/睡眠/心率近 N 天）、`last_date`、
  `files`、`sources`、`skipped`；无文件返回 `missing=health_csv`，有文件但无有效行返回
  `missing=health_records`。

**银行流水（`wealth.bank_flows`）**

- 支持支付宝（`收/支` + 交易分类 + 商品说明）、微信（`收/支` + 金额(元) + 当前状态）、
  常见银行（交易日期/摘要/交易金额/借贷标志/对方户名/余额）与独立 `收入/支出` 列、英文通用账单；
- 方向判定优先级：`收/支` 或借贷标志 → 独立收入/支出列 → 金额正负号 → 无法判断时标记
  `unknown` 且**不计入**收支合计（`warnings` 提示笔数）；`不计收支`、失败/关闭/撤销交易直接跳过；
- 分类：优先用账单自带 `交易分类`，否则按摘要/对方关键词粗分（工资/餐饮/交通/购物/居住/医疗/
  教育/理财/转账/通讯/娱乐/其他）；
- 去重：同一笔账单被银行和支付宝各导出一份时，按（日期, 金额, 对方, 摘要）去重，输出 `duplicates`；
- 隐私：不解析、不保留卡号/账号列，对方与摘要中的 12 位以上连续数字替换为 `****`；
- 输出：`income` / `expense` / `net` / `unknown` / `duplicates` / `by_category` / `daily` /
  `top_expenses` / `top_income` / `sources` / `skipped`；无文件返回 `missing=bank_csv`。

**实测（本机 HTTP，`data/imports` 临时样例，验证后已删除样例文件）**

- 健康：Apple 导出 4 条 + 华为宽表 8 条 + 长表 3 条 → `health.imports` 共 15 条；
  4 类指标按主来源输出：体重 67.9kg（近 2 天）、步数 7680、睡眠 6.8h、心率 60bpm；
  `daily.weight` 为 11-05 68.1 / 11-06 67.9；Apple 睡眠 7.33h 正确折算并被主来源去重；
- 银行：支付宝 + 工行 + 微信 + GB18030 编码银行 CSV 共 11 笔 → 收入 25596、支出 3667.8、
  净 21928.2、`duplicates=0`、`sources=alipay,bank,wechat`；分类正确（工资/居住/购物/餐饮/交通/转账），
  `不计收支` 转账未计入；
- 删除样例后两个指标均正常返回 `missing=health_csv` / `missing=bank_csv`，`ok=true`、`count=0`；
- DataHub `:58023` 已重启，`catalog.json` 指标 17 → **19**。

**仍未做**

- 招聘多源（需登录态 / 外网）；
- 健康/银行数据回写对应应用（当前设计只做只读接入，避免跨库写冲突）；
- 银行流水按账户/月份账单 PDF 解析（当前只支持 CSV）。

---

## 3. 个人智能体 P0 实现（基于以上地基）

### 3.1 服务结构

```
system/agent/
├── server.py                 # Flask + SSE，:58022
├── runtime/
│   ├── graph.py              # 主图
│   ├── agents/
│   │   ├── health.py
│   │   ├── wealth.py
│   │   ├── career.py
│   │   ├── life.py
│   │   ├── info.py
│   │   └── system.py
│   ├── tools/
│   │   ├── registry.py
│   │   └── datahub_tools.py  # 统一走 DataHub，不直连应用
│   ├── memory/
│   ├── scheduler_client.py   # 调 :58024
│   ├── approvals.py
│   ├── audit.py
│   ├── redact.py
│   └── llm.py
├── constitution.md
└── prompts/
```

### 3.2 主图节点

```
START
 → load_profile        # 核心记忆、目标、权重、底线
 → load_context        # DataHub 批量取数 + 缓存
 → route               # 意图分类（模型优先，规则兜底）
 → plan                # 生成步骤计划 + 预算
 → policy_check        # 权限、风险、隐私、健康优先
 → [health|wealth|career|life|info|crossborder|system] 子图（可并行）
 → reflect             # 证据校验、数字来源校验
 → merge               # 去重、冲突标注、排序
 → propose             # 生成建议/动作/审批
 → finalize            # 输出 + 记账 + 写记忆
END
```

**关键中断点**

- `policy_check` 失败 → 返回「不能做 + 原因」。
- 需要审批 → `interrupt`，等桌面/飞书回调。
- 数据缺失 → 输出「缺什么」，不猜。
- 预算超限 → 输出已完成部分 + 停止原因。

### 3.3 工具调用统一走 DataHub

```python
# 伪代码
async def wealth_overview(ctx):
    data = await datahub.batch(["wealth.portfolio", "wealth.net_worth", "wealth.risk_state"])
    return ToolResult(
        data=data,
        evidence=[{"metric": k, "as_of": v["as_of"], "source": v["source"]} for k, v in data.items()],
    )
```

**规则**

- 工具不直连 `finacal`/`health` 的数据库。
- 每个工具必须返回 `evidence`。
- 数字类回答必须引用工具结果；无结果就 `unknown`。
- 写类工具必须带 `risk` 与 `dry_run`。

### 3.4 记忆与审批

- 记忆块：`user_profile`、`goals`、`health_policy`、`wealth_policy`、`career_policy`、`boundaries`。
- 每日日记 `data/agent/notes/YYYY-MM-DD.md`。
- 会话结束异步整理；核心记忆变更走审批。
- 审批表与审计表见 2.3；桌面与手机共用同一 API。

### 3.5 前端

- 桌面五页：对话 / 今日 / 目标 / 待批准 / 记忆 / 运行（六页，运行可并入今日）。
- 桌面卡片：今日一句话 + 待批准数 + 三目标状态。
- 手机四 tab：今日 / 对话 / 待批准 / 我的。
- 所有数字可点回源应用或 DataHub 指标。

### 3.6 与工作台集成

| 集成 | 改动 |
|---|---|
| `app/apps.json` | 新增 `agent`、`datahub`、`scheduler`、`crossborder` 四条记录 |
| 主进程代理 | `/agent/*`、`/api/agent/*` 反代到 `:58022`；`/crossborder/*`、`/api/cb/*` 反代到 `:58026`，复用登录 |
| 手机白名单 | `MOBILE_ALLOW` 增加 `/api/m/agent/`、`/api/m/health/`、`/api/m/finacal/`、`/api/m/crossborder/`（只读案件进度与到期事项） |
| 通知模板 | `agent_daily_brief`、`agent_alert`、`agent_approval` |
| 飞书回调 | 卡片 action → 主进程 → Agent approvals |
| 设置 | 目标权重、风险档位、预算、运行模式、L2 白名单、隐私授权 |

### 3.7 技能 / 跨会话记忆 / 人格（借鉴 Hermes Agent）

评估过 `NousResearch/hermes-agent`（MIT，Python）：整体运行时较重（自带 gateway、桌面端、Nous Portal
模型额度、多平台接入），**不直接替换本项目 Agent**；只吸收它的四个机制，用纯标准库实现：

| 机制 | Hermes 做法 | 本项目落地 |
|---|---|---|
| 技能（程序性记忆） | `~/.hermes/skills/*.md`，渐进式披露 | `system/agent/skills/*.md` + `data/agent/skills/*.md`，`skills.py` 按问题匹配，命中才把正文注入，一次最多 2 个 |
| 跨会话召回 | FTS5 + 摘要 | `store.py` 新增 `msg_fts`（FTS5，中文按 2-gram 切），`recall()` 跨会话召回，按命中词数二次过滤 |
| 人格 | `SOUL.md` | `system/agent/SOUL.md`，每次对话拼在 system 提示词最前 |
| 技能格式 | agentskills.io 标准 | frontmatter `name/description/when/tags` + Markdown 正文，可直接拷给其它 agent |

接口：`GET /api/skills`、`GET /api/skills/<name>`、`GET /api/soul`、`GET /api/memory/recall?q=`；
`/api/chat` 响应新增 `skills`（本次命中的技能）与 `recall`（召回的旧对话），控制台右侧新增「技能库」面板。

内置技能：`workbench-app-troubleshoot`（应用打不开排查）、`weekly-review`（周复盘）、
`local-csv-import`（健康/银行 CSV 接入）、`crossborder-checklist`（跨境清单与合规红线）。

### 3.8 编排（LangGraph）与外部工具（MCP）

- **编排**：`graph.py` 用 LangGraph `StateGraph` 把主流程拆成
  `prepare → (write | read) → polish → persist`：写操作只生成审批；读操作先并发取指标再让模型润色。
  `persist` 统一落库（用户消息与回答一起写，避免中途失败产生半条会话）。依赖缺失或执行异常自动退回
  `router.answer`，响应 `engine` 字段标记 `langgraph` / `router-fallback`，模型或图挂了也有回答。
  `GET /api/graph` 返回引擎版本与 `mermaid` 图，便于排查实际走的节点。
- **MCP**：`mcp_client.py` 自实现 stdio JSON-RPC 客户端（`initialize` / `tools/list` / `tools/call`），
  不引入官方 SDK。配置 `data/setting/mcp.json`，`{"servers": {}}` 即不加载；当前已接 3 个真实 server：

| server | 启动方式 | 工具数 | 用途 |
|---|---|---|---|
| `fetch` | `python -m mcp_server_fetch --allow-private-ips` | 1 | 抓网页转 Markdown（本机 DNS 走代理 fake-IP，必须允许私有地址） |
| `files` | `node <全局 node_modules>/@modelcontextprotocol/server-filesystem/dist/index.js <REPO>\docs` | 16 | 只读查 docs（列目录/读文件/搜文件名） |
| `time` | `python -m mcp_server_time --local-timezone Asia/Shanghai` | 3 | 当前时间/时区换算 |

```json
{"servers": {"files": {
  "command": "D:\\nodejs\\node.exe",
  "args": ["C:/Users/<user>\\AppData\\Roaming\\npm\\node_modules\\@modelcontextprotocol\\server-filesystem\\dist\\index.js",
           "<REPO>\\docs"],
  "enabled": true, "read_only": true, "timeout": 60}}}
```

  安全策略：`read_only` 默认 true，工具名命中 `write/create/delete/update/rename/upload/execute`
  等写动词直接拒绝（`files` 的 `write_file`/`move_file` 已被拒，实测返回只读提示）；不做自动安装，
  命令必须已在 PATH。`polish` 节点把已启用 server 的工具以 function calling 交给模型，模型调用后
  执行、把结果回灌再总结一次；渠道不支持 `tools` 时自动跳过。提示词里会带上 `allowed_paths()`
  给出的可读目录，避免模型把「docs 目录」拼成 `docs/docs`。
  `GET /api/mcp/servers|tools`、`POST /api/mcp/call` 可单独调试；`/api/tools` 会把 MCP 工具一并列出。

  踩坑记录（换机重装时照做）：
  - `npx -y @modelcontextprotocol/server-filesystem` 在本机首启 60s 无响应（下载 + `.cmd` 包装管道），
    改为 `npm i -g` 后直接 `node dist/index.js` 启动；
  - 本机 npmmirror 对部分包返回 500（`ER_NO_SUCH_TABLE`），npm 安装统一加
    `--registry=https://registry.npmjs.org`；
  - `mcp_server_fetch` 首次抓 HTML 会在 `readabilipy/javascript` 里跑 `npm install`（Readability.js），
    默认 120s 被 kill 导致 tools/call 超时；预先在该目录装好依赖后，抓取 1.7s 返回。
- 依赖：`langgraph 1.2.20`（Python 3.14，随附 langchain-core / pydantic 等），装在系统 Python。

未采纳：子 Agent 并行、20+ 消息平台网关（Hermes 的 gateway 与桌面端，本项目只需要工作台内入口）。

---

## 4. 实施顺序与依赖

### P0：地基 + 只读 Agent

| 步骤 | 交付 | 依赖 | 验收 |
|---|---|---|---|
| P0-0 | DataHub + 10 指标 | 各应用 API | 只读、p95、缺项降级 |
| P0-1 | Scheduler + 事件 | 通知中枢 | 晨报准时、事件去重 |
| P0-2 | Approvals + Audit | DataHub | 未批准 0 副作用 |
| P0-3 | Agent Runtime + 记忆 | DataHub/Scheduler/LLM | 混合问题路由、证据可查 |
| P0-4 | 桌面六页 + 卡片 | Agent API | 登录后可用 |
| P0-5 | 手机 Agent 四 tab | Agent API + 白名单 | 手机完成审批闭环 |
| P0-6 | 飞书模板 + 回调 | 飞书桥 | 手机收到并批准 |

### P1：连接与内容

| 步骤 | 交付 | 依赖 |
|---|---|---|
| P1-1 | Tailscale/TLS + 设备管理 | 鉴权 |
| P1-2 | 信息采集管线 + 10 源 | DataHub/调度 |
| P1-3 | 健康 CSV 导入 + 招聘多源 | DataHub（健康 CSV 已完成，见 2.19；招聘待做） |
| P1-4 | 价格监控 + 订阅审计 | 信息管线 |
| P1-5 | 自动备份 + 可观测仪表盘 | 运维 |
| P1-6 | 企业微信通道 | 通知中枢 |
| P1-7 | 跨境政策情报 + 来源分级（T0–T4） | 信息管线 |
| P1-8 | 跨境案件跟踪（身份/银行/券商）+ 费用台账 | 政策情报/审批 |
| P1-9 | 网络资产台账 + 线路健康检查 + 续费提醒 | 调度/飞书 |

### P2：云与离线

| 步骤 | 交付 | 依赖 |
|---|---|---|
| P2-1 | 零知识中继 + 加密同步 | 设备信任 |
| P2-2 | 手机离线队列 + 文件上传 | 手机端 |
| P2-3 | 本地模型适配 | LLM 层 |
| P2-4 | 邮件/OCR/社媒连接器 | 信息管线 |
| P2-5 | 材料清单 + 预约跟踪 + 持牌顾问交接记录 | 案件系统 |
| P2-6 | 合规固定出口 + 敏感域 bypass + 加密文件保险箱 | 网络基建/账号加密 |

### 依赖图

```
DataHub ─┬─> Agent Runtime ─> Desktop UI
         ├─> Mobile Agent ─> Feishu Approval
Scheduler┘
Approvals ─> Audit ─> Mobile
Auth/Device ─> Remote Access ─> Cloud Sync
Ingest ─> Info Agent ─> Price/Deal
Backup/Observability ─> Operations
Ingest ─> Policy Feed ─> CrossBorder Cases ─> Mobile/Feishu Reminder
Network Assets/Checks ─> CrossBorder Cases ─> Audit
```

---

## 5. 验收清单（基础能力）

| 编号 | 验收项 | 通过标准 |
|---|---|---|
| G-01 | 数据网关只读 | 代码扫描无写接口；SQLite 只读打开 |
| G-02 | 指标一致性 | 抽样 20 字段与应用页一致 |
| G-03 | 缺数据降级 | 单应用离线，批量仍返回其他指标 |
| G-04 | 调度去重 | 同事件 5 次只处理 1 次 |
| G-05 | 关机补发 | 只补一次摘要，不重放 |
| G-06 | 审批闸门 | 未批准动作 0 副作用，可撤销 |
| G-07 | 隐私出域 | L4 数据 0 次进入 LLM/日志 |
| G-08 | 手机闭环 | 飞书 → 手机 → 批准 → 结果可见 |
| G-09 | 远程访问 | 外网可用，无公网端口 |
| G-10 | 信息相关度 | 每条推送含来源/时间/与我何干 |
| G-11 | 备份恢复 | 任一 DB < 10 分钟恢复 |
| G-12 | 崩溃恢复 | 子应用 30 秒内自动拉起 |
| G-13 | 来源分级 | 案件依据 100% 带 T0/T1 链接；T4 不进入建议 |
| G-14 | 不代办 | 全系统无代填/代签/代交接口；材料只存状态 |
| G-15 | 网络可解释 | 任一境外目标打不开，能定位到线路/出口/DNS 层 |
| G-16 | 网络合规 | 敏感站点访问记录含出口与线路；无住宅代理伪装入口 |

---

## 6. 风险与取舍

| 风险 | 说明 | 取舍 |
|---|---|---|
| 地基过度设计 | DataHub/Scheduler/Cloud 一起上，拖慢 Agent | P0 只做 DataHub 10 指标 + 轻调度；云放 P2 |
| 云端隐私 | 中继存明文风险 | 只存密文；默认不同步健康/金融原始数据 |
| 信息合规 | 抓取登录态/付费墙风险 | 只用 RSS/公开 API；不绕过、不高频 |
| 手机范围膨胀 | 想把所有应用搬上手机 | P0 只做 Agent/审批/健康快记/只读摘要 |
| 数据双写 | Agent 复制应用数据导致口径分裂 | 不复制；只缓存响应，源数据归应用 |
| LLM 不可靠 | 免费模型限速/断连 | 意图模型优先、规则兜底、模板降级、熔断 |
| 审批疲劳 | 每件事都要批 | 只对 L2+；白名单逐项开；每天推送上限 |
| 多设备冲突 | 目标/记忆互相覆盖 | 版本号 + 人工合并；低风险 LWW |
| 安全暴露 | 公网端口/弱 token | Tailscale + TLS + 设备吊销；不端口映射 |
| 跨境合规 | 代办灰产、伪造材料、规避外汇/税务 | 只做跟踪与提醒；六道闸门；不提供代填/代交接口 |
| 政策时效 | 政策变化快，旧结论误导 | 每条带 `published_at`/`expires_at`；过期标 `stale`；官方源优先 |
| 社媒噪声 | 代办广告与小道消息被当成政策 | T4 只做线索；必须官方核实才能进入案件依据 |
| 线路误用 | 用代理改变出口以「匹配」开户地 | 敏感域走合规固定出口并留痕；不提供住宅代理入口 |

---

## 7. 与需求文档的映射

| 基础能力 | 对应需求编号 |
|---|---|
| DataHub | S-01、S-02、7.4 |
| Scheduler/事件 | S-05、7.6 |
| Approvals/Audit | A-06、S-07、8.2 |
| 身份/设备/隐私 | 8.1、8.3、7.8 |
| 手机端 | U-09、7.8 |
| 云协同 | 1.4 #8/#9、7.6.1 |
| 信息管线 | 5.7.5、I-01/I-02、6.9 |
| 数据接入 | H-08、5.7、2.8 |
| 备份/可观测 | O-01/O-03、7.9 |
| LLM 层 | 7.7、S-08 |
| 跨境案件 | 5.5.2 X-01～X-09、6.10/6.11、7.10 #9 |
| 网络基建 | 5.5.2 X-05、6.12、7.10 #10、SS-05/LS-11 |
| 政策来源分级 | 5.5.3、6.10、IS-07、8.1 第 12 条 |

---

## 8. 仍需确认

1. 远程访问选 **Tailscale** 还是已有 VPN/域名？
2. 云端是否只做加密备份，不做实时同步？
3. 手机 P0 是否接受「只做 Agent + 审批 + 健康快记 + 只读摘要」？
4. 信息源里哪些可以接受登录态抓取（微博/小红书/雪球），哪些只走公开源？
5. 健康导入先支持哪种格式（Apple Health / 华为 / 小米 / 通用 CSV）？
6. 备份目的地：本地第二块盘、NAS、WebDAV 还是对象存储？
7. DataHub 是否接受独立进程（推荐），还是并入主进程（不推荐）？
8. 手机端是否需要语音输入/拍照上传？如果需要，优先级放在 P1 还是 P2？
9. 跨境是否先只做香港？新加坡/日本/其他辖区是否进入本期？
10. 身份目标是「居留 + 续签 + 7 年永居」，还是也要考虑其他路径？
11. 海外资产配置是否沿用稳健档上限（海外 ≤20%、单一辖区 ≤10%、单一机构 ≤5%、单一外币 ≤15%、零杠杆）？
12. 是否愿意把持牌顾问/律所/税务师的费用纳入成本台账？是否需要机构尽调评分？
13. 网络基建：eSIM 优先还是本地实体 SIM？是否已有可用的合规固定出口（自建 VPS/云主机）？
14. 证件与材料扫描件是否放进本地加密保险箱（只给 Agent 看「齐全状态」）？
