# Acenter Workbench · 个人工作台

> **说明**：本仓库是个人工作台的**脱敏公开副本**。所有 API Key、密码、数据库、运行时数据、个人路径均已移除或替换为占位符（如 `<user>`、`<REPO>`、`<PERSONAL_ROOT>`、`<PYTHON_SITE_PACKAGES>`）。
> 配置模板见 `data/setting/llm.example.json`（复制为 `llm.json` 并填入自己的 Key）。
> 下文命令中的绝对路径请按你的实际环境替换。


Windows 上的个人工作台：一个类 macOS 桌面壳 + 一组**各自独立运行**的子应用。
桌面小组件只做展示，**统计、聚合、日期判断全部由后端完成**。

- 主进程：`server.py`（Flask，默认 `127.0.0.1:58990`）
- 子应用：33 个（18 个随工作台自启，5 个内部基础设施服务，1 个内建应用）
- 前端壳：`static/index.html` + `static/dock.js` + `static/style.css`
- 注册与启动配置：**唯一事实源** `app/apps.json`
- 逐模块架构、数据边界、扩展指南 → [docs/工作台技术架构.md](docs/工作台技术架构.md)

---

## 1. 快速开始

### 桌面入口（推荐）

1. 双击 `create_shortcut.vbs`，桌面生成 **工作台.lnk**（也可 `cscript //nologo create_shortcut.vbs /quiet` 静默重建）。
2. 双击快捷方式 → `launch.vbs` 检测 `:58990`，未存活则用 `pythonw` 静默拉起 `server.py`，就绪后以 Chrome / Edge 的 `--app` 模式打开桌面窗口。
3. 想固定浏览器：设置 `WORKBENCH_BROWSER=chrome|edge|default`。

### 手动启动 / 重启

```powershell
cd <REPO>
python server.py                              # :58990
```

带会话重启（**改了主进程 Python 代码必须走这个**）：

```bash
PYTHONPATH="<PYTHON_SITE_PACKAGES>" \
  C:/Python314/python.exe tools/restart_workbench.py

PYTHONPATH="<PYTHON_SITE_PACKAGES>" \
  C:/Python314/python.exe tools/restart_app.py finacal
```

> 主进程所有接口都在鉴权网关后面，没带 `wb_session` Cookie 调 `/api/apps/<id>/launch`
> 会返回 `started:true` 的**假重启**。工具脚本会自行签发会话；手写 curl 时必须带 Cookie。

### 手机 / 局域网

工作台默认只听回环。开启：

```powershell
[Environment]::SetEnvironmentVariable('WORKBENCH_HOST','0.0.0.0','User')
```

新开终端后重启工作台，同 WiFi 访问 `http://<电脑IP>:58990/m`，首次自动生成口令到
`data/setting/mobile.json`。非本机会话**只能**访问 `/m/*`、`/api/m/*`、`/static/mobile/*`。

---

## 2. 应用地图

`internal` = 供 Agent / 系统内部调用，桌面卡片可见但不作为主入口；`hosted` = 无独立进程，随主进程运行。

| id | 名称 | 端口 | 后端 | 前端 | 一句话 |
|---|---|---:|---|---|---|
| todo | 待办事项 | 58004 | Flask | Vue 3 | 任务 / 目标 / 计划 / 打卡 / 时间线 |
| media | 媒体发帖平台 | 58005 | Flask | Vue 3 | 多平台成稿发布 + 媒体抓取（`fetch_center`） |
| hotlist | 热榜聚合 | 58011 | stdlib | Vue 3 | 98 个源的只读热榜 |
| finacal | 金融看板 | 58006 | Flask | ES modules | A股 / 美股 / 期货 / 贵金属 / 持仓收益 |
| finhelper | 金融助手 | 58028 | stdlib（代理） | Vue 3 | finacal 行情 tab 的 Vue 复刻版：四市场 / 三档列 / 涨停板块 / 自选 / K线 |
| news | 全球舆情 | 58007 | stdlib | 单页 | GDELT + GNews + 3D 地球 |
| health | 健康管理 | 58002 | stdlib（仓库外） | 原生 | 指标记录 + 体检报告 OCR |
| housing | 房价监测 | 9001 | stdlib（仓库外） | 原生 + ECharts | 城市 / 小区价格走势 |
| career | 职业系统 | 58017 | stdlib（仓库外） | 原生 | 职位与公众号招聘聚合 |
| assets | 资产盘点 | 58001 | stdlib（仓库外） | 原生 | 净资产与配置分析 |
| accounts | 账号管理 | 58003 | stdlib（仓库外） | 原生 | sqlcipher 加密账号库 |
| tsp | Tick Stock 量化面板 | 3018 | uvicorn | 前端框架 | 选股 / 因子 / 回测，被 finacal iframe 嵌入 |
| wool | 羊毛看板 | 58029 | stdlib | Vue 3 | 薅羊毛台账：优惠收口 / 截止提醒 / 到账核算 / 邮箱只读采集 / 粘贴解析 |
| password | 密码生成器 | 58008 | stdlib | Vue 3 | AES-256-GCM + 历史记录 |
| black | 息屏 | 58009 | stdlib | 原生单页 | 整屏纯黑，任意键退出 |
| weather | 天气穿搭 | 58010 | Flask（仓库外） | 自带 | 天气 + 长期记忆 + 穿搭建议 |
| diskmaster | 系统大师 | 58012 | stdlib | Vue 3 + ECharts | 磁盘分析 / 安全清理 / 系统指标 |
| feishu | 飞书桥 | 58013 | stdlib + venv | 状态页 | 长连接收卡片按钮回调 |
| gongkao | 公考助手 | 58014 | stdlib | Vue 3 | 选岗 / 性价比 / 刷题 / 文书 |
| launcher | 程序启动器 | 58015 | stdlib | Vue 3 | 自动发现仓库产物并启动 |
| bookmarks | 收藏夹整理 | 58016 | stdlib | Vue 3 | Chrome 书签归位，写回前备份 |
| netmon | 网络监控 | 58018 | stdlib | 原生 | 延迟 / 丢包 / 代理 / 出口 IP |
| tvremote | 电视遥控 | 58020 | stdlib | 原生 | ADB over TCP 遥控小米电视 |
| authcenter | 鉴权中心 | — | hosted | 设置页内 | 账号 / 会话 / 登录日志 |
| events | 重要事件 | 58019 | stdlib | 原生六页 | 新闻联播 + 宏观指标 + 发布日历 |
| netguard | 网盾 | 8090 | Node.js（仓库外） | 自带 | 网页过滤 / 真实站点诊断 |
| gktv | 公考错题·电视 | 58021 | stdlib | 原生 TV 页 | 遥控器刷题，写回公考错题本 |
| datahub | 数据网关 | 58023 | stdlib · internal | 原生 | 19 个指标的统一只读取数 |
| scheduler | 调度中心 | 58024 | stdlib · internal | 原生 | cron / 事件 / 审批 / 审计链 |
| agent | 个人智能体 | 58022 | stdlib | 原生 | 域路由 + 工具调用 + SSE |
| ingest | 情报采集 | 58025 | stdlib · internal | 原生 | 抓取 → 去重 → 打分 → FTS5 |
| crossborder | 跨境中心 | 58026 | stdlib · internal | 原生 | 跨境材料状态与政策情报 |
| ops | 运维观测 | 58027 | stdlib · internal | 原生 | 健康聚合 + SQLite 在线备份 |

7 个应用的代码**不在本仓库**（health / housing / career / assets / accounts / weather / netguard），
`app/apps.json` 只登记；authcenter 的代码在 `system/auth/`，因 `hosted: true` 无独立 workdir。
相对路径按 `root = <PERSONAL_ROOT>` 解析。

---

## 3. 架构速览

```
浏览器（桌面 --app 窗口）  手机 /m  电视浏览器
        │  wb_session Cookie；非本机只允许 /m/* /api/m/*
        ▼
┌─────────────────────────────────────────────────────────┐
│ 主进程 server.py :58990（Flask）                         │
│  · 桌面壳 static/：Dock / 窗口 / 卡片 / 程序坞面板        │
│  · 蓝图：/api/setting（LLM+Logo）、/api/notify、/api/auth │
│  · 子进程管理：load_apps → _spawn → watchdog            │
│  · 卡片聚合：widgets.py + _card_*（前端零运算）           │
│  · /api/m/* 移动代理、桌面快讯与 AI 研判、请求观测        │
└──────────────┬──────────────────────────────────────────┘
               │ localhost HTTP（专用 opener 绕系统代理）
┌──────────────▼──────────────────────────────────────────┐
│ 子应用（独立进程 / 独立端口，各自托管自己的前端）          │
│  stdlib http.server（多数） · Flask（todo/media/finacal） │
│  uvicorn（tsp） · Node（netguard） · hosted（authcenter）│
└──────────────┬──────────────────────────────────────────┘
               ▼
 data/<id>/*.db（SQLite WAL） · data/setting/*.json · Junction 外部数据
```

**分层原则**

| 层 | 允许 | 禁止 |
|---|---|---|
| 桌面前端 `static/` | 渲染接口 JSON、动画与 UI 状态 | 统计 / 聚合 / 日期比较 |
| 主进程 | 系统级管理、只读聚合、移动代理、鉴权网关 | 代跑子应用业务逻辑 |
| 子应用 | 自己数据库的读写与业务运算 | 越过主进程代理访问别的子应用数据 |
| Agent | 经 DataHub 读、经 Scheduler 审批后写 | 直连业务库 |

---

## 4. 关键约定（会踩死人的）

1. **改后端必重启**：主进程用 `tools/restart_workbench.py`，子应用用 `tools/restart_app.py <id>`；
   重启后该端口 `LISTENING` 必须只有 1 条。restart 脚本自身用系统 Python + PYTHONPATH，
   被重启的子应用仍按 `apps.json` 的 `venv` 字段解释。
2. **新端口先查保留段**：`netsh int ipv4 show excludedportrange protocol=tcp`。Windows 下 `SO_REUSEADDR`
   会让 `ThreadingHTTPServer` 悄悄劫持已占端口且不报错 → 新服务设 `allow_reuse_address = False`。
3. **本机请求绕代理**：主进程用空 `ProxyHandler` 的 opener；shell 里用 `curl --noproxy '*'`、
   起服务前 `env -u HTTP_PROXY -u HTTPS_PROXY`。
4. **长驻进程**：工具会话里的 `Popen` 会被回收，真脱离要用 WMI `Win32_Process.Create`
   （主进程自身的 `launch.vbs` / restart 脚本已有处理）。
5. **前端缓存**：改 `static/dock.js` / `style.css` 必须 bump `static/index.html` 的 `?v=`；
   动态 `import()` 不带 query 会被强缓存（如 `nav.js` 的 `MOD_VER` 与 `em.js`）。
6. **UI Kit 三份独立副本**：`app/finacal/static/ui-kit.js`、`app/gongkao/ui-kit.js`、
   `app/media/assets/ui-kit.js`，改一处不会同步到另外两处。
7. **子应用白屏先查 DOM 污染**：`data-page-node-id` 被写回源文件会让 Vue 抛
   `Unexpected identifier 'data'`（接口却全 200）→ 剥属性，必要时跑 `tools/scrub_injected_html.py`。
8. **数据没有就写「暂无数据」/「—」，绝不编。** 所有 LLM 抽取结果只作草稿，给人核对后再落库。

完整原理、逐模块分解和扩展新应用的清单见 [docs/工作台技术架构.md](docs/工作台技术架构.md)。

---

## 5. 目录结构

```
gongzuotai/
├── server.py                 主进程 Flask :58990（鉴权 / 进程管理 / 卡片 / 移动代理）
├── launch.vbs                静默拉起主进程 + 以 App 窗口打开
├── create_shortcut.vbs       创建桌面 工作台.lnk
├── app/
│   ├── apps.json             应用注册表（唯一事实源）
│   └── <id>/                 子应用前端（Vue 3 本地化 / ES modules / 原生）
├── system/
│   ├── <id>/server.py        子应用后端（独立服务）
│   ├── setting/              主进程内嵌蓝图：LLM 配置、Logo、壁纸
│   ├── auth/                 鉴权中心（蓝图 + auth_core + auth.db）
│   ├── notify/               通知中枢（去重 / 限流 / 免打扰 / 卡片）
│   ├── _shared/wb_identity.py 子应用身份桥
│   ├── widgets.py            桌面卡片聚合器
│   ├── sysinfo.py / tunnel.py / ai_relay.py / exam_sched.py
│   └── agent|datahub|scheduler|ingest|ops|crossborder   智能体与基础设施栈
├── static/
│   ├── index.html / dock.js / style.css   桌面壳
│   ├── icons/                 SVG 应用图标（tools/gen_icons.py 生成）
│   ├── login.html / theme/   登录页与主题
│   └── mobile/               手机独立前端 /m（原生 JS）
├── data/<id>/                各应用数据（SQLite WAL / JSON），主进程只读
├── tools/                    重启、截图、探针、图标/壁纸生成脚本
├── docs/                     需求文档、方案与架构文档
├── backups/                  SQLite 在线备份（ops，保留 14 代）
└── logs/                     主进程与子应用运行日志
```

---

## 6. 常用工具与验收脚本

| 命令 | 用途 |
|---|---|
| `python tools/restart_workbench.py` | 带会话重启主进程 |
| `python tools/restart_app.py <id>` | 带会话重启子应用（等 `running=false` 后再 launch） |
| `node tools/shot_dock.js out.png 2` | 无头 Chrome 截 Dock（`WB_FULL=1` 拍整页） |
| `node tools/_shot_page.js <url> <out.png> [js]` | 截子应用页面 / 带注入脚本量 rect |
| `python tools/gen_icons.py` / `make_icon.py` | 生成 SVG 应用图标 / 快捷方式 ico |
| `python tools/make_wallpaper.py` | 重新生成程序化壁纸 |
| `python tools/verify_css_tokenize.py <前> <后>` | 校验 CSS 改动只涉及颜色 token |
| `python tools/probe_appearance_page.py` | 外观页 83 条断言（含大图上传往返） |

---

## 7. 文档索引

- [工作台技术架构（逐模块）](docs/工作台技术架构.md)
- [个人智能体实现方案与基础能力补齐](docs/personal_agent_实现方案与基础能力补齐.md)
- [重要事件需求文档](docs/important_events_重要事件需求文档.md)
- [公考助手需求文档](docs/gongkao_公考助手需求文档.md)
- [磁盘管理大师需求文档](docs/diskmaster_磁盘管理大师需求文档.md)
- [羊毛看板设计开发文档](docs/wool_羊毛看板设计开发文档.md)
- [手机联动方案 · 飞书](docs/工作台_手机联动方案_飞书.md) / [飞书接入操作手册](docs/飞书接入操作手册.md)
- [工作台设计方案](工作台设计方案.md)

> 具体应用的部署踩坑、LLM 选型、匹配口径等细节散落在 `app/apps.json` 各条目的 `_note` 字段里——
> 那是变更历史，改应用前先读对应那条。
