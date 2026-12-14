# Tick Stock Panel (TSP) 接入 gongzuotai 工作台 —— 集成方案

> 目标：把开源项目 `shy3130/tick-stock-panel`（A 股选股/监控/回测量化工作台）作为
> `gongzuotai` 个人工作台的**一个子应用**嵌进去，在工作台内以 iframe 形式打开。
> 本文为「代码结构分析 + 接入方案」，未做任何运行（按你要求：先只看结构，暂不跑）。

---

## 一、结论速览

- TSP 是**完整独立应用**（FastAPI 后端 + React 前端，官方推荐 Docker 单容器托管）。
  它**不是**一个小部件，而是和现有 `finacal`（金融看板）同级的「子应用」。
- 工作台（`gongzuotai`）的架构恰好是**「子应用解耦」**模型：每个子应用是独立服务，
  由 `app/apps.json` 注册、由工作台拉起/健康检查/停止，UI 用 `<iframe>` 直接打开子应用的 `open_url`。
  **不做代码内嵌、不做路径反向代理** —— 这跟 TSP 的独立性完美契合。
- 接入 = 在 `apps.json` 加一条 TSP 配置 + 在 TSP 仓库放一个 `server.py` 启动器（已附）。
- TSP 与现有 `finacal` **互补不冲突**：finacal 偏实时行情/模拟持仓；TSP 偏选股/回测/因子/异动监控。

---

## 二、工作台集成机制（已实测核实）

| 机制 | 出处 | 说明 |
|---|---|---|
| 子应用注册 | `app/apps.json` 的 `apps[]` | 每条含 `id/name/description/icon/color/workdir/command/venv/port/open_url/health_url/enabled` |
| 拉起方式 | `server.py:_spawn` | `cmd = shlex.split(command)` 后 **强制 `cmd[0] = child_python(a)`**，即 `python server.py` 形式 |
| Python 解释器 | `server.py:child_python` | 若 `venv` 字段非空，用 `<root>/<workdir>/<venv>` 作为解释器；否则用工作台自带 python |
| UI 打开 | `static/dock.js:319` | `<iframe src="${a.url}" referrerpolicy="no-referrer">` —— 同端口 iframe，127.0.0.1 同源 |
| 健康检查 | `server.py:_http_ok` + `apps.json:health_url` | 轮询 `health_url` 判断 running |
| 解耦原则 | `server.py:865` | 「工作台不提供 /app/<name>/ 托管路由，保持系统与应用解耦」 |

**关键约束**：`command` 必须是 `python <脚本>` 形态（因为 `cmd[0]` 会被替换成 Python）。
所以 TSP 不能写 `docker compose up` 当 command，必须包一层 `server.py` 启动器（沿用 `finacal` 的 `system/finacal/server.py` 模式）。

---

## 三、TSP 侧核实要点（决定能否直接 iframe 嵌入）

| 检查项 | 结果 | 含义 |
|---|---|---|
| 前端路由 | `frontend/src/router.tsx` 用 `createBrowserRouter`，**绝对路径、无 basename** | iframe 内是独立 origin root，无需改路由 |
| 后端路由 | 各模块 `APIRouter(prefix="/api/...")`，`main.py` 统一 `include_router` | 干净，可整体挂载 |
| 防 iframe 头 | `main.py` 无 `X-Frame-Options` / `Content-Security-Policy: frame-ancestors` | **iframe 不被拦** ✅ |
| 静态托管 | `_static = frontend/dist`；`/assets` 挂载 + SPA 回退 `index.html` | 生产即「单容器托管前端 dist + /api」 |
| 端口 | env `PORT`（默认 `3018`），`HOST` 可设 `127.0.0.1` | iframe 同源即可 |
| 探活 | `GET /health` 存在（`api/routes.py`，且在鉴权白名单） | `health_url=http://127.0.0.1:3018/health` |
| 鉴权 | 未设密码 + 本机/内网来源 → 放行；否则跳 /onboarding 设密码 | 本地工作台场景天然放行；首次会进引导页 |

---

## 四、推荐方案：Docker 单容器（依赖隔离，TSP 官方推荐）

### 4.1 `gongzuotai/app/apps.json` 新增一条（放到 `apps[]` 数组里即可）

```json
{
  "id": "tsp",
  "name": "Tick Stock 量化面板",
  "description": "A股选股/监控/回测量化工作台（开源 tick-stock-panel）。选股、因子、回测、异动监控。",
  "icon": "📊",
  "color": "#12b886",
  "workdir": "C:/Users/<user>/WorkBuddy AI/2026-09-05-19-14-48/tick-stock-panel",
  "command": "python server.py",
  "venv": "",
  "port": 3018,
  "open_url": "http://127.0.0.1:3018",
  "health_url": "http://127.0.0.1:3018/health",
  "enabled": true,
  "_note": "TSP 以 Docker 单容器运行（server.py 前台 docker compose up）。首次启动会构建镜像，可能超过工作台 90s 探活，属正常，构建完刷新即可。需本机装 Docker。"
}
```

> `workdir` 用绝对路径（克隆在 WorkBuddy 工作区）。工作台 `_spawn` 对绝对 workdir 会忽略 `root`，直接用该路径。

### 4.2 TSP 仓库根目录放 `server.py`（已附：`tick-stock-panel/server.py`）

- 前台 `docker compose up`：本进程常驻，工作台「停止」杀本进程即停容器（语义对齐）。
- 自动探测 `docker compose` / `docker-compose`；无 docker 时回退原生 uvicorn（需 `.venv` 已就绪）。

### 4.3 TSP 的 `.env`（复制 `.env.example` → `.env`，按需填）

```dotenv
HOST=127.0.0.1
PORT=3018
TICKFLOW_API_KEY=            # 留空=Free 试用（仅历史单股日K）；填官方 key 才有全市场/分钟/盘口
AI_PROVIDER=openai_compat    # 可选：DeepSeek/Ollama，留空跳过 AI
AI_BASE_URL=https://api.deepseek.com/v1
AI_API_KEY=
AUTH_PASSWORD=               # 留空：本机首次访问免密；公网再填
DATA_DIR=./data              # 数据持久化（Docker Compose 已挂 ./data:/app/data）
```

---

## 五、备选方案：原生（不装 Docker）

适合不想装 Docker、且本机已有 Node≥20 + uv 的环境：

1. 后端环境：`cd backend && uv venv && uv sync`（装 FastAPI/Polars/DuckDB/vectorbt 等）。
2. 前端构建：`cd ../frontend && pnpm i && pnpm build`（产出 `frontend/dist`）。
3. 启动器同 `server.py`，但把 `apps.json` 里的 `venv` 指向该 venv：
   ```json
   "venv": "backend/.venv/Scripts/python.exe",
   "command": "python server.py"
   ```
   `child_python` 会用这个 venv 的 python 跑 `server.py`，`server.py` 内再 `uvicorn app.main:app`。
4. 注意：TSP 依赖（尤其 Polars/DuckDB/vectorbt）对 Python 版本敏感，建议用 `uv` 解析出的 3.11/3.12，
   而非工作台系统 Python 3.14。

---

## 六、接入步骤清单（确认后执行）

1. `cd gongzuotai && python -c "import json,sys; json.load(open('app/apps.json'))"` 校验当前 apps.json 合法。
2. 把第四节 4.1 的条目追加进 `apps.json` 的 `apps[]`（注意 JSON 逗号）。
3. 确认 `tick-stock-panel/server.py` 已就位（已附）。
4. 复制 `tick-stock-panel/.env.example` → `.env`，按需填 `TICKFLOW_API_KEY` / `AI_*`。
5. 确保本机装 Docker（推荐）或按第五节备好原生环境。
6. 重启/重载工作台（`launch.vbs` 或 `python server.py`），点 TSP 图标 → iframe 打开 `http://127.0.0.1:3018`。
7. 首次进 `/onboarding` 完成初始化；Settings 里「重测能力档位」并跑盘后管线。

---

## 七、风险与坑（G1–G8）

- **G1 端口冲突**：默认 `3018`，确认未被占用；占用就改 `apps.json:port` + `.env:PORT` 一致。
- **G2 Docker 必需（推荐方案）**：无 Docker 走第五节原生，步骤更重。
- **G3 iframe cookie**：工作台 `58990` 与 TSP `3018` 同为 `127.0.0.1`，**同站**（端口不影响 site），cookie 正常。
  仅当浏览器「屏蔽第三方 Cookie」且把不同端口当跨站时才可能异常；如遇登录态丢失，把 `HOST` 保持 `127.0.0.1` 并复查浏览器设置。
- **G4 数据源**：**不填 `TICKFLOW_API_KEY` 只能拿历史单股日K**（Free 试用）。全市场扫描/分钟/盘口需官方 key。
  这与现有 `finacal` 的实时行情是两套数据源，互不替代。
- **G5 首次构建慢**：Docker 首启要构建镜像，可能 > 工作台 90s 探活 → 显示「未运行」属正常，构建完刷新。
- **G6 命令形态**：`command` 必须是 `python server.py`（工作台会改写 cmd[0] 为 Python），不能直接写 `docker compose up`。
- **G7 停止语义**：推荐方案前台 `docker compose up`，工作台「停止」杀启动器即停容器；若改用 `-d`  detached，停止不会自动停容器。
- **G8 权限/.git**：`.env` 含密钥，勿提交；TSP 仓库已是独立 git，新增的 `server.py`/`.env` 注意 `.gitignore`。

---

## 八、与现有 finacal 的关系

| 子应用 | 定位 | 数据源 |
|---|---|---|
| `finacal`（已接） | 实时行情/模拟持仓/买卖信号/知识库 | QMT 网关等 |
| `tsp`（本次接入） | 选股/因子/回测/异动监控/盘后 AI 复盘 | TickFlow（可 Free 试用） |

两者并存、互补：finacal 看「当下持仓与行情」，TSP 做「策略研究与回测」。无冲突。

---

## 九、已完成的 finacal 内嵌改动（2026-09-05）

目标从「工作台 dock 同级子应用」调整为「**嵌入 finacal 内部**」。已实现：

1. **`gongzuotai/app/finacal/index.html`**
   - 导航栏新增 `📊 量化面板` 按钮：`data-feature="tsp"`（在「定时任务」与「⚙」之间）。
   - 新增视图容器：`<div class="view scroll-view" id="view-tsp" ...><div id="tsp-frame-wrap"></div></div>`（绝对填充，放在 `</main>` 前）。
2. **`gongzuotai/app/finacal/static/modules/nav.js`**
   - `showView` 的 `views` 映射加入 `tsp: 'view-tsp'`。
   - `switchFeature` 加入 `if (feature === 'tsp') import('./tsp.js').then(m => m.initTspView())`。
3. **`gongzuotai/app/finacal/static/modules/tsp.js`**（新建）
   - `initTspView()` 向 `view-tsp` 注入 iframe，加载 `http://127.0.0.1:3018`（可用 `window.TSP_URL` 覆盖）；
   - 同源(127.0.0.1) cookie/鉴权正常；含「TSP 未启动」兜底提示。
4. **`gongzuotai/app/apps.json`**（已加，JSON 校验通过，10 个条目）
   - 新增 `tsp` 子应用：`workdir`=TSP 仓库、`command=python server.py`、`port=3018`、`open_url`/`health_url` 指向 3018。
   - 作用：工作台启动即拉起 TSP（独立服务），finacal 的「量化面板」tab 再以 iframe 嵌入它。
5. **`tick-stock-panel/.env`**（新建）：固定 `HOST=127.0.0.1`、`PORT=3018`、可选 `TICKFLOW_API_KEY`/`AI_*`。

> 设计取舍：TSP 以**独立子应用**被工作台拉起（而非让 finacal 的 server.py 去 spawn TSP），
> 保持工作台「系统与应用解耦」原则；finacal 只通过 iframe 消费它。代价是 TSP 在工作台 dock 也会有一个独立图标（与 finacal 内嵌并存，互为入口）。
> 若你希望 TSP **严格只在 finacal 内、不在 dock 出现**，可改为：① apps.json 把 `tsp` 设为 `enabled:false`；
> ② 让 `system/finacal/server.py` 启动 TSP 子进程（finacal 拥有其生命周期）。需要时我再改。

---

## 十、下一步（待你确认后执行运行）

代码与配置已就绪，未启动任何服务（按你「暂不运行」要求）。要跑起来只需：
1. 本机装好 Docker（推荐方案用 `server.py` 前台 `docker compose up`）。
2. 启动工作台（`launch.vbs` 或 `python server.py`）：工作台会拉起 finacal（58006）与 TSP（3018）。
3. 打开 finacal → 点「📊 量化面板」→ iframe 加载 TSP。
4. 首次进 TSP `/onboarding` 完成初始化；Settings 里重测能力档位并跑盘后管线（全市场扫描需 `TICKFLOW_API_KEY`）。

需要我现在就启动工作台验证吗？（若选原生方案，先跑 `uv venv/sync` + `pnpm build`。）
