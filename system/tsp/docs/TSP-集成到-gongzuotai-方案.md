# TSP（tick-stock-panel）集成到 gongzuotai 工作台方案

> 状态：Phase 1 完成（已克隆 + 结构分析）。本方案为 Phase 2 实施蓝图，**尚未改动任何文件、未启动任何服务**（按「先只看代码结构，暂不运行」）。

---

## 1. 两端架构速览（已确认）

### gongzuotai 工作台（你的金融 App 宿主）
- **框架**：Flask 单进程（`server.py`），监听 `58990`。仪表盘 = `static/index.html` + `static/dock.js`。
- **App 注册表**：`app/apps.json`。每个 app 字段：`id / name / workdir / command / port / open_url / health_url / enabled`。
- **App 启动机制**：工作台调 `/api/apps/<id>/launch` → `system`/`_spawn(a)` 在 `workdir` 执行 `command`，再轮询 `health_url`（失败回落根路径）判断就绪。
- **App 嵌入方式**：dock 点击 app → 开一个窗口，**`<iframe src="${a.url}">`** 直接加载 `open_url`（`dock.js:319`）。即工作台天然支持「独立服务 + iframe 内嵌」。
- **你的金融 App = `finacal`**（金融看板，端口 `58006`）：`system/finacal/` 后端 + `app/finacal/` 前端（原生 JS 多 tab 仪表盘，含 QMT/东财/行情/选股/回测等模块）。它**自带一套数据源**（QMT 网关 + 东方财富），与 TSP 不通用。

### TSP（tick-stock-panel，已克隆到本工作区）
- **后端**：FastAPI（单进程），所有路由挂在 `/api/*`（`backend/app/api/*.py` 各自 `APIRouter(prefix="/api/xxx")`），`main.py` 统一 `include_router`。静态前端由 FastAPI 托管：`/assets` + 根路径 SPA fallback。**公开探活端点 `/health`**（无认证，已在白名单）。
- **前端**：React 18 + Vite，`createBrowserRouter` 用**绝对路径**（`/screener`、`/backtest`…），**无 `basename`**；API base = `''`（同源）。
- **数据源（插件化）**：TickFlow / fuyao(同花顺) / stock-sdk / 自定义 YAML。**⚠️ 不兼容 finacal 的 QMT/东财**。
- **默认端口**：后端 `3018`（Docker 单容器同时托管前端）；dev 模式前端 `3011` + 后端 `3018`。
- **首启**：auth 中间件强制设访问密码 → 登录会话用 cookie。localhost 同源（同 host 不同端口 = same-site），iframe 内 cookie 可用。

---

## 2. 集成方案对比

| 方案 | 做法 | 改动量 | 风险 | 结论 |
|---|---|---|---|---|
| **A. 工作台托管 App + finacal 内嵌 iframe 标签（推荐）** | TSP 作为独立服务注册进 `apps.json`；在 finacal 顶部导航加一个「量化工作台」标签，面板内 `<iframe>` 指向 TSP。 | 中（apps.json 加一条 + finacal 加 nav/iframe） | 低 | ✅ 最契合现有架构，TSP 与 finacal 解耦，互不污染 |
| B. 仅注册为工作台 App（不入 finacal） | 只改 `apps.json`，TSP 出现在工作台 dock，finacal 不动。 | 小 | 低 | 可用，但「集成到金融 App」感弱 |
| C. 同源子路径挂载（/tsp） | 反向代理 + 给 TSP 前端加 `basename="/tsp"`、API base 改 `/tsp/api`、后端路由加前缀 | 大 | 高 | ❌ TSP 前端绝对路由/资源 + 认证 cookie 路径都要改，脆弱，不推荐 |

**推荐 A**：既让 TSP 被工作台统一「启动/退出/探活」管理，又能在金融看板内一键打开，体验上 TSP 就是 finacal 的一个「量化」模块。

---

## 3. 方案 A 具体实施步骤（待你确认后执行）

### 3.1 放置 TSP 代码
把已克隆的仓库放到工作台生态内（二选一）：
- 移动/复制到 `<REPO>/system/tsp`（与 finacal/media 同级，最干净）
- 或保留在本工作区，apps.json 的 `workdir` 直接指向 `C:/Users/<user>/WorkBuddy AI/2026-09-05-19-14-48/tick-stock-panel`

### 3.2 注册到 `app/apps.json`（加一条）
```json
{
  "id": "tsp",
  "name": "量化工作台 (TSP)",
  "description": "A股智能量化工作台：选股 / 因子 / 回测 / 异动监控 / 盘后 AI 复盘。源自 tick-stock-panel。",
  "icon": "🧪",
  "color": "#40c057",
  "workdir": "<REPO>/system/tsp",
  "command": "docker compose up -d",
  "venv": "",
  "port": 3018,
  "open_url": "http://127.0.0.1:3018",
  "health_url": "http://127.0.0.1:3018/health",
  "enabled": true,
  "_note": "Docker 单容器同时托管前后端；端口 3018 为 TSP 原生端口（不动前端 basename）。dev 模式可改为 '.\dev.ps1'（前端 3011+后端 3018）。"
}
```
> `command` 二选一：Docker（`docker compose up -d`，需装 Docker Desktop）或 dev 模式（`.\dev.ps1`，需 Python≥3.11 + uv + Node≥20 + pnpm）。`health_url` 用 TSP 公开的 `/health`。

### 3.3 在 finacal 内嵌「量化工作台」标签
`app/finacal/index.html` 顶部导航加一个 root tab + 对应面板容器：
```html
<button class="nav-tab market-root-tab" id="tsp-root-tab">量化工作台</button>
...
<!-- 在 feature 面板区加 -->
<div id="tsp-panel" class="feature-panel" style="display:none;height:100%">
  <iframe src="http://127.0.0.1:3018" style="width:100%;height:100%;border:0"
          referrerpolicy="no-referrer"></iframe>
</div>
```
`app/finacal/static/app.js` 给 `#tsp-root-tab` 绑定切换（仿现有 root tab 逻辑：显示 `#tsp-panel`、隐藏其它面板）。

> 也可不放进 finacal，仅在 3.2 注册后由工作台 dock 打开（方案 B）。3.3 是「更深集成」的增量。

---

## 4. ⚠️ 关键前置依赖（决定 TSP 能否出数据）

1. **运行环境**：Docker Desktop **或** Python≥3.11 + `uv` + Node≥20 + `pnpm`。
2. **数据源凭证（最重要）**：TSP **不用** finacal 的 QMT/东财。它需要一个 TSP 兼容源：
   - TickFlow SDK（需 `TICKFLOW_API_KEY`，官方，含分钟/盘口）
   - fuyao（同花顺 REST，需 key）
   - stock-sdk（Docker 镜像内置示例插件，可能零配置即可拉日 K，需实测）
   - 自定义 YAML 源
   - **无源时 TSP 能打开 UI，但无行情/选股数据**。需你提供至少一个源的凭证，或先用 Docker 内置 stock-sdk 试。
3. **首跑数据**：设置密码 → Settings 重检能力 → 跑盘后 pipeline（拉日 K + 算 enriched Parquet）→ 加自选 → 选股/回测。
4. **端口**：保持 `3018`（避免改 TSP 前端 basename）；若想并入工作台 5800x 段，改 docker-compose `PORT` 即可，前端无需动。

---

## 5. 分阶段交付
- **Phase 1（已完成）**：克隆 TSP + 双向结构分析，确认 `/health`、iframe 嵌入、apps.json 注册三处 seam。
- **Phase 2（本方案，待确认）**：3.1 放代码 + 3.2 注册 apps.json（+ 可选 3.3 finacal 内嵌标签）。**不启动**。
- **Phase 3（需你给数据源凭证）**：启动 TSP → 验 `/health` → 验 iframe 渲染 → 首次设密登录 → 跑盘后 pipeline 看数据。

---

## 6. 需要你拍板的三点
1. **集成深度**：方案 A（apps.json + finacal 内嵌标签，推荐） / 方案 B（仅 apps.json） / 方案 C（不做）？
2. **运行方式**：Docker（推荐，需 Docker Desktop） / dev 模式（需 uv+pnpm）？
3. **数据源**：你手上有 TickFlow / fuyao key 吗？还是先用 Docker 内置 stock-sdk 试跑？
（确认后我直接落地 Phase 2 的代码改动，不启动服务。）
