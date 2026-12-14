# 羊毛看板（wool）设计开发文档

> 版本 v1.2 · 2026-12-13 · 状态：**v1.1 已实现（邮件采集通道）→ v1.2 已实现（粘贴通道 + 定时采集 + 主进程接入）**
> 目标产物：工作台新增第 33 个注册应用 `wool`（羊毛看板），独立进程、独立端口、独立数据目录。
> 相关文档：[工作台技术架构](工作台技术架构.md)（§2 子应用容器 / §8 新增子应用清单）、[README](../README.md)（§2 应用地图）
> 一致性基线：本文引用的事实（端口占用、注册表字段、扩展卡片写法、通知契约、调度接口）均以
> `app/apps.json`、`system/widgets.py`、`system/notify/hub.py`、`system/scheduler/server.py`
> 与 `system/datahub/catalog.json` 的当前源码为准。
>
> **v1.1 变更摘要**：新增 §14「邮件采集通道」（已实现，IMAP + Gmail API 双通道）；
> §3.5 收益口径改为「非人民币按原币记录，不擅自折算」；§15 记录实际落地结果与与本文的偏差。
>
> **v1.2 变更摘要**：新增 §14.11「粘贴通道」（已实现，规则优先 + LLM 兜底，补上银行 App / 微信群
> / 短信里没有邮件可采的缺口）；§15 更新文件清单、实测结果与待办；
> 登记调度中心每日 09:05 自动采集；桌面卡片与通知模板已随主进程重启生效。

---

## 0. 一句话定位

**羊毛看板 = 个人「薅羊毛」情报台账**：把散落在银行 App、运营商活动页、电商满减、AI 订阅邀请码
里的限时优惠，统一收成一张可排序、可提醒、可复盘的清单，并且记清楚「实际薅到了多少钱」。

---

## 1. 背景与目标

### 1.1 背景

工作台目前有 32 个注册应用，覆盖待办、媒体、金融、公考、跨境等方向，但**没有一块地方管「钱本身的白捡机会」**。
现实中的困扰是三件事：

1. **信息散**：银行信用卡周周刷、运营商每月送、电商大促、积分过期、订阅赠送额度——它们分布在
   App 里、公众号里、社群里、邮件里。没有一处能一眼看完「这周有哪些能薅、截止到什么时候」。
2. **记不住**：看到过但来不及薅的，等到想起来已经过期。薅到了的也没记金额，月底算不清「这个月薅了多少」。
3. **不可信**：群里转的「羊毛」九成是过期或钓鱼链接，没有可信度标记与核实状态，只能自己一个个点开验。

### 1.2 目标

| 编号 | 目标 | 可验证口径 |
|---|---|---|
| G1 | 汇总各渠道羊毛（**银行**为一等公民，另含运营商、电商、AI 订阅、线下） | 渠道模型支持 `bank` 类型，银行类目可独立筛选与统计 |
| G2 | 任何一条羊毛都能回答「值多少 / 什么时候截止 / 我要付什么代价 / 靠不靠谱」 | 条目字段完整率校验见 §6.4 |
| G3 | 临近截止自动提醒，不漏薅 | 到期前 T-3 / T-1 触发通知；提醒幂等不重复推 |
| G4 | 月度收益可核算 | 流水按月汇总「已到账收益」，与手工记账对得上 |
| G5 | 决策只在后端做，前端零运算 | 前端不出现统计/聚合/日期比较逻辑（工作台分层铁律） |
| G6 | 为后续接入 Muse 等 AI 订阅类羊毛预留结构 | 见 §9，本期不实现但字段与接口留口 |

### 1.3 非目标（v1 明确不做）

| 不做 | 原因 |
|---|---|
| 代用户注册账号、代收验证码、代过风控 | 违反平台 ToS，且触碰安全红线（§1.4） |
| 代绑卡、代下单、代付款、代转账 | 资金动作必须人工完成，系统只做记录与提醒 |
| 接入银行网银 / U 盾 / 账单接口 | 凭证与资金数据风险远大于收益 |
| 自动抓取全网羊毛 | v1 以人工录入 + 批量导入 + LLM 抽取草稿为主；自动采集留到 v2 复用 ingest 管线 |
| 收益预测 / 收益率估算 | 不编数字，只记用户自己确认到账的金额 |
| 多用户 / 团队协作 | 个人工作台，单用户本地库 |

### 1.4 合规红线（一票否决，触发即停）

1. **不存敏感凭据**：银行卡号、身份证、手机号、账号密码、验证码、CVV 一律不进库。
   需要指代某张卡时只写别名 + 后 4 位（如「招行 经典白 尾号 8823」）。
2. **不做资金动作**：看板不提供「一键领取/一键下单/一键支付」按钮，条目里只放**官方活动页链接**，
   由用户自己点开、自己操作。
3. **来源未核实不采信**：社媒、群聊、论坛转述的羊毛，默认 `verify_state=unverified`，
   必须用官方页面或官方客服口径核实后才能升级为 `ok`，并记 `evidence_url`。
4. **LLM 抽取只作草稿**：任何 OCR / 模型抽取结果落到 `draft` 状态，人工确认后才转正式条目。
   （沿用 README §4 铁律 8）
5. **邀请码类凭据标注不可外传**：邀请码、优惠码属半公开凭据，落库时打标 `sensitive=true`，
   导出时默认脱敏。
6. **不做批量薅号**：不提供多账号注册、养号、批量兑换能力。

---

## 2. 应用定位与接入方式

### 2.1 接入形态

沿用工作台**独立子应用模式**（与 hotlist / events / crossborder 同构）：

| 维度 | 取值 | 说明 |
|---|---|---|
| 注册 id | `wool` | 桌面卡片、Dock、路由前缀统一 |
| 名称 | 羊毛看板 | Dock 展示 |
| 端口 | **58029** | 已核：`app/apps.json` 现用最高为 58028（finhelper）；Windows 保留段实测仅 5357 与 50000–50059，58029 可用 |
| 后端 | `system/wool/server.py` | **纯标准库 `http.server`**，零第三方依赖，任何 Python 3 都能跑 |
| 前端 | `app/wool/` | Vue 3 本地化（`vendor/vue.global.prod.js` 自带，不引 CDN） |
| 数据 | `data/wool/wool.db` | SQLite + WAL |
| 监听 | `127.0.0.1` | 不直接对外；手机端走主进程 `/api/m/*` 白名单代理 |
| 卡片 | `system/widgets.py` 注册 `card_wool` | 只读，不触发任何业务动作 |

> **为什么不用 Flask**：工作台可能用系统 Python（`C:\Python314`）拉起子服务，该解释器无第三方包。
> 与 hotlist / events / crossborder 一致，统一标准库。

### 2.2 职责边界（沿用工作台强制约定）

| 层 | 允许 | 禁止 |
|---|---|---|
| `app/wool/` 前端 | 渲染接口 JSON、动画、交互状态 | 统计 / 聚合 / 日期比较 / 打分 |
| `system/wool/` 后端 | 自己库的读写、业务运算、打分、提醒调度 | 越过主进程访问别的子应用数据 |
| 主进程 `server.py` | 只读聚合、鉴权、移动代理 | 代跑 wool 的业务逻辑 |
| `system/widgets.py` 卡片 | 只读 wool 的 HTTP 接口或只读开库 | 写库、触发同步、触发提醒 |

### 2.3 与现有应用的关系

| 关系 | 说明 |
|---|---|
| `todo` | wool 的「参与动作」可手动回链到 todo 生成待办（一期只给链接，不自动写 todo） |
| `ingest` | v2 复用其采集管线做自动抓取；一期 wool 自带独立的人工录入与导入通道 |
| `scheduler` | 到期扫描与周报走 Scheduler cron，不自己起常驻线程 |
| `datahub` | 注册 `wool.summary` 指标，供 Agent 读「本月薅了多少」 |
| `notify` | 到期提醒走主进程通知中枢，飞书卡片自然可达 |
| `finacal` | 收益金额与资产收益**分账**：wool 只记「羊毛收益」，不算投资收益率，不写入 finacal 库 |
| `events` | 共享三态核实字段与来源分级思路，但数据完全独立 |

---

## 3. 领域模型

### 3.1 核心对象

```
channel（渠道/机构） 1 ─── n deal（羊毛条目） 1 ─── n action（参与流水）
       │                        │
       │                        ├─ 0..1 source（信息来源，可信度 T0–T4）
       │                        └─ 0..n reminder（到期提醒）
       └────────────────────────┘
```

| 对象 | 一句话 | 关键字段 |
|---|---|---|
| `channel` | 谁给的（招商银行信用卡 / 某电商 / Muse） | `kind`(bank/telecom/ecom/ai/local/other)、`name`、`alias` |
| `deal` | 一条具体的羊毛 | 收益、门槛、时限、链接、核实状态、状态 |
| `source` | 消息从哪来，值多少信任 | `url`、`trust`(T0–T4)、`last_fetch_at` |
| `action` | 我实际做了什么、到账多少 | `kind`(claim/subscribe/pay/redeem/ledger)、`amount`、`happened_at` |
| `reminder` | 什么时候提醒我 | `remind_at`、`kind`(deadline/expiry/custom)、`done` |

### 3.2 羊毛条目的状态机

```
        ┌──────────────┐  核实通过   ┌──────────┐  点了参与   ┌──────────┐  确认到账   ┌────────┐
        │ draft 草稿   │──────────▶ │ verified │──────────▶ │ claimed  │──────────▶ │  done  │
        └──────────────┘             │ 已确认   │             │ 已参与   │             │ 已到账 │
                                     └────┬─────┘             └────┬─────┘             └────────┘
                                          │ 过期                   │ 过期
                                          ▼                        ▼
                                     ┌──────────┐             ┌──────────┐
                                     │ expired  │             │ expired  │
                                     └──────────┘             └──────────┘
                                     任意状态 ──核实不通过──▶ rejected（已失效，保留档案）
```

- 状态字段：`status ∈ {draft, verified, claimed, done, expired, rejected}`
- 状态推进全部由后端做，前端只发意图（`POST /api/deals/<id>/verify|claim|confirm`）。
- `expired` 由到期扫描自动置位，但**不删除**（历史收益统计要用）。

### 3.3 核实状态三态（与 events 应用同口径）

| 值 | 含义 | 可否参与 | 可否计入收益 |
|---|---|---|---|
| `ok` | 已与官方页面/客服口径比对一致 | 可 | 可 |
| `unverified` | 仅有二手来源，尚未核实 | **不可**（只能观望） | 否 |
| `rejected` | 核实为失效/虚假/钓鱼 | 不可 | 否 |

> 铁律：`verify_state=unverified` 的条目**不进入**概览 KPI，也不触发参与动作入口，只在「待核实」页出现。

### 3.4 渠道类型（channel.kind）

| kind | 含义 | 典型条目 |
|---|---|---|
| `bank` | 银行 / 信用卡 / 支付机构 | 首刷礼、分期免息、返刷卡、免运费白名单 |
| `telecom` | 运营商 | 套餐赠送、流量券、积分兑礼 |
| `ecom` | 电商 / 本地生活 | 满减、返现、优惠券、试用装 |
| `ai` | AI 订阅 / SaaS | 邀请码换额度、赠送 token、免费试用延长 |
| `local` | 线下 | 到店返、支付立减、政务消费券 |
| `other` | 其他 | —— |

### 3.5 收益形式（reward_type）与价值口径

| reward_type | 单位 | 记录口径 |
|---|---|---|
| `cash` | 元 | 明确金额（返现、返刷卡） |
| `discount` | 折扣率 / 满减额 | `reward_amount` 记优惠额，`threshold_amount` 记门槛 |
| `credit` | 元 | 信用卡额度/里程折算金额 |
| `points` | 积分 | 同时记 `reward_desc` 的兑价口径（如 100 积分 = 1 元） |
| `token` | token / 次 | AI 订阅类（Muse 即此类），记 `reward_amount` + `reward_unit` |
| `gift` | 件 | 实物/券包，价值记 0，描述写明 |

> **口径统一**：`reward_amount` 一律记**原币数值**，`reward_unit` 记原币种（元 / USD / token / …）。
> **不擅自折算汇率**——固定汇率会过期，折算值属于编造数据；需要人民币口径时由用户在流水里
> 自行按当月汇率填写 `action.amount`（那是他自己的账，不是平台的承诺）。
> 不确定能折算多少的（gift、积分无兑价）记 0 并在 `reward_desc` 写明，**不猜数**。
> 排序与打分用的是**相对大小**（`min(50, reward_amount)` 线性映射），跨币种可比，不会因为汇率假设而失真。

### 3.6 来源可信度分级 T0–T4（沿用 crossborder 分级思路）

| 级别 | 含义 | 例子 |
|---|---|---|
| T0 | 官方一手（活动页、App 内页、官方公告） | 银行信用卡中心活动页 |
| T1 | 官方客服/官方公众号/官方邮件 | 银行微信公众号推文 |
| T2 | 权威媒体/持牌资讯站报道 | 媒体专题页 |
| T3 | 社区整理（值得买、羊毛站、博主） | 什么值得买帖子 |
| T4 | 群聊/论坛/私域转述 | 微信群截图 |

- T4 条目**强制** `verify_state=unverified`，且必须经 T0–T2 核实才可升级。
- 来源带 `trust` 的条目在打分中占 15% 权重（§8.3）。

---

## 4. 功能需求

### FR-01 概览（dashboard）

- **收益卡**：本月已到账收益（Σ `action.kind=ledger` 且 `verify_state=ok`）、本月进行中条数、本月已薅笔数、
  环比上月增减（无上月数据写「—」，不写 0）。
- **时间轴**：最近 7 天的到期提醒（即将截止的排前面）。
- **分类占比**：按 `channel.kind` 的收益占比条。
- **待办提示**：`unverified` 条目数、「3 天内截止且尚未参与」条数。
- 全部由后端 `GET /api/summary?month=YYYY-MM` 一次返回，前端不做二次聚合。

### FR-02 羊毛库（列表）

- 默认视图：状态分组（可参与 / 待核实 / 已参与 / 已到期），按「可行动性分」降序。
- 筛选：状态、渠道类型、具体渠道、收益形式、标签、截止区间、来源级别、关键词。
- 排序：可行动性分（默认）/ 截止时间 / 收益金额 / 更新时间。
- 每行显示：标题、渠道、收益摘要、截止倒计时、核实状态徽标、标签。
- **倒计时由后端算好返回**（`deadline_in_days` / `deadline_label`），前端不做日期比较。
- 支持列表视图 / 看板视图（按渠道分列）切换。

### FR-03 条目详情与编辑

- 字段分四组：**收益**（形式/金额/单位/门槛/说明）、**条件**（参与资格/渠道/标签）、
  **时限**（起止时间、邀请码与码有效期）、**证据**（活动页链接、来源、核实状态、备注）。
- 保存走 `PATCH /api/deals/<id>`，字段级校验在后端（金额 ≥ 0、时间顺序、kind 枚举合法）。
- 删除为软删（`deleted_at`），误删可恢复。

### FR-04 参与与收益流水

- 从条目一键「标记已参与」→ 生成 `action(kind=claim)`，条目状态 `verified → claimed`。
- 「确认到账」→ 生成 `action(kind=ledger, amount=X)`，条目状态 `claimed → done`。
- 流水页：按月分组，显示收益构成（渠道 / 收益形式 / 单笔金额）。
- 支持给流水补备注、补金额更正（更正留痕进 `audit_log`）。

### FR-05 渠道管理

- 渠道列表：名称、类型、别名、关联条数、历史收益。
- 预置常用渠道（v1 内置种子数据，只读可改）：招商银行、工商银行、建设银行、中国银行、微信支付、支付宝、
  中国移动/联通/电信、京东、天猫、拼多多、美团、饿了么、Muse、Claude、ChatGPT 等。
- 支持自定义渠道。

### FR-06 来源管理

- 来源列表：名称、URL、可信级别、最近抓取状态、关联条目数。
- 一键把某来源的 `unverified` 条目批量送审（批量转「待核实」，不自动升级）。

### FR-07 提醒与到期

- 条目创建时按截止时间自动生成提醒：`T-3` 与 `T-1` 各一条（可在设置里关）。
- 提醒通过主进程通知中枢 `POST /api/notify/event` 推送（§4.11）。
- 提醒页：未处理提醒列表 + 一键「已处理」。
- **幂等**：同一 `deal_id + kind` 的提醒只推一次，`dedup_key` 保证不刷屏。

### FR-08 批量导入与 LLM 抽取草稿

- **粘贴导入**：把微信群/邮件/公众号文案整段粘进来 → 后端按行/条目切成候选草稿 → 人工勾选入库。
- **LLM 抽取**：截图（银行 App 活动页）或长文本 → 走 `llm.json` 中 `apps.wool` 的模型抽取为结构化草稿
  → **草稿态**，人工校对后才转正式条目。
- 导入过程**不自动落正式表**，不写 `verified` 状态。

### FR-09 设置

- 默认提醒提前天数、是否推送到飞书（对应 notify 开关）、金额折算口径（积分兑价）、LLM 抽取开关、
  数据导入导出、schema 版本与数据库维护。

### FR-10 桌面卡片

`system/widgets.py` 新增 `card_wool()`，注册进 `CARD_BUILDERS`。卡片内容（333×333）：

| 区 | 内容 |
|---|---|
| 指标 | 本月收益（元） / 可参与条数 / 3 日内截止 |
| 行 | 最近 3 条「可行动性最高的未参与羊毛」，每行可点开活动页 |
| 状态点 | `ok` 有可薅 / `warn` 有临近截止 / `off` 无数据 |

- 只读：只调 `GET http://127.0.0.1:58029/api/summary` 与 `/api/deals?...`，**不触发**任何扫描或提醒。

### FR-11 通知

投递到主进程 `POST /api/notify/event`，事件契约沿用 `system/notify/hub.py`：

```json
{
  "app": "wool",
  "event": "wool.deal_expiring",
  "level": "info",
  "template": "wool_deal_expiring",
  "data": {"deal_id": 12, "title": "招行首刷立减 50", "days_left": 2, "url": "..."},
  "dedup_key": "wool:expiring:12:2",
  "title": "「招行首刷立减 50」还剩 2 天"
}
```

事件清单：

| 事件 | 级别 | 触发 | dedup_key |
|---|---|---|---|
| `wool.deal_expiring` | info | 条目临近截止 | `wool:expiring:<deal_id>:<days_left>` |
| `wool.deal_verified` | info | 条目核实通过 | `wool:verified:<deal_id>` |
| `wool.ledger_confirmed` | info | 确认到账 | `wool:ledger:<action_id>` |
| `wool.source_failed` | warn | 来源抓取失败（v2 才有） | `wool:srcfail:<source_id>` |

需在 `system/notify/config.py` 的 `events` 里加开关与默认策略，在 `cards.py` 加对应模板。

---

## 5. 信息架构与页面

### 5.1 导航

左侧竖排导航（与 media / events 同构的外壳）：

```
概览 · 羊毛库 · 流水 · 提醒 · 渠道 · 来源 · 设置
```

### 5.2 UI 规格

- **风格**：macOS 风格（复用 `app/password/macos.css` 的副本，**不共用同一文件**，改一处不影响另一处）。
- **主题**：跟随工作台 `--wb-*` / `--wb-win-*` token；本期不强绑 4 套主题，先用中性配色 + 一个强调色。
- **强调色**：`#e8590c`（暖橙，贴合「优惠/收益」语义），徽标与进度条统一使用。
- **徽标语义**：
  - 核实：`ok` 绿 / `unverified` 灰 / `rejected` 红
  - 收益形式：`cash` 金 / `discount` 蓝 / `token` 紫 / `points` 灰
  - 截止：≤1 天 红、≤3 天 橙、其余灰
- **响应式**：≥1200px 双栏（列表 + 详情抽屉）；<1200px 单栏；<768px 卡片式堆叠。
- 所有 CSS/JS 走 `?v=` 版本号（`index.html` 引用 `app.js?v=1`、`style.css?v=1`）。

### 5.3 关键界面

**概览**

```
┌──────────────────────────────────────────────────────────┐
│  羊毛看板                          2026-12  月度收益 ¥ 386 │
├──────────────────────────────────────────────────────────┤
│ ┌────────┐┌────────┐┌────────┐┌────────┐               │
│ │ 已到账  ││ 可参与  ││3日内截止││ 待核实  │  ← 4 指标卡   │
│ │ ¥ 386  ││   7    ││   3    ││   4    │               │
│ └────────┘└────────┘└────────┘└────────┘               │
├──────────────────────────────────────────────────────────┤
│ 即将截止                                              ›   │
│ ▸ 招行 首刷立减 50      还剩 1 天      银行 · 返现       │
│ ▸ Muse 邀请码 +10亿tok  还剩 2 天      AI  · 额度         │
├──────────────────────────────────────────────────────────┤
│ 收益构成  银行 ████████ 62%   电商 ███ 24%   AI ██ 14%  │
└──────────────────────────────────────────────────────────┘
```

**条目详情抽屉**：左栏字段、右栏「证据与备注」，底部固定操作条：
`核实通过` / `标记已参与` / `确认到账 ¥__` / `打开活动页` / `删除`。

---

## 6. 数据模型

### 6.1 文件

- 路径：`data/wool/wool.db`
- SQLite + `journal_mode=WAL`，`foreign_keys=ON`，`busy_timeout=5000`
- 附件：`data/wool/shots/`（截图），文件名 `<deal_id>_<yyyymmddhhmmss>.<ext>`
- 备份：纳入 ops 的 SQLite 在线备份计划（`backups/ops/`）

### 6.2 表结构

```sql
-- 元信息 / schema 版本
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

-- 渠道（银行 / 运营商 / 电商 / AI / 线下）
CREATE TABLE IF NOT EXISTS channel (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  kind       TEXT NOT NULL,                 -- bank/telecom/ecom/ai/local/other
  alias      TEXT DEFAULT '',               -- 如「招行 经典白 尾号8823」
  note       TEXT DEFAULT '',
  builtin    INTEGER NOT NULL DEFAULT 0,    -- 1 = 内置种子渠道
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 信息来源
CREATE TABLE IF NOT EXISTS source (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL,
  url           TEXT DEFAULT '',
  trust         TEXT NOT NULL DEFAULT 'T3', -- T0..T4
  note          TEXT DEFAULT '',
  last_check_at TEXT DEFAULT '',
  last_status   TEXT DEFAULT '',            -- ok/failed/never
  created_at    TEXT NOT NULL
);

-- 羊毛条目（核心表）
CREATE TABLE IF NOT EXISTS deal (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  title           TEXT NOT NULL,
  channel_id      INTEGER REFERENCES channel(id),
  category        TEXT DEFAULT '',          -- 细分标签，如「首刷礼」
  reward_type     TEXT NOT NULL DEFAULT 'cash',
  reward_amount   REAL NOT NULL DEFAULT 0,  -- 一律折算为元
  reward_unit     TEXT DEFAULT '元',
  reward_desc     TEXT DEFAULT '',
  threshold_amount REAL NOT NULL DEFAULT 0, -- 满多少才享（元）
  eligibility     TEXT DEFAULT '',          -- 参与条件描述
  start_at        TEXT DEFAULT '',
  end_at          TEXT DEFAULT '',          -- 截止时间（ISO8601）
  code            TEXT DEFAULT '',          -- 邀请码/优惠码
  code_deadline_at TEXT DEFAULT '',         -- 码自身的有效期（如注册后48h → 绝对时间）
  claim_url       TEXT DEFAULT '',          -- 官方活动页
  evidence_url    TEXT DEFAULT '',          -- 核实用的官方链接
  source_id       INTEGER REFERENCES source(id),
  verify_state    TEXT NOT NULL DEFAULT 'unverified', -- ok/unverified/rejected
  verify_note     TEXT DEFAULT '',
  status          TEXT NOT NULL DEFAULT 'draft',        -- draft/verified/claimed/done/expired/rejected
  priority        REAL NOT NULL DEFAULT 0,  -- 可行动性分（后端算，前端只读）
  tags            TEXT DEFAULT '',          -- 逗号分隔
  note            TEXT DEFAULT '',
  sensitive       INTEGER NOT NULL DEFAULT 0,-- 1 = 含邀请码等半公开凭据
  claimed_at      TEXT DEFAULT '',
  done_at         TEXT DEFAULT '',
  deleted_at      TEXT DEFAULT '',
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

-- 参与流水 / 收益记录
CREATE TABLE IF NOT EXISTS action (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  deal_id    INTEGER NOT NULL REFERENCES deal(id),
  kind       TEXT NOT NULL,                 -- claim/subscribe/pay/redeem/ledger
  amount     REAL NOT NULL DEFAULT 0,
  happened_at TEXT NOT NULL,
  note       TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

-- 到期提醒
CREATE TABLE IF NOT EXISTS reminder (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  deal_id    INTEGER NOT NULL REFERENCES deal(id),
  kind       TEXT NOT NULL,                 -- deadline/expiry/custom
  remind_at  TEXT NOT NULL,
  days_left  INTEGER NOT NULL DEFAULT 0,   -- 快照：推送时的剩余天数
  done       INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

-- 审计留痕（金额更正、状态回退等）
CREATE TABLE IF NOT EXISTS audit_log (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TEXT NOT NULL,
  actor   TEXT NOT NULL DEFAULT 'user',
  action  TEXT NOT NULL,
  target  TEXT DEFAULT '',
  detail  TEXT DEFAULT ''
);
```

### 6.3 索引与全文检索

```sql
CREATE INDEX IF NOT EXISTS idx_deal_status   ON deal(status, deleted_at);
CREATE INDEX IF NOT EXISTS idx_deal_end      ON deal(end_at);
CREATE INDEX IF NOT EXISTS idx_deal_channel  ON deal(channel_id);
CREATE INDEX IF NOT EXISTS idx_deal_priority ON deal(priority DESC);
CREATE INDEX IF NOT EXISTS idx_action_deal   ON action(deal_id);
CREATE INDEX IF NOT EXISTS idx_action_time   ON action(happened_at);
CREATE INDEX IF NOT EXISTS idx_reminder_time ON reminder(remind_at, done);

-- FTS5（中文按二字滑窗切词，沿用 ingest 的做法）
CREATE VIRTUAL TABLE IF NOT EXISTS deal_fts USING fts5(
  title, reward_desc, tags, note,
  content='', tokenize='unicode61'
);
```

`deal_fts` 由后端在条目写入/更新时同步维护（`content=''` 为内容无关索引表，只存 rowid 映射，
避免双写正文；检索命中后回表 `deal` 取行）。

### 6.4 枚举取值与字段校验

| 字段 | 取值域 | 校验 |
|---|---|---|
| `deal.status` | draft / verified / claimed / done / expired / rejected | 非法值 → 400 |
| `deal.verify_state` | ok / unverified / rejected | 非法值 → 400 |
| `deal.reward_type` | cash / discount / credit / points / token / gift | 非法值 → 400 |
| `channel.kind` | bank / telecom / ecom / ai / local / other | 非法值 → 400 |
| `source.trust` | T0 / T1 / T2 / T3 / T4 | 非法值 → 400 |
| `action.kind` | claim / subscribe / pay / redeem / ledger | 非法值 → 400 |
| `reward_amount` | ≥ 0 的有限数 | 负数 / NaN → 400 |
| `start_at` / `end_at` | ISO8601 | `end_at < start_at` → 400 |
| `code_deadline_at` | ISO8601 | 早于 `created_at` → 400 |
| `verify_state=ok` | — | 必须有 `evidence_url` 或 `verify_note`，否则拒收（对齐 events 的准入思路） |

**字段完整率校验**（FR 目标 G2 的可验证口径）：`status=verified` 的条目必须同时具备
`reward_type`、`reward_amount>0 或 reward_desc 非空`、`end_at`、`claim_url`、`channel_id`，否则在详情页标黄提示。

---

## 7. 后端 API

### 7.1 通用约定

- 前缀 `/api/*`，全部返回 JSON；错误统一 `{"ok": false, "error": "..."}`，HTTP 状态码语义化。
- 写操作显式读请求体（HTTP/1.1 keep-alive 下残留字节会污染下一个请求）。
- 时间一律 ISO8601 字符串（本地时区 `+08:00`）；`as_of` 标明数据生成时刻。
- 所有列表接口返回 `{"ok": true, "items": [...], "total": N, "as_of": "..."}`。
- 单条写入返回 `{"ok": true, "id": N}`。

### 7.2 路由表

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 存活探针（含 db 路径、schema 版本、条目计数） |
| GET | `/api/summary?month=YYYY-MM` | 概览统计（KPI、即将截止、收益构成、待核实数） |
| GET | `/api/deals` | 列表：`status/channel/category/reward_type/tag/q/deadline_before/trust/sort/limit/offset` |
| POST | `/api/deals` | 新建（默认 `status=draft`） |
| GET | `/api/deals/<id>` | 详情（含关联渠道/来源/流水/提醒） |
| PATCH | `/api/deals/<id>` | 改字段（字段级白名单） |
| DELETE | `/api/deals/<id>` | 软删 |
| POST | `/api/deals/<id>/verify` | `{verify_state, evidence_url?, verify_note?}` |
| POST | `/api/deals/<id>/claim` | 标记已参与 → 生成 claim 流水 |
| POST | `/api/deals/<id>/confirm` | `{amount, happened_at?, note?}` → 生成 ledger 流水，状态转 done |
| POST | `/api/deals/<id>/restore` | 从软删恢复 |
| GET | `/api/actions?from=&to=&channel_id=` | 流水列表 + 汇总 |
| POST | `/api/actions/<id>` | 补备注 / 更正金额（写 audit_log） |
| GET | `/api/channels` / POST / PATCH / DELETE | 渠道管理 |
| GET | `/api/sources` / POST / PATCH | 来源管理 |
| GET | `/api/reminders` | 提醒列表 |
| POST | `/api/reminders/<id>/done` | 标记已处理 |
| POST | `/api/reminders/scan` | 手动触发一次到期扫描（同步用，异步返回 started） |
| GET | `/api/search?q=` | FTS5 全文检索 |
| POST | `/api/import/draft` | 粘贴文本 → 候选草稿（不入正式表） |
| POST | `/api/extract/draft` | 截图/文本 → LLM 抽取草稿（不入正式表） |
| POST | `/api/drafts/<id>/promote` | 草稿转正式条目（人工确认动作） |
| GET | `/api/export` | 导出 JSON（`sensitive` 字段默认脱敏） |
| POST | `/api/import/backup` | 导入 JSON 备份 |

### 7.3 响应包示例

```json
{
  "ok": true,
  "as_of": "2026-12-13T20:11:04+08:00",
  "items": [
    {
      "id": 12,
      "title": "招行 经典白 首刷立减 50",
      "channel": {"id": 3, "name": "招商银行信用卡", "kind": "bank"},
      "reward_type": "cash",
      "reward_amount": 50.0,
      "reward_desc": "首刷满 1000 减 50",
      "threshold_amount": 1000.0,
      "end_at": "2026-12-14T23:59:59+08:00",
      "deadline_in_days": 1,
      "deadline_label": "还剩 1 天",
      "verify_state": "ok",
      "status": "verified",
      "priority": 82.4,
      "tags": "首刷,返现",
      "claim_url": "https://..."
    }
  ],
  "total": 1
}
```

---

## 8. 技术方案

### 8.1 目录结构

```
gongzuotai/
├── app/
│   ├── apps.json                     # 追加 wool 条目（唯一事实源）
│   └── wool/                         # 前端（Vue 3 本地 vendor）
│       ├── index.html
│       ├── app.js                    # 业务逻辑
│       ├── style.css                 # 页面样式
│       ├── macos.css                 # 外壳样式（从 app/password/macos.css 拷副本）
│       └── vendor/vue.global.prod.js # 从 app/password/vendor 拷，不引 CDN
├── system/
│   └── wool/
│       ├── server.py                 # 路由 + 静态托管 + 启停
│       ├── db.py                     # SQLite 连接 / 建表 / 迁移 / WAL
│       ├── deals.py                  # 条目读写 + 状态机
│       ├── scoring.py                # 可行动性打分（唯一口径）
│       ├── summarize.py              # 概览聚合（唯一口径）
│       ├── importer.py               # 粘贴导入解析
│       ├── extractor.py              # LLM 抽取（草稿）
│       ├── reminders.py              # 到期扫描 + 通知投递
│       └── channels.py               # 渠道/来源种子与 CRUD
└── data/
    └── wool/
        ├── wool.db                   # SQLite（WAL）
        └── shots/                    # 截图附件
```

### 8.2 架构图

```
┌─ 桌面壳（主进程 :58990）──────────────────────────────┐
│  鉴权网关 → /api/apps → 卡片聚合 widgets.py(card_wool) │
│                    ↓ 只读 HTTP                        │
│  /api/m/wool（v2 预留，只读代理）                      │
└────────────────────────────────────────────────────────┘
                        │ localhost HTTP
┌───────────────────────▼──────────────────────────────┐
│  wool :58029（纯标准库 http.server）                  │
│  ┌──────────┬──────────┬───────────┬──────────────┐  │
│  │ server.py│ deals.py │scoring.py │ reminders.py │  │
│  │ 路由     │ 状态机   │ 打分口径  │ 到期+通知    │  │
│  └────┬─────┴────┬─────┴─────┬─────┴──────┬───────┘  │
│       │          │           │            │          │
│       └──────────┴───────────┴────────────┘          │
│                       │ 写                          │
│              data/wool/wool.db (WAL)                 │
│                       │ 只读                          │
│              ┌────────▼─────────┐                    │
│              │ system/widgets.py│ 桌面卡片           │
│              └──────────────────┘                    │
└──────────────────────────────────────────────────────┘
          │ 投递事件（异步）
          ▼
   主进程 /api/notify/event → 通知中枢 → 飞书卡片
```

### 8.3 可行动性打分（唯一口径，后端算）

沿用 ingest 的五因子权重风格，权重与理由一并写死，避免前后端口径漂移：

| 因子 | 权重 | 计算 |
|---|---|---|
| 收益 | 0.35 | `min(50, reward_amount)` 线性映射到 0–100；`reward_amount=0` 时取 `reward_desc` 里的手动标定值，无则 0 |
| 临近度 | 0.20 | 剩余天数越少分越高：≤1 天 100，≤3 天 80，≤7 天 60，≤30 天 40，更远 20，已过期 0 |
| 门槛 | 0.20 | 无门槛 100；`threshold_amount ≤ 100` 80；≤500 60；≤2000 40；更高 20 |
| 确定性 | 0.15 | `verify_state=ok` 100 / `unverified` 40 / `rejected` 0，再乘来源系数（T0 1.0 / T1 0.9 / T2 0.75 / T3 0.55 / T4 0.35） |
| 新近度 | 0.10 | 7 天内新建 100，30 天内 60，更久 30 |

`priority = Σ(因子分 × 权重)`，保留 1 位小数，写回 `deal.priority`（列表直接排序，不在前端算）。

**过期条目 `priority` 置 0**，不参与「可参与」统计。

### 8.4 接入工作台的具体改动清单

| # | 文件 | 改动 |
|---|---|---|
| 1 | `app/apps.json` | `apps[]` 追加 `wool` 条目（`id/name/description/icon/color/workdir/command/venv/port/open_url/health_url/enabled/autostart/icon_id/_note`） |
| 2 | `system/wool/server.py` | 新建：`BaseHTTPRequestHandler` + `ThreadingHTTPServer`，**`allow_reuse_address = False`**，静态托管 `app/wool/` |
| 3 | `app/wool/*` | 新建前端 |
| 4 | `system/widgets.py` | 新增 `card_wool()`，注册进 `CARD_BUILDERS` |
| 5 | `system/notify/config.py` | `events` 增加 §4.11 的四个事件开关 |
| 6 | `system/notify/cards.py` | 增加 `wool_deal_expiring` / `wool_deal_verified` / `wool_ledger_confirmed` 模板 |
| 7 | `system/setting/setting_api.py` | `APP_LABELS` 增加 `"wool": "羊毛看板"`；`APP_DIRECT_READ` 增加 `"wool"` |
| 8 | `data/setting/llm.json` | `apps` 增加 `wool`（文本抽取）与 `wool_vision`（截图抽取），未配置前抽取功能降级为不可用 |
| 9 | `system/datahub/catalog.json` | 增加 `wool.summary` 指标（`source: wool`，`endpoint: http://127.0.0.1:58029/api/summary`） |
| 10 | `README.md` / `docs/工作台技术架构.md` | 应用地图与技术架构章节同步补 `wool` |

`apps.json` 条目草案：

```json
{
  "id": "wool",
  "name": "羊毛看板",
  "description": "个人薅羊毛情报台账：银行信用卡、运营商、电商、AI 订阅的限时优惠统一收口，标收益/门槛/截止/可信度，跟踪参与与到账流水，月度收益可核算。只记录与提醒，不代注册、不代绑卡、不代下单付款。",
  "icon": "🧶",
  "color": "#e8590c",
  "workdir": "<REPO>/system/wool",
  "command": "python server.py",
  "venv": "",
  "port": 58029,
  "open_url": "http://127.0.0.1:58029",
  "health_url": "http://127.0.0.1:58029/api/health",
  "enabled": true,
  "autostart": true,
  "_note": "2026-12-13 新增（docs/wool_羊毛看板设计开发文档.md v1.0）。纯标准库 http.server（零第三方依赖），数据 data/wool/wool.db（SQLite WAL）。只做记录与提醒：不合规红线见文档 §1.4——不代注册/不代绑卡/不代下单付款/不存卡号与验证码；群聊转述条目默认 unverified，必须官方链接核实才升级。Muse 接入本期只建模不实现（见文档 §9）。"
}
```

### 8.5 LLM 接入点

- 场景：从**截图**（银行 App 活动页、群聊截图）与**长文案**中抽取结构化草稿。
- 配置：`data/setting/llm.json` 的 `apps.wool` = `{provider, model, fallback?}`；不硬编码 Key、不读环境变量。
- **调用范式照抄 todo / gongkao**（`system/todo/todo_api.py` 的 `_ai_target()` + `_chat()`）：
  1. 读 `llm.json` → `apps.wool` → `provider` / `model`；缺 `provider` 时回落 `cfg.default_provider`；
  2. 取 `providers[provider]` 的 `base_url` + `api_key`，**校验齐备再调用**（缺 Key 直接报「未配置可用渠道」）；
  3. POST `base_url.rstrip('/') + '/chat/completions'`，OpenAI 兼容 messages 格式；
  4. **请求头必须带 User-Agent**——部分渠道挂在 Cloudflare 后面，默认 urllib UA 会被拦成 403
     （见 `system/setting/setting_api.py` 的 `_llm_headers()` 注释）；
  5. 响应后调 `system/setting/llm_usage.record_resp(app='wool', provider, model, data, t0)` 记用量
     （`llm_usage.py` 是全工作台用量的唯一事实源）；
  6. `apps.wool.fallback` 里的渠道按顺序重试，全部失败才报错。
- ⚠️ **不要 import `llm_client`**：架构文档里提到的 `llm_client.chat_chain()` 是
  `system/finacal/backend/llm_client.py`（finacal 自带 venv 的内部模块），跨应用 import 会踩到
  依赖与路径问题；wool 自己写一个薄封装即可（与 README §4 铁律 6「副本不共享」同一类坑）。
- 文本抽取与截图抽取用**两个模型槽位**：`apps.wool`（文本模型）与 `apps.wool_vision`（视觉模型，
  走 chat/completions 的图文数组 content，写法见 `setting_api._vision_identify()`）。
- 输出 schema 固定为草稿 JSON：`{title, channel_hint, reward_type, reward_amount, reward_unit, threshold_amount, eligibility, end_at, claim_url, tags, confidence}`。
- 抽取结果**一律落 `status=draft`、`verify_state=unverified`**，前端显示「待确认草稿」，人工点「转正式条目」才写 `deal` 表。
- 依赖缺失（无 `apps.wool` 配置 / 模型不可用）→ 功能降级为不可用并给出提示，**不静默失败**。

### 8.6 调度接入

- 到期扫描与周报走主进程 **Scheduler（:58024）**，不自己起常驻线程：
  - `POST /api/jobs` 建 cron 任务 `wool.expire_scan`（每天 09:05）→ 调 `POST /api/reminders/scan`
  - `POST /api/jobs` 建 cron 任务 `wool.weekly_digest`（每周一 09:10）→ 推送上周收益摘要
- wool 侧只提供接口，扫描动作幂等：已推过的 `reminder` 不重复推。

### 8.7 移动端（v2 预留）

- 主进程的 `MOBILE_ALLOW = ("/m/", "/api/m/", "/static/mobile/")` 已经放行 `/api/m/` 前缀，
  **不需要改白名单**；需要做的是在 `server.py` 里新增 `/api/m/wool` 代理路由（按 `/api/m/*` 现成范式写，
  参照 tvremote 的白名单式转发：接口白名单写死，不做任意 URL 代理）。
- 手机端只暴露读接口（`summary` / `deals` / `actions`），写操作转发到 :58029。
- 一期不做，先在 `server.py` 留 TODO 注释标明白名单位置。

---

## 9. Muse 接入规划（本期只记录，不实现）

> 状态：**记录在案，暂不做**。本期只把数据结构和接口留口做出来，代码不写 Muse 专用逻辑。

### 9.1 背景

Muse 是 Meta 推出的个人 AI 代理（muse.ai），2026-09-08 在美国/加拿大上线，随后日本（10-23）、
新加坡（10-27）、墨西哥（11-05）、澳大利亚（11-17）、英国（11-23）、欧盟（12-07）、台湾（12-10）相继开放
（[远見雜誌](https://www.gvm.com.tw/article/133924)、[クラウドナビ](https://cldnavi.com/zh/blog/muse-japan-launch-2026)）。

它自带一套典型的「邀请码羊毛」机制：

| 机制 | 规则 |
|---|---|
| 兑换入口 | 注册后 **48 小时内**，网页版 `设置 → 通用 → 兑换邀请码`；移动端 `设置 → 使用介绍码` |
| 奖励 | 兑换方与邀请方**各得 10 亿 Muse token**（附加额度，叠在每周基础额度之上） |
| 次数上限 | 单个邀请码兑换次数有限（社区口径约 20–30 次，以页面实时显示为准） |
| 地区限制 | 仅已开放地区可用，邀请码**不能**绕过地区门槛 |
| 失败原因 | 码已用完 / 超 48 小时 / 地区未开放 / 输错（0 与 O、1 与 I） |

（[Muse AI Code 官方码池说明](https://museaicode.cc/zh-CN)、[4qin 实测](https://www.4qin.com/p/muse-ai-invite-code-3udile)）

### 9.2 为什么值得接

它天然是「羊毛看板」的一个标准类目：**额度型（`reward_type=token`）限时羊毛**，且有明确的
时间窗口（48h）与明确的凭证（6 位码），跟现有 `deal` 模型高度契合，不需要为它另开一套表。

### 9.3 在羊毛看板里的建模（本期即定稿）

| deal 字段 | Muse 的取值 |
|---|---|
| `title` | `Muse 邀请码兑换 +10 亿 token` |
| `channel_id` | 内置渠道 `Muse`（`kind=ai`） |
| `reward_type` | `token` |
| `reward_amount` | `0`（token 不折算为元）；`reward_desc` = 「10 亿 Muse token」 |
| `reward_unit` | `token` |
| `code` | 6 位邀请码 |
| `code_deadline_at` | **绝对时间**：注册成功时刻 + 48h（相对窗口必须先换算成绝对时间再落库） |
| `claim_url` | `https://muse.ai/join` 或官方兑换入口说明 |
| `source_id` | 码来源站（museaicode.cc / monk.party / labangram 等） |
| `verify_state` | `unverified`（社区码池未经官方核实） |
| `sensitive` | `1`（邀请码是半公开凭据） |

### 9.4 两条候选路线

**路线 A：只读采集公开码池（推荐，风险最低）**

- 定期只读拉取公开码池页面，把可用的码整理成「待领取」条目。
- 标注：来源站、可信级别（默认 T3/T4）、剩余次数（若页面给出）、新鲜度。
- **不代替用户注册、不代替兑换**；用户自己复制码 → 自己注册 → 自己粘贴。
- 实现上可复用 `ingest` 的连接器与去重管线（`raw_id` + SimHash），避免另造抓取栈。

**路线 B：半自动兑换（后评估，先不做）**

- 复用 media 的 Chrome 9222 CDP profile 做「填码」动作，人工点确认。
- **明确不做**：批量注册、批量兑换、养号、IP 池轮换、验证码识别。
- 风险：违反 Muse 服务条款与 Meta 账号政策，可能导致账号风控/封禁；且中国大陆不在开放地区，
  用非本地网络环境注册本身存在条款风险（社区经验，非官方口径）。
- 结论：**除非用户明确要求并自行承担风险，否则不做**；优先级排在路线 A 之后。

### 9.5 本期要做的留口（就这些）

1. `deal` 表预留 `code`、`code_deadline_at`、`sensitive`、`reward_unit`（已在 §6.2 定稿）。
2. `channel` 种子数据内置 `Muse`（`kind=ai`）。
3. `source` 模型支持登记外部码池站（`trust=T3/T4`）。
4. `reward_type` 枚举含 `token`；`reward_amount=0` 时用 `reward_desc` 描述价值（已在 §3.5 定稿）。
5. **不写**任何 Muse 专用代码；不新增 Muse 专用依赖。

### 9.6 红线（Muse 专项）

| 不做 | 原因 |
|---|---|
| 批量注册 Muse 账号 | 违反 ToS + Meta 账号政策 |
| 识别/绕过年龄验证、风控 | 同上 |
| 售卖/公开传播邀请码 | 破坏他人权益，且邀请码是半公开凭据 |
| 用他人账号代兑换 | 账号安全风险 |

### 9.7 何时启动

触发条件（三者任一）：用户明确提出要做 / 有可用的 Muse 官方 API 或 RSSHub 式数据源 /
用户自己已在做多账号体系需要本地台账。届时先补一份路线 A 的实现细节，再动代码。

---

## 10. 工程约束（会踩死人的）

1. **端口**：58029 已核不在 Windows 保留段（`netsh int ipv4 show excludedportrange protocol=tcp` 实测仅 5357、
   50000–50059）；服务必须设 `allow_reuse_address = False`，否则会静默劫持已占端口而不报错。
2. **本机请求绕代理**：卡片与探针用空 `ProxyHandler` 的 opener；shell 里 `curl --noproxy '*'`。
3. **改后端必重启**：`python tools/restart_app.py wool`；重启后该端口 `LISTENING` 必须只有 1 条。
4. **前端缓存**：改 `app/wool/*` 的 CSS/JS 必须 bump `index.html` 的 `?v=`。
5. **Vue 本地化**：`vendor/vue.global.prod.js` 从 `app/password/vendor/` 拷一份，**不引 CDN**；
   UI Kit 是三份独立副本，本应用**不引入** finacal/gongkao/media 的 ui-kit.js（避免副本漂移）。
6. **DOM 污染**：预览/审查不要把 `data-page-node-id` 写回源文件，否则 Vue 抛
   `Unexpected identifier 'data'`（接口全 200 但白屏）。
7. **数据没有就写「暂无数据」/「—」，绝不编**（README §4 铁律 8）。概览里所有统计一律走 `/api/summary`。
8. **备份**：新库纳入 ops 的 SQLite 在线备份（`sqlite3.backup()` + `integrity_check` + manifest）。
9. **只读卡**：`card_wool()` 只 GET，不触发扫描/提醒/推送。

---

## 11. 里程碑与验收

### 11.1 里程碑

| 阶段 | 内容 | 产出 |
|---|---|---|
| **M0 骨架** | `system/wool/` + `app/wool/` 最小可跑；`apps.json` 注册；端口单实例；health 探针 200 | 应用能在 Dock 打开 |
| **M1 领域** | 建表 + 渠道/来源/条目 CRUD + 状态机 + 打分 + 列表/详情/筛选 | 能手工管理条目 |
| **M2 收益** | 流水（参与/到账）+ 概览统计 + 月度收益核算 | 收益能算清 |
| **M3 提醒** | 到期扫描 + 通知中枢对接 + 提醒页 + Scheduler cron | 截止不漏 |
| **M4 导入** | 粘贴导入 + LLM 抽取草稿 + 草稿转正式 | 批量入库不手打 |
| **M5 外围** | 桌面卡片 + DataHub 指标 + README/架构文档同步 | 一屏可见 |
| **M6（v2，不在本期）** | 自动采集接入 ingest + 路线 A 的 Muse 码池只读采集 | 自动收口 |

### 11.2 验收要点（逐项）

| # | 验收项 | 口径 |
|---|---|---|
| A1 | 应用可启动 | `tools/restart_app.py wool` 后 `GET /api/health` 返回 `ok:true`，端口 `LISTENING` 仅 1 条 |
| A2 | 注册正确 | `/api/apps` 含 `wool` 且 `running:true`；Dock 出现「羊毛看板」 |
| A3 | 领域闭环 | 手工建条目 → 核实 `ok` → 标记已参与 → 确认到账 50 元 → 概览本月收益显示 50 |
| A4 | 打分在后端 | `/api/deals` 返回的 `priority` 与 `scoring.py` 口径一致；前端 JS 中**无**统计/日期比较逻辑 |
| A5 | 倒计时在后端 | `/api/deals` 返回 `deadline_in_days`/`deadline_label`；前端只渲染 |
| A6 | 核实门槛 | 无 `evidence_url` 且无 `verify_note` 时置 `ok` 被拒（400） |
| A7 | 未核实不入 KPI | `verify_state=unverified` 的条目不计入概览收益与「可参与」数 |
| A8 | 提醒幂等 | 同一 `deal_id + days_left` 只推一次；`dedup_key` 去重生效 |
| A9 | 软删可恢复 | 删除后 `/api/deals` 默认不返回，`POST /api/deals/<id>/restore` 后回来 |
| A10 | 敏感字段 | 库内无卡号/身份证/密码/验证码字段；`export` 默认脱敏 `code` |
| A11 | 卡片只读 | `card_wool()` 不改变任何业务状态；子应用未启动时卡片显示「未运行」而非报错 |
| A12 | 截图验收 | `node tools/_shot_page.js http://127.0.0.1:58029/ out.png` 出图正常，布局不错位 |
| A13 | 通知链路 | 到期事件能经通知中枢到达飞书（可在 `notify` 日志看到 `wool.deal_expiring`） |
| A14 | 备份 | ops 备份能包含 `data/wool/wool.db`，manifest 行数与 `integrity_check` 通过 |

---

## 12. 风险登记

| 风险 | 影响 | 应对 |
|---|---|---|
| 银行活动规则变动快，条目过期 | 薅不到、误导 | 到期自动置 `expired`；核实状态强制；每月复盘清理 |
| 群聊转述信息不实 | 潜在钓鱼/诈骗 | T4 强制 unverified + 必须官方核实；详情页常驻「自己点开官方链接」提示 |
| 收益口径混乱（积分/token 折算） | 月度数字对不上 | 统一折算为元 + 保留原始单位；不确定记 0 并写说明，不猜 |
| 误点钓鱼链接 | 账号/资金风险 | 只展示官方链接字段；`claim_url` 落库前校验域名白名单提示 |
| 卡片拉慢首屏 | 桌面变卡 | 卡片只 2 个接口、`_local_gate` 0.25s 快速失败、只读不触发业务 |
| 端口冲突 | 启动失败 | 58029 已核；`allow_reuse_address=False`；注册前再查一次排除段 |
| 与 todo/finacal 职能重叠 | 用户困惑 | 边界写入 §2.3：wool 只记羊毛收益，不记投资、不写 todo（一期） |
| Muse 接入越界 | 账号风险 | §9.6 红线；本期不实现；路线 A 优先 |

---

## 13. 待确认事项（评审时讨论）

| # | 议题 | 选项 | 建议 |
|---|---|---|---|
| Q1 | 应用 id | `wool` / `yangmao` / `dealboard` | `wool`（短、ASCII 安全） |
| Q2 | 端口 | 58029 / 其他 | 58029（已核可用） |
| Q3 | 一期是否要自动抓取 | 纯人工+导入 / 接 ingest 自动采集 | 一期纯人工 + 导入；自动采集放 v2 |
| Q4 | 是否区分「预期收益」与「实际到账」 | 区分 / 只记实际 | 区分：`deal.reward_amount` = 预期，`action.amount` = 实际 |
| Q5 | 银行渠道要不要做 App 截图 OCR | 做 / 只做文本粘贴 | 一期文本粘贴 + 截图 OCR 走 M4 的 LLM 抽取 |
| Q6 | 是否允许「一键加入 todo」 | 允许 / 不做 | v2 再做，一期只给 todo 应用内链接 |
| Q7 | Muse 路线 | A 只读码池 / B 半自动兑换 / 不做 | 先不做，等触发条件（§9.7） |
| Q8 | 桌面卡片是否显示金额 | 显示 / 只显示条数 | 显示金额（用户要的是「薅了多少」），但无数据时显示「—」 |

---

## 14. 邮件采集通道（v1.1 新增 · 已实现）

> 本节是 v1.1 补写的：用户提出「邮箱里有相关信息」，于是把「从邮箱自动收羊毛」
> 做成一条正式通道。结论与实现都在下面，Muse 的关系见 §9（本期仍不做）。

### 14.1 目标与边界

**目标**：把「银行/平台发的优惠邮件」自动收进看板，抽取成**待确认草稿**，人工点头才成条目。

**边界**（比 §1.4 更严，落到通道上）：

| 约束 | 实现方式 |
|---|---|
| 只读，不改邮箱状态 | IMAP 走 `SELECT ... readonly=True`（EXAMINE）+ `BODY.PEEK[]`，**不落 `\Seen`**；不建标签、不移动、不删邮件 |
| 凭据不进看板库 | wool 库无任何密码字段；运行时到账号应用（:58003，sqlcipher 加密）只读取一次，明文只在内存 |
| 抽取只作草稿 | 抽取产物落 `draft` 表，`verify_state=unverified`，人工点「确认入库」才写 `deal` |
| 不编数据 | 规则解析抽不到的字段留空；LLM 抽取要求「不确定就留空」，截止时间由本地规则换算 |

### 14.2 官方接口调研结论（2026-12-13 查证）

**Gmail 没有官方 CLI。** Google 官方只给两条程序化访问路径：

| 路径 | 官方文档 | 要点 |
|---|---|---|
| **Gmail API**（REST） | [快速入门](https://developers.google.com/workspace/gmail/api/quickstart/python) · [授权范围](https://developers.google.com/gmail/api/auth/scopes) · [users.messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list) | `gmail.readonly` 属**受限范围**；`messages.list` 的 `q` 参数支持 Gmail 搜索语法，但**在 `gmail.metadata` 范围下不可用** |
| **IMAP/SMTP** | [将 Gmail 添加到其他邮件客户端](https://support.google.com/mail/answer/7126229) | `imap.gmail.com:993` SSL/TLS；**Gmail 不再支持普通密码**，必须用 16 位应用专用密码（需先开两步验证）；IMAP 对所有账号默认开启 |

**两条路都要用户本人在浏览器里授权一次**，没有免密方案。

**长期采集的两个官方坑**（来自 [OAuth 2.0 文档 · Refresh token expiration](https://developers.google.com/identity/protocols/oauth2)）：

- 同意屏发布状态为「测试中」且用户类型为「外部」时，**refresh token 7 天过期**（除非只申请 `userinfo.*`/`openid`）。
  → 要长期免登录，发布状态要改成「生产」（本机自用不需要公开审核）。
- refresh token 还会在这些情况失效：用户改密码、用户撤销授权、连续 6 个月未使用、
  同一账号同一客户端超过 100 个有效 refresh token。
  → 采集器遇到 `invalid_grant` 必须提示重新授权，不能静默失败。

### 14.3 通道一：IMAP（应用专用密码）—— 已跑通

| 项 | 取值 |
|---|---|
| 服务器 | `imap.gmail.com:993`，SSL/TLS |
| 用户名 | 完整 Gmail 地址 |
| 密码 | **16 位应用专用密码**（`myaccount.google.com/apppasswords` 生成，只显示一次） |
| 打开方式 | `select("INBOX", readonly=True)` → EXAMINE，只读 |
| 取正文 | `UID FETCH (BODY.PEEK[])`，大附件邮件（>1.5MB）只取 `(BODY.PEEK[HEADER])` |

**取信策略**（踩过的坑都在这）：

1. 一次 `UID SEARCH` 拿全部 UID，再一次 `UID FETCH (RFC822.SIZE)` 拿所有大小 —— 极轻量。
2. 正文按 8 封一批取；**先取 size 再决定要不要正文**，否则一封带大附件的营销邮件能把连接拖断
   （首版实测 `socket error: EOF`）。
3. 连接断了自动重连一次，剩余批次继续；单封失败不影响整轮。
4. 增量游标：UID 在邮箱内单调递增，记在 `data/wool/mail_state.json`，下次只取 `UID <last+1>:*`。

### 14.4 通道二：Gmail API（OAuth）—— 代码就绪，等凭据

| 项 | 取值 |
|---|---|
| 范围 | `https://www.googleapis.com/auth/gmail.readonly`（只读，最小范围） |
| 凭据 | `data/wool/credentials.json`（Google Cloud Console → 启用 Gmail API → **桌面应用**客户端） |
| 令牌 | `data/wool/token.json`（`run_local_server(port=0)` 弹浏览器授权，自动带 refresh token） |
| 查询 | `users.messages.list(userId="me", q=…)`，`q` 用 Gmail 搜索语法 |
| 搜索能力 | `q` 支持 `from:` `newer_than:Nd` `OR` `{}` —— 比 IMAP 强，适合「只拉某几家银行的邮件」 |

**用户需完成的 5 步**（约 15 分钟，只需做一次）：

1. Google Cloud Console 建项目
2. 启用 **Gmail API**
3. 「Google Auth 平台 → 品牌塑造」配同意屏（受众：个人自用选「内部」）
4. 「客户端 → 创建客户端 → 桌面应用」→ 下载 JSON
5. 存成 `data/wool/credentials.json`，然后跑 `python tools/wool_gmail_auth.py`

**两个通道的关系**：抽取、清洗、去重、落草稿的链路完全共用，只有「怎么把邮件取回来」不同。
所以 IMAP 现在就能用，Gmail API 通了只是把取信换成更精准的 `q` 过滤，不影响下游。

### 14.5 凭据边界（为什么要绕一圈账号应用）

工作台已有**账号管理**应用（:58003，`data/accounts.db` sqlcipher 加密，密钥在 `data/.dbkey`）。
羊毛看板**不另建密码存储**，而是：

```
wool.accounts.get_credential("gmail")
    → GET http://127.0.0.1:58003/api/accounts     （只读、只取一条）
    → {"username": "...", "password": "..."}       （只在内存里过一遍）
```

- wool 自己的库（`data/wool/wool.db`）里**没有任何密码字段**，只有 `source.name` 之类的引用；
- 账号应用没起 → 明确报错「账号应用不可用」，不静默降级；
- 写回密钥用 `tools/accounts_set_secret.py`（密钥从环境变量读，不进命令行历史；更新前把旧密码
  备份进该条目的 `note`，仍在加密库内，可回滚）。

### 14.6 抽取：规则优先，LLM 兜底

```
邮件正文 ──┬─► 规则解析（认得固定版式）──► 草稿
           └─► LLM 抽取（llm.json 的 apps.wool）──► 草稿
```

**规则解析**针对的是用户邮箱里那份「每日羊毛汇总」邮件，版式固定：

```
一、API 额度（大模型调用类）
==================================================
packet.ai Token Factory 全场免费（限时，只剩几天）
- 能领什么：平台上全部模型 token 免费（输入+输出都 $0）…
- 条件：免卡；注册需邮箱或 Google 账号 + 一次手机短信验证…
- 截止：2026-12-16 起开始按 token 收费（官方文档：…）
- 步骤：
1. 打开 https://dash.packet.ai 注册（邮箱或 Google）。
2. 按提示输入手机号，填短信验证码激活 Token Factory。
- 官方链接：https://packet.ai/token-factory-free
- 参考来源：packet.ai 官方活动页与官方文档（2026-12-09 本次复核）。
```

- **条目起点判定靠「下一行是不是字段行」**：字段都是单行长文本，标题后紧跟 `- 能领什么：…`；
  靠这条规则区分「条目标题」与「字段续行」（首版按「上一行是不是空行」判，导致标题被当成
  续行吞掉，51 条只切出 0 条 —— 已修）。
- 「已结束 / 已排除」整段跳过，那是不该再花时间的条目。
- 切出的每条映射到 `deal` 字段：标题 / `reward_desc`（能领什么）/ `eligibility`（条件）/
  `end_at`（截止，由本地规则换算成绝对时间）/ `claim_url`（官方链接）/ `note`（步骤 + 参考来源）。

**LLM 兜底**给版式认不出来的邮件。要点：

- 只产出**草稿**；要求模型「不确定就留空，不要编金额和截止日期」；
- 模型给 `deadline_text`（截止**原话**），由本地 `_parse_end_at()` 换算成绝对时间 —— 模型不碰日期换算，
  避免它自己猜一个日期；
- 输出 schema 固定，解析时容忍 ```json 包裹与前后废话；
- 走 `llm.json` 的 `apps.wool`（文本）与 `apps.wool_vision`（截图 OCR），**不硬编码 Key**。

### 14.7 增量与回补

- 增量游标在 `data/wool/mail_state.json`（按源分别记）。
- **首次运行自动回补**：库里没有 `mail_hit` 记录时，从 0 号 UID 全量扫一遍（`since_uid=0`），
  之后每天只取新的。开关 `config.backfill_first_run`。
- 已抽过的邮件不重复抽（`mail_hit` → `draft` 关联）。
- 改了抽取规则想重抽：`python tools/wool_reset_drafts.py --all`（只清草稿与游标，不动 `deal`）。

### 14.8 本机邮箱实测（2026-12-13）

扫了近 400 天的 400 封邮件头部，结论：

| 发现 | 说明 |
|---|---|
| **没有银行邮件** | 这个邮箱（`<EMAIL>`）是技术/求职向的：linkedin 82、pcmag 66、academia 24、medium 18、ziprecruiter 18… |
| **每日「羊毛汇总」是主力源** | `<EMAIL>` 每天一封，内含 **46～52 条**可领免费额度清单（含步骤、链接、截止时间）—— 结构规整，规则解析能全切 |
| `topcashback.com` 15 封 | 返现站促销（"Up to 120% Cash Back"、"$40 Bonus"、"Best Buy 15% Cash Back"）—— 属营销邮件，价值中等 |
| `selfridges.com` 15 封 | 英国百货打折（"up to 40% off"）—— 同上 |

> **银行羊毛大概率在另一个邮箱**（QQ 邮箱 / 招行 App 邮件 / 另一张卡）。通道是通用的：
> 在账号库里再登记一个邮箱条目，或往 `config.senders` 里加发件人即可，不必改代码。

### 14.9 采集配置与工具脚本

配置 `data/wool/config.json`：

```json
{
  "source": "imap",
  "days": 30,
  "limit": 30,
  "senders": ["<EMAIL>", "topcashback.com", "selfridges.com"],
  "keywords": ["羊毛汇总", "Cash Back", "% off", "优惠", "返现", "立减", "免费额度"],
  "prefer_llm": false,
  "backfill_first_run": true
}
```

| 脚本 | 用途 |
|---|---|
| `tools/wool_mail_probe.py` | 只读扫邮箱：发件人域名分布 + 疑似羊毛命中清单（校准筛选口径） |
| `tools/wool_mail_dump.py` | 把某封邮件正文导出成 txt（看清版式，设计解析规则用） |
| `tools/wool_probe_parser.py` | 在导出的正文上单跑规则解析器，看切出几条、切得对不对 |
| `tools/wool_gmail_auth.py` | Gmail API 一次性 OAuth 授权（`--check` 只看状态） |
| `tools/wool_reset_drafts.py` | 清草稿 + 重置游标（改了抽取规则重抽） |
| `tools/accounts_set_secret.py` | 把密钥写回账号库（从环境变量读，不落命令行） |
| `tools/probe_gmail_imap.py` | 探测账号库里的邮箱凭据能否直接登录（不打印密码） |

### 14.10 通道级红线

| 不做 | 原因 |
|---|---|
| 不标记已读、不加标签、不移动/删除邮件 | 采集是只读的，不碰用户邮箱状态 |
| 不代注册、不代收验证码、不代过风控 | 同 §1.4； Muse 尤其敏感（§9.6） |
| 不把凭据写进 wool 库或日志 | 凭据只在账号库的加密保险库里 |
| 不把邮件正文整封存进 `deal` | 只存抽取后的结构化字段；正文留在 `mail_hit.body` 供人工核对 |
| 不自动把草稿转正式条目 | 必须人工点「确认入库」（§3.3 三态铁律） |

---

### 14.11 粘贴通道（v1.2 新增 · 已实现）

### 为什么要有这个口子

邮件通道能覆盖电商与 AI 订阅，但**银行信用卡、运营商的优惠大多只出现在 App 里**，没有邮件可采。
实测也印证了这一点：注册用的那个邮箱近 400 天 400 封邮件里**一封银行邮件都没有**，
主力源是每日「羊毛汇总」简报（技术向 / AI 订阅向）。只靠邮件，最该抓的一类反而漏了。

所以补一个**手动粘贴入口**：从银行 App、微信群、短信里复制一段活动描述粘进来，
拆成「标题 / 能领什么 / 条件 / 截止 / 官方链接」，仍然要人工点「确认入库」才成条目。

### 入口

草稿箱页右上角「＋ 粘贴解析」→ 弹窗粘贴文本 → 两个按钮：

| 按钮 | 走哪条路 | 什么时候用 |
|---|---|---|
| 规则解析 | `paste._rule()`，纯本地正则，瞬时、零花费 | 单个活动、促销句式规整（银行 App 弹窗、短信） |
| 用模型解析 | `paste._llm()`，走 `llm.json` 的 `apps.wool` | 一段文字里混了好几个活动，或规则认不出 |

接口：`POST /api/drafts/paste`，body `{"text": "...", "mode": "rule|llm|auto"}`，
返回 `{"ok":true,"mode":"rule","count":1,"ids":[318],"items":[...]}`。

### 规则解析认哪些句式

| 句式 | 解析结果 |
|---|---|
| `满500元减50元` | 收益 50 CNY，门槛 500（**门槛不当收益**，见下） |
| `返20元` / `送30元` / `立减40` | 收益按该数字，币种 CNY |
| `8折` | 收益 8，单位「折」，收益形式 discount |
| `20% off` | 收益 20，单位「%」，收益形式 discount |
| `2026年12月31日到期` | 截止 2026-12-31（本地时区） |
| `2026年1月31日 24:00 到期` | 截止 2026-02-01（「24:00」＝当天结束，折成次日 00:00） |
| `https://cmbchina.com/xxx` | 官方链接；域名还能反推渠道类型（bank / ecom / telecom） |

三条硬规矩（与邮件通道一致，§1.4）：

1. **「满X减Y」里 X 是门槛、Y 才是到手金额** —— 顺序不能反，否则门槛会被记成收益。
2. **金额只记原币/原单位，不折算汇率**；token / % / 折 各记各的。
3. **截止认不出就留空** —— 宁可空着也不猜。带日期的行优先于只带「活动期」字样的行。

渠道名用品牌白名单先认（招商银行 / 中国移动 / 云闪付 …），认不出再看标题首词（像品牌才用），
最后退到域名 —— 中文标题没有空格分词，「星巴克咖啡券」整个当渠道名没意义。

### 与邮件通道的关系

粘贴产物与邮件抽取产物**完全同构**（同一套草稿 payload、同一套去重键、同一套「人工确认才入库」）。
去重键是「标题 + 官方链接」（没链接退到「标题 + 渠道」），所以同一件事既从邮件来又从粘贴来，
只会留一条草稿。

### 产出文件

```
system/wool/paste.py           粘贴解析（规则 + LLM 兜底 + 品牌白名单）
tools/wool_test_paste.py       5 条典型文案自测（当前 5/5 通过）
```

---

## 15. 落地说明（v1.2 · 2026-12-13）

### 15.1 已交付文件

```
system/wool/
  server.py      HTTP 路由 + 静态托管（纯标准库，allow_reuse_address=False）
  db.py          建表 / WAL / 种子渠道 / 审计
  deals.py       条目 CRUD + 状态机 + 草稿 + 渠道来源 + 流水
  scoring.py     可行动性打分 + 倒计时（唯一口径）
  summarize.py   概览聚合（唯一口径）
  extractor.py   规则解析 + LLM 抽取
  mailer.py      邮件源适配层（IMAP / Gmail API）
  accounts.py    从账号应用取凭据（只读）
  llm.py         LLM 薄封装（llm.json → /chat/completions → llm_usage 记用量）
  collector.py   采集编排（拉信 → 抽取 → 落草稿）
  paste.py       粘贴解析（规则优先 + LLM 兜底 → 草稿）
  reminders.py   到期扫描 + 通知投递
app/wool/
  index.html / app.js / style.css / macos.css / vendor/vue.global.prod.js
tools/
  register_wool.py  wool_mail_probe.py  wool_mail_dump.py  wool_probe_parser.py
  wool_gmail_auth.py  wool_reset_drafts.py  accounts_set_secret.py  probe_gmail_imap.py
  wool_e2e.py  wool_promote.py  wool_test_money.py  wool_test_paste.py  wool_verify.py
  wool_cleanup_e2e.py
```

外围接入：`app/apps.json`（注册）、`system/widgets.py`（`card_wool`）、
`system/notify/config.py` + `cards.py`（3 个事件 + 2 个模板）、
`system/setting/setting_api.py`（`APP_LABELS` + `APP_DIRECT_READ`）、
`data/setting/llm.json`（`apps.wool` / `apps.wool_vision`）、
`system/datahub/catalog.json`（`wool.summary`）。

### 15.2 与本文（v1.0）的偏差

| # | 偏差 | 原因 |
|---|---|---|
| 1 | 收益**不折算成元**，按原币记（§3.5 已改） | 固定汇率是编造数据；跨币种比较用的是相对大小，不受影响 |
| 2 | 文件清单调整：`importer.py`/`channels.py` 并入 `deals.py`；新增 `mailer.py`/`collector.py`/`llm.py`/`accounts.py` | 邮件通道是 v1.1 新增，模块边界按实际职责重划 |
| 3 | `mail_hit` / `draft` 两张新表 | 邮件通道需要留证据与草稿态 |
| 4 | 采集默认走 IMAP（`config.source`），Gmail API 待凭据 | 用户已授权 Gmail API 路线，但 OAuth 客户端凭据需用户本人在 Cloud Console 准备 |
| 5 | 新增**粘贴通道**（§14.11），与邮件通道同构 | 银行/运营商优惠在 App 里没有邮件可采；实测该邮箱 400 封里零银行邮件 |
| 6 | 收益显示由后端算好后给前端（`reward_label`） | 前端写死「¥」会把 200000 token 显示成「¥200000」；金额带原单位由后端出，前端只渲染（§2 分层铁律） |
| 7 | 收益统计补 `deleted_at=''` 过滤 | 删除条目后收益还挂着 —— 那是 bug 不是设计 |
| 8 | `tools/wool_e2e.py` 改为自清理 + 基线比对 | 旧版每跑一次往真库写一条「已到账 12.5 元」，看板收益会被测试数据污染 |

### 15.3 实测结果

| 项 | 结果 |
|---|---|
| 应用专用密码写入账号库 | ✅ IMAP 登录成功，9 个邮箱可见 |
| 首轮采集 | 5 封命中 → 51 条规则解析 + 1 封 LLM，0 错误 |
| 规则解析 | 一封 19KB 正文切出 **50 条**真实条目（含截止时间换算、官方链接、步骤） |
| 状态机 | 草稿 → 核实 ok（需证据）→ 已参与 → 已到账，全链路可走通 |
| 概览聚合 | 本月收益 / 可参与 / 待核实 / 3 日内截止 / 收益构成，均由后端算出 |
| 端到端验收 | `tools/wool_e2e.py` **16/16 通过**（含「无证据核实被拒 400」「未核实不进 KPI」「跑完自清理不残留」） |
| 真实条目入库 | 12 条真实草稿入库并核实（Z.ai / Pollinations / Groq / Cloudflare / Google AI / Gladia / AssemblyAI / Deepgram / Exa / Jina / Keenable / Tavily） |
| 粘贴通道 | 自测 **5/5 通过**（招行满减券 / 云闪付返现 / 8 折 / 20% off / 运营商流量包）；HTTP + 浏览器实测各通过一次 |
| 定时采集 | 调度中心任务 #6（`5 9 * * *` → `POST 58029/api/collect`）已登记，手动触发 run 4066 状态 ok，下次自动执行 2026-12-14 09:05 |
| 主进程接入 | 重启后 `stale=false`、`wool` autostart 且 `managed=true`、桌面卡片出数（本月已到账 ¥12.5 / 可参与 12 / 待确认草稿 40） |
| 通知模板 | `wool_deal_expiring` / `wool_digest` 渲染通过 |
| 金额显示 | 后端 `reward_label` 出原单位：`HK$150`、`200000 token`、`€50`、`$50`（原先前端写死 ¥） |

### 15.4 待办 / 下一步

| # | 事项 | 说明 |
|---|---|---|
| 1 | **Gmail API 凭据** | 用户在 Cloud Console 建项目 → 启用 Gmail API → 桌面应用客户端 → `data/wool/credentials.json` → 跑 `tools/wool_gmail_auth.py`。在此之前采集走 IMAP，功能不受影响 |
| 2 | **银行邮件接入** | 当前邮箱里没有银行邮件；等用户告知银行羊毛在哪个邮箱（QQ？另一张卡？），在账号库登记后再采。**在此之前银行羊毛走粘贴通道（§14.11）** |
| 3 | ~~定时采集~~ | ✅ 已建调度任务 #6，每天 09:05 自动拉信抽草稿 |
| 4 | ~~桌面卡片实测~~ | ✅ 已随主进程重启生效，`card_wool` 出数正常 |
| 5 | Muse 路线 A | 只读采集公开码池（museaicode.cc / monk.party / labangram），按 §9 建模落成条目 |
| 6 | 飞书提醒实测 | `wool.deal_expiring` 事件已投递到通知中枢，需有一条临近截止的条目验证推送 |

---

## 附录 A：字段速查（deals 表）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | TEXT | ✔ | 一句话说清是什么羊毛 |
| `channel_id` | INT | ✔ | 关联渠道 |
| `category` | TEXT | | 细分（首刷礼 / 满减 / 返现…） |
| `reward_type` | TEXT | ✔ | cash/discount/credit/points/token/gift |
| `reward_amount` | REAL | ✔ | 折算为元；≥0 |
| `reward_unit` | TEXT | | 默认「元」 |
| `reward_desc` | TEXT | ✔ | 原始描述（token/积分/实物必填） |
| `threshold_amount` | REAL | | 消费门槛（元） |
| `eligibility` | TEXT | | 参与条件（新客/首刷/绑卡…） |
| `start_at` / `end_at` | TEXT | `end_at` 建议 | ISO8601 |
| `code` | TEXT | | 邀请码/优惠码（敏感） |
| `code_deadline_at` | TEXT | | 码自身有效期（绝对时间） |
| `claim_url` | TEXT | | 官方活动页 |
| `evidence_url` | TEXT | 核实必填之一 | 官方依据 |
| `source_id` | INT | | 信息来源 |
| `verify_state` | TEXT | ✔ | ok/unverified/rejected |
| `status` | TEXT | ✔ | draft/verified/claimed/done/expired/rejected |
| `priority` | REAL | 后端算 | 可行动性分 |
| `tags` | TEXT | | 逗号分隔 |
| `note` | TEXT | | 备注 |
| `sensitive` | INT | | 1 = 含半公开凭据 |

## 附录 B：照着做的落地清单

1. `mkdir system/wool`、`mkdir app/wool/vendor`、`mkdir data/wool/shots`
2. 从 `app/password/vendor/vue.global.prod.js` 拷到 `app/wool/vendor/`；
   从 `app/password/macos.css` 拷到 `app/wool/macos.css`
3. 写 `system/wool/db.py`（建表 + WAL + 迁移）与 `system/wool/server.py`（路由 + 静态托管）
4. 写 `system/wool/deals.py`（CRUD + 状态机）、`scoring.py`（打分）、`summarize.py`（概览）
5. 写 `app/wool/index.html` + `app.js` + `style.css`
6. `app/apps.json` 追加 `wool` 条目（按 §8.4 草案）
7. `python tools/restart_app.py wool` → 验证端口单实例 + `/api/health`
8. `system/widgets.py` 加 `card_wool()` 并注册 `CARD_BUILDERS` → 重启主进程
9. `system/notify/config.py` + `cards.py` 加事件与模板
10. `system/setting/setting_api.py` 加 `APP_LABELS` / `APP_DIRECT_READ`；`data/setting/llm.json` 加 `apps.wool`
11. `system/datahub/catalog.json` 加 `wool.summary`
12. 截图验收：`node tools/_shot_page.js http://127.0.0.1:58029/ logs/wool.png`
13. 更新 `README.md` 应用地图与 `docs/工作台技术架构.md` §3 清单

---

> 文档口径：本文描述的是**目标设计**。实现完成后，请把实际落地情况回填到 §14「落地说明」，
> 并在 `app/apps.json` 的 `wool._note` 里记录变更历史（工作台惯例：`_note` 是变更历史的唯一去处）。
