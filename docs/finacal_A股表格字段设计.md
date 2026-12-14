# finacal · A股行情表格字段设计（v1 草案）

> 范围：`app/finacal` 行情页 → 左侧「行情 / A股」tab。目标：**打开即表格**，字段可读、无假列。
> 现状依据：`modules/market.js`（`_stockViewMode`、`renderAStockList`、`buildQuoteRow`）、`index.html:247-267`（表头）、
> `system/finacal/backend/core/data_service.py`（`fetch_sina_quotes:273`、`fetch_tencent_quotes:354`、`get_stock_quotes:881`）。
> 实测：`GET /api/quotes?market=A股&scope=all&page=1&page_size=3`（2026-11-15 15:59）。

---

## 0. 结论摘要

| 项 | 结论 |
|---|---|
| 默认视图 | A股 tab 直接进表格（`_stockViewMode` 初值 `'intraday'` → `'table'`） |
| 默认列数 | **标准档 14 列**（可切精简 9 列 / 专业 17 列） |
| 数据通道 | 不新增外部依赖：新浪批量（价/量/高低开）+ 腾讯补字段（额/换手/量比/PE，成本已在付） |
| 必须删列 | 现量（恒 `—`）、更新时间（每行=渲染时刻）、RSI(14) + 信号（后端 `setdefault` 编出来的假值） |
| 后端改动 | 6 个字段已在腾讯侧解析但没透传，补 6 行赋值即可 |

---

## 1. 现状盘点（12 列）

| # | 列 | 数据来源 | 实测值 | 判定 |
|---|---|---|---|---|
| 1 | 代码 | `stock_names` 表 | `000001` | 保留 |
| 2 | 名称 | 新浪 `parts[0]` | `平安银行` | 保留（加 ST/退市标记） |
| 3 | 最新价 | 新浪 `parts[3]` | `12.07` | 保留 |
| 4 | 涨跌幅 | 新浪计算 | `+2.38%` | 保留 |
| 5 | 涨跌额 | 前端计算 | `+0.28` | 保留 |
| 6 | 总量 | 新浪 `parts[8]`（股） | `21.9万手` | 保留，改名「成交量」 |
| 7 | 现量 | 无 | 恒 `—` | **删**（批量行情源无逐笔） |
| 8 | 金额 | 腾讯 `turnover` | `26.24亿` | 保留，改名「成交额」 |
| 9 | 市盈率 | 腾讯 `pe` | `5.39` | 保留，标明 TTM |
| 10 | RSI(14) | 后端 `setdefault("rsi14", 50.0)` | **恒 50.0** | **删**（假数据；全市场真算需 5000 次 K 线） |
| 11 | 信号 | 后端 `setdefault("signal", "hold")` | **恒「观望」** | **删**（同上） |
| 12 | 更新时间 | 前端 `now()` | 每行 = 渲染时刻 | **删**（页面顶部已有行情时效徽标） |

> 后端实测返回体（3 只样本）：
> `{amount, change_pct, high, low, open, prev_close, price, volume, pe, turnover_rate, vol_ratio, rsi14:50.0, signal:"hold", symbol, name}`
> 也就是说：**换手率 `turnover_rate`、量比 `vol_ratio` 已经在返回体里了，前端一直没用。**

---

## 2. 设计原则

1. 一眼回答四个问题：**涨没涨**（价/幅/额）、**多大量**（量/额/换手/量比）、**贵不贵**（PE）、**有没有异动**（振幅/量比）。
2. 每个格子必须有真数据源。宁可少一列，不摆恒空、恒常数列。
3. 数字右对齐 + `tabular-nums`，刷新时不跳动。
4. 红涨绿跌（A股口径），零值用 `--flat` 灰。
5. `table-layout: fixed` 锁列宽，避免 30s 刷新时列宽抖动。
6. 缺失一律 `—`，**不写 0**（退市股成交额为 0 与"没取到"必须区分）。

---

## 3. 字段方案

### 3.1 三档列集

| 档位 | 列数 | 适用 | 列清单 |
|---|---|---|---|
| 精简 | 9 | 笔记本 / 窄窗口（<1440） | 代码、名称、最新价、涨跌幅、成交额、振幅、换手率、量比、市盈率 |
| **标准（默认）** | **14** | 桌面主用 | 精简 + 涨跌额、今开、最高、最低、成交量 |
| 专业 | 17 | 盯盘（横向滚动） | 标准 + 总市值、流通市值、市净率 |

### 3.2 标准档列定义（默认落地）

| # | 列名 | 接口字段 | 来源 | 单位/格式 | 示例 | 可排序 |
|---|---|---|---|---|---|---|
| 1 | 代码 | `symbol` | stock_names | 6 位字符 | `000001` | ✓ |
| 2 | 名称 | `name` | 新浪 | 文本 + 标记 | `平安银行` | ✓ |
| 3 | 最新价 | `price` | 新浪 | 2 位小数 | `12.07` | ✓ |
| 4 | 涨跌幅 | `change_pct` | 新浪 | 百分比，带符号 | `+2.38%` | ✓ |
| 5 | 涨跌额 | `price - prev_close` | 计算 | 2 位小数，带符号 | `+0.28` | ✓ |
| 6 | 今开 | `open` | 新浪 | 2 位小数 | `11.76` | ✓ |
| 7 | 最高 | `high` | 新浪 | 2 位小数 | `12.10` | ✓ |
| 8 | 最低 | `low` | 新浪 | 2 位小数 | `11.70` | ✓ |
| 9 | 成交量 | `volume` | 新浪（股） | 万手 / 亿手 | `21.9万手` | ✓ |
| 10 | 成交额 | `amount` | 腾讯 `turnover` | 万 / 亿 | `26.24亿` | ✓ |
| 11 | 振幅 | `(high-low)/prev_close` | 计算（腾讯 `amplitude` 兜底） | 百分比 | `3.39%` | ✓ |
| 12 | 换手率 | `turnover_rate` | 腾讯 | 百分比 | `1.13%` | ✓ |
| 13 | 量比 | `vol_ratio` | 腾讯 | 2 位小数 | `1.91` | ✓ |
| 14 | 市盈率(TTM) | `pe` | 腾讯 | 1 位小数 / `亏损` | `5.39` | ✓ |

专业档追加（腾讯侧已解析，后端未透传）：

| # | 列名 | 字段 | 示例 |
|---|---|---|---|
| 15 | 总市值 | `mkt_cap` | `2341亿` |
| 16 | 流通市值 | `circ_mc` | `2340亿` |
| 17 | 市净率 | `pb` | `0.62` |

### 3.3 列宽预算（`table-layout: fixed`）

`代码 64 | 名称 92 | 最新价 68 | 涨跌幅 74 | 涨跌额 68 | 今开 62 | 最高 62 | 最低 62 | 成交量 80 | 成交额 84 | 振幅 62 | 换手率 64 | 量比 52 | 市盈率 66` ≈ **960px**，加 padding 后 ~1020px，
在 1280（可用 ~1000）刚好，1440+ 有余量。**结论：标准档不需要横向滚动**，专业档需要（并冻结前两列）。

### 3.4 名称标记规则

| 场景 | 识别 | 展示 |
|---|---|---|
| ST / *ST | 名称含 `ST` | 名称前红点 + tooltip「风险警示，涨跌幅限 ±5%」 |
| 退市整理 | 名称含 `退` | 名称灰 + tooltip「退市整理期」 |
| 新股首日 | `prev_close == price` 且 `volume>0` 且无昨收 | 涨跌幅显示 `—`（不写 +0.00%） |
| 停牌 | `price == 0`（后端已过滤） | 行不出现（保持现状） |
| 数据缺失 | 字段 `null` | `—`，颜色 `--text3` |

### 3.5 涨跌着色规则（A股口径）

| 条件 | 颜色 | 适用列 |
|---|---|---|
| `> 0` | `--up`（红） | 最新价、涨跌幅、涨跌额、振幅 |
| `< 0` | `--down`（绿） | 同上 |
| `= 0` | `--flat`（灰） | 同上 |
| 其他 | `--text2` | 今开、最高、最低、量、额、换手、量比、PE |

> 市盈率负值 → 显示「亏损」灰字（现逻辑保留）；`pe == null` → `—`。

---

## 4. 后端改动清单（`core/data_service.py`）

| 字段 | 现状 | 改动 |
|---|---|---|
| `amplitude` 振幅 | 腾讯 `fetch_tencent_quotes` 已解析（`vals[43]`），`get_stock_quotes` 未透传 | 在补齐块里加 `q["amplitude"] = b.get("amplitude")` |
| `mkt_cap` / `circ_mc` | 已解析（`vals[44]/[45]`，元） | 同上透传 |
| `pb` 市净率 | 已解析（`vals[46]`） | 同上透传 |
| `limit_up` / `limit_down` | 已解析（`vals[47]/[48]`） | 同上透传（二期做涨跌停着色用） |
| `amount` 成交额 | 新浪 `parts[9]` 未解析，靠腾讯补 | 可不动（腾讯已有）；若想省一次请求，解析 `parts[9]` |
| 报价日期时间 | 新浪 `parts[30]/[31]` 未解析 | 二期：做成表头统一「行情时间」，替掉每行时间戳 |

改动量：**≈6 行**（全部在 `get_stock_quotes` 的 tencent enrich 块内），不动接口签名，前端零兼容问题。

---

## 5. 前端交互设计

| 项 | 方案 |
|---|---|
| 默认视图 | `let _stockViewMode = 'table'`（一行改动）；`renderQuoteTable()` 已有 table 分支 |
| 视图切换 | 「实时 / 五日 / 列表」三态胶囊 → 改为「卡片 / 表格」两态；K 线模式（分时/五日）跟着卡片模式走 |
| 表头排序 | 点击切换：降序 → 升序 → 取消。表头右侧 `▼/▲`。**一期只排当前页（前端 sort）** |
| 列冻结 | `代码`+`名称` `position: sticky; left: 0/64px`；专业档横向滚动时保持可见 |
| 行点击 | 进 K 线详情（现有逻辑不变） |
| 行内操作 | 右侧悬浮「+ 加自选」（卡片模式现在有，表格模式没有，补齐） |
| 分页 | 保留上一页/下一页，`pageSize` 100 → **50**（14 列 × 50 行 = 一屏半，翻页成本更低） |
| 表头说明 | 复用现有 `.qth` tooltip 机制，新增列也要有 `data-tip` |
| 空/错态 | 后端离线 → `tbody` 显示「行情获取失败」；单只缺失 → `—` |

### 排序为什么只做当前页

全市场 5008 只，现有通道是**按页拉**（新浪 200 只/批 ≈ 26 批）。
- 东财 clist 一次可拿全市场 + 服务端排序，但**本机直连 `push2.eastmoney.com` 已被断开**（实测 `RemoteDisconnected`，与后端「东财接口部分网络被封」注释一致）。
- 拉全量新浪排序 ≈ 26 次请求，首次 5~8s，虽有 5s 缓存但每次轮询都要付这个成本。

→ 一期：前端排当前页（0 成本）。二期若真要全市场排序，得先把数据通道换掉（评估 zzshare/东财镜像），单独排期。

---

## 6. 验收口径

1. A股 tab 打开 → 直接是表格，不再先出卡片墙。
2. 14 列全部有值（新股/退市/亏损按 §3.4 §3.5 处理），**不存在恒空或恒常数列**。
3. 涨跌幅正红负绿零灰；所有数字右对齐、等宽字体，30s 刷新时列宽不跳。
4. 点任意表头 → 首点降序、再点升序、三点取消，行序与数值一致。
5. 点行 → 进 `view-detail`，`detail-symbol` 与所点行代码一致。
6. 1280 宽无横向溢出；专业档允许横向滚动且前两列冻结。
7. 控制台零报错（CDP 探针 `errs: []`）。

---

## 7. 已定决策（2026-11-15 拍板）

| 项 | 决定 |
|---|---|
| 默认档位 | **专业 17 列**（另可切前精简 9 / 标准 14，选择存 localStorage `finacal_stock_tier`） |
| 每页行数 | **50** |
| 视图胶囊 | **「卡片 / 表格」两态**，默认表格；分时/五日 K 线收进卡片模式（卡片固定画分时） |
| 专业档三列 | 做（总市值 / 流通市值 / 市净率） |
| 列配置 | 不做「列设置」下拉，三档写死（先跑起来，将来要自定义再加） |

---

## 8. 实现记录（v1 已落地）

| 文件 | 改动 |
|---|---|
| `system/finacal/backend/core/data_service.py` | `get_stock_quotes` 的 tencent enrich 块补透传 `amplitude / mkt_cap / circ_mc / pb / limit_up / limit_down` |
| `app/finacal/static/modules/market.js` | 默认 `table` + 档位 `pro`；新增 `_A_COLS`（17 列定义）、`_A_TIERS`、`_renderAHead`、`_aRow`、`_lazyRow`、`_sortRows`、`_toggleSort`、`setStockTableTier`；`renderAStockList` 重写；`renderMarketQuotes` 还原老 12 列表头；卡片 sparkline 固定分时 |
| `app/finacal/static/modules/state.js` | `aStockPageSize: 100 → 50` |
| `app/finacal/static/app.js` | 导出 `setStockTableTier` 到 window（inline onclick 用） |
| `app/finacal/index.html` | 视图胶囊改「卡片 / 表格」；新增 `#table-tier` 三档按钮；`?v=` → 20261115c |
| `app/finacal/static/style.css` | `.q-fixed`（fixed 布局 + 前两列 sticky）、`.q-code/.q-name/.q-dim/.q-loss`、`.table-tier/.tier-btn`、`.page-btn`、≤1440 工具栏收紧 |

### 实测（1600 / 1920 / 1280 三档，CDP 探针）

- 表头 17 列、表体 50 行；首行 `000001 平安银行 12.07 +2.38% +0.28 11.76 12.10 11.70 218.94万手 26.24亿 3.39% 1.13% 1.91 5.39 2342.27亿 2342.29亿 0.49`。
- 排序三态：点「涨跌幅」→ 降序 `国华退 +10.87%` 置顶 → 再点升序 `深物业A -10.02%` 置顶 → 三点回到原始顺序。
- 档位：精简 9 列 / 专业 17 列切换正常，行内容随列集变化。
- 宽度：1920 时表宽=容器宽（不滚）；1280 时表 1233 / 容器 1010 → 横向滚动，前两列 `left: 0 / 64px` 冻结生效（scrollLeft=223 时仍贴左边）。
- 卡片模式：`#stock-grid` 显示、表格隐藏、档位条隐藏、50 张卡。
- 港股：表头自动还原为老 12 列。**注意港股行情本身取不到**（东财 clist 被墙，属既有问题，不在本次范围）。

### 已知遗留

1. 排序只作用于当前页（跨页排序需要换数据通道，见 §5 说明）。
2. 港股/期货行情页依赖东财 clist，本机网络下恒为「暂无数据」——要修得单独换源。
3. 表头 tooltip 在横向滚动时仍可能被 `.table-wrap` 裁掉（老问题）。

---

## 9. v2：全市场排序 / 板块字段 / 近7日（2026-11-15 追加）

v1 的排序只能排「当前页 50 只」。这版把排序搬到服务端，并补了两个此前没有的字段。

### 9.1 数据通道

| 用途 | 接口 | 说明 |
|---|---|---|
| 全市场排行（排序 + 分页 + 板块） | 新浪 `Market_Center.getHQNodeData` | `sort` / `asc` / `page` / `num` / `node` 全部服务端参数，一次请求即一页，顺带 PE/PB/换手/市值 |
| 板块股票数（翻页用） | 新浪 `Market_Center.getHQNodeStockCount` | 缓存 1 小时 |
| 近 7 日涨幅 | 腾讯 `proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get` | 前复权日线，16 路并发，当日缓存 |

被否掉的两条路：

- **东财 `push2.eastmoney.com/api/qt/clist/get`**：本机直连被 `RemoteDisconnected` 断开（带不带 UA/Referer 都一样），放弃。
- **腾讯 `web.ifzq.gtimg.cn/appstock/app/fqkline/get`**：现在会 302 到 `waf.tencent.com` 拦截页，`json.loads` 拿到的是 HTML。改走 `proxy.finance.qq.com/ifzqgtimg/...`，返回结构（`data.<sym>.qfqday`）一致。

`num` 上限 100（传 500/1000 都只回 100 条），前端每页 50，够用。

### 9.2 新增两列

| 列 | 宽度 | 取值 | 排序范围 |
|---|---|---|---|
| 板块 | 56px | 代码前缀判定：沪主板 60x / 深主板 000,001,002,003 / 创业板 300,301 / 科创板 688,689 / 北交所 8,4,920 | 页内 |
| 近7日 | 68px | 近 7 个交易日累计涨幅（前复权收盘 `(末-首)/首`），`…` = 计算中，`—` = 新股/数据不足 | 页内 |

专业档因此从 17 列变 **19 列**（精简 10 列、标准 14 列）。

### 9.3 排序分工

| 交给服务端（排全市场 5578 只） | 只能排当前页（接口没这字段） |
|---|---|
| 代码 / 名称 / 最新价 / 涨跌幅 / 涨跌额 / 今开 / 最高 / 最低 / 成交量 / 成交额 / 换手率 / 市盈率 / 总市值 / 流通市值 / 市净率 | 板块 / 振幅 / 量比 / 近7日 |

页内排序列的表头右下角有一个小直角标记，tooltip 写「仅当前页」。点「近7日」时会先把当前页 50 只的日 K 拉回来再排（否则整列 null，点了没反应）。

排序键统一用**列 id**（`pct`/`amount`/`mcap`…），后端 `_SINA_SORT` 按同一套 id 映射到新浪字段。v1 里前端传 `change_pct`、后端认 `pct`，点表头其实一直没反应 —— 这版修掉了。

### 9.4 板块筛选条

`#board-tabs`：全部 A 股 / 沪主板 / 深主板 / 创业板 / 科创板 / 北交所。

- 表格模式：走服务端 `node`，选中后**排序与分页都在该板块内成立**（创业板 1411 只、29 页）。
- 卡片模式：按代码前缀本地过滤（`_boardOf`，与后端 `board_of` 同一套规则）。
- 只在「全量 A 股」scope 下显示。

### 9.5 实现记录

| 文件 | 改动 |
|---|---|
| `core/data_service.py` | 新增 `_SINA_RANK_URL/_SINA_COUNT_URL/_BOARD_NODE/_SINA_SORT/_SINA_SORT_DEFAULT`、`board_of`、`_rank_item`、`fetch_a_stock_board_count`、`fetch_sina_rank`、`enrich_vol_ratio`、`_tencent_kline_prefix`、`_range_one`、`fetch_range_change`；`get_stock_quotes` 加 `sort/order/board` 参数，`scope=all` 走排行通道 |
| `routes/market.py` | `/api/quotes` 接 `sort/order/board`；新增 `/api/quotes/range`（codes + days，最多 120 只） |
| `modules/data.js` | `loadQuotes` 追加 sort/order/board；新增 `loadRange7`；加请求序号 `_quoteSeq`，慢响应不许盖新响应 |
| `modules/market.js` | `_A_COLS` 加 板块/近7日；排序键改列 id；`_toggleSort` 服务端/页内分流；`setStockBoard`；`_pageCodes`；`_paintSortInd`；`_setBusy`；`_syncStickyOffset`（冻结列偏移按实测列宽写 `--q-c0w`） |
| `modules/state.js` | 加 `aStockSort / aStockOrder / aStockBoard / range7` |
| `app.js` | 导出 `setStockBoard` |
| `index.html` | 新增 `#board-tabs`；`?v=` → 20261115g |
| `style.css` | `.board-tabs/.board-btn`、`.q-board.b-*` 五色板块标、`.q-d7-td`、`th.q-local::after`、`.q-loading` |

### 9.6 实测（CDP 探针 `tools/_probe_finacal_a.js`）

| 步骤 | 结果 |
|---|---|
| 首屏 | 19 列 / 50 行 / 全量 5578 支 / 112 页；首行 `000001 平安银行 深 12.07 +2.38% … 近7日 +2.81%` |
| 点「涨跌幅」 | `pct▼`，首三行 `+20.01% +19.85% +17.58%`（全市场，不是当前页） |
| 再点 | `pct▲`，首三行 `-16.22% -14.64% -14.15%` |
| 点「创业板」 | 1411 支 / 29 页，首三行 `300806 / 300903 / 301716`，板块标全为「创」 |
| 点「近7日」 | `d7▼`，首三行 `+17.23% +13.34% +8.78%` |
| 回「全部 A 股」 | 5578 支 / 112 页 |

布局：1600 宽无横向滚动；1280 宽表 1357 / 容器 1010 → 横滚 347px，前两列冻结（`scrollLeft=300` 时仍贴左）；工具栏 53px、板块条 38px、行高 32px；表头文字无裁切（Range 实测）。

### 9.7 已知限制

1. **卡片模式与表格模式名册不同源**：卡片用本地 `stock_names`（5008 只），表格用新浪全市场（5578 只）。所以同一筛选下数量会差几百只（创业板 1414 vs 1411）。要对齐得把卡片也改成服务端分页，属于另一件事。
2. 服务端排一次要一次网络往返，冷启动 1.7～2.5s（新浪排行 + 腾讯补量比）。期间表格降透明（`.q-loading`），但没有进度百分比。
3. 近7日只能页内排序：全市场 5500 只 × 日 K 算不起。

---

## 10. v3：去掉分页 · 表格铺到底 · 滚动加载（2026-11-15）

问题：表格底部空一大块，50 行看完要点「下一页」，翻页把注意力切断。

### 10.1 布局：让表格吃掉剩余高度

原来是 `.view { height: calc(100vh - nav - foot - 150px) }`，那个 `150px` 是给顶部几条横栏预留的估算值，
预留多了就成了底部白块。

```css
.main { display: flex; flex-direction: column; }   /* 纵向排 */
.view { flex: 0 0 auto; }                          /* 其它视图仍按自己的 calc 高度 */
#view-market { flex: 1 1 auto; height: auto; min-height: 360px; }
.table-wrap.full-table { flex: 1; min-height: 0; } /* 不给 min-height:0 会被内容撑破 */
```

实测（1600×1000 / 1280×800）：表格底边到页脚 **22px**（正好是 `.main` 的下 padding），`main` 不再产生滚动条。

### 10.2 滚动加载

- 去掉「上一页/下一页」，计数改成 `全量共 5578 支 · 已加载 150`。
- `#stock-table-wrap` 滚到距底 200px → `loadMoreAStock()` 再拉一页（50 条）接在后面。
- `loadQuotes` 新增 `append` 选项：按代码去重后 concat，避免页边界重叠出现重复行。
- 一屏没填满（`scrollHeight - clientHeight < 120`）自动再拉一页，别让底部留白。
- DOM 上限 **1500 行**，到顶后计数提示「到上限 1500（用搜索或板块筛选缩小范围）」。
- 换排序 / 换板块 → `aStockPage` 归 1、`scrollTop` 归 0。
- 表头 `th` 改 `position: sticky; top: 0`（几百行不吸顶没法看）。

实测：滚到底 3 次 → 50 → 100 → 150 → 199 行；`scrollTop=3000 / scrollLeft=260` 时表头贴顶（delta 1px）、
前两列仍冻结（delta 1px / 65px）。

### 10.3 顺带修的两处

| 问题 | 处理 |
|---|---|
| 近7日一页只算 50 只，滚动加载到 300 行后后面全是「—」 | `loadRange7` 按 100 个代码一批串行发（后端单次上限 120），并把服务端没回的记 null |
| 卡片模式的 `aStockPage` 会被表格的滚动页码带跑 | 切到卡片时 `aStockPage` 归 1 |

### 10.4 ~~卡片模式为什么不改滚动加载~~（v4 已推翻）

~~每张卡要画一张 ECharts 分时线，500 张就是 500 个图表实例，滚动加载必然卡。卡片保留 50 张/页的翻页按钮。~~

用户明确要求卡片也滚动加载 + 每张卡要有小 K 线，所以 v4 改成「懒绘制 + 增量追加」，翻页按钮全部删掉。

## 11. v4：卡片滚动加载 + 卡片小 K 线（2026-11-15）

### 11.1 卡片也走「滚动到底续 50 张」

- 卡片和表格共用同一份服务端行情池（`State.quotes['A股']`），计数文案一致。
- `_cardLimit` 记「打算显示多少张」，`_appendCards()` 只 `insertAdjacentHTML` 追加，不整墙重绘 ——
  重绘会把已画好的 ECharts 全销毁重建，滚动时会一顿一顿。
- `CARD_MAX = 500`（比表格的 `A_MAX_ROWS = 1500` 小），到上限提示「用搜索或板块缩小范围」。
- `_cardAutoFill()`：宽屏一屏放得下 50 张、没有滚动条时自动再要一页，否则用户以为只有 50 只。
- 🔴 去重会让服务端某页实际只多出 49 条，此时 `_cardLimit > 已画张数` 但本地池已抽干，
  必须继续问服务端（否则滚到底就卡死在 199 张）。

### 11.2 小 K 线：日 K candlestick，不是分时线

- 每张卡 60px 高，`type: 'candlestick'`，数据 `[open, close, low, high]`（ECharts 就是这个顺序），
  30 根日线；阳线 `#f85149`、阴线 `#3fb950`（A 股习惯，红涨绿跌）。
- 右上角 `日K` 角标（`.sc-ktag`）标明这不是分时。
- 懒绘制：`IntersectionObserver`（`root` = 卡片网格，`rootMargin: 240px`）只画进视口的卡；
  滚出视口 `dispose()` 并把 `dataset.drawn` 清空，滚回来重画。重绘前 `_disposeCards()` 统一销毁。

### 11.3 数据通道：批量日线接口

逐只打 `/api/kline` 会变成每屏 30~50 次上游请求（实测单只 0.8~2.1s），滚两屏就把上游打限流。

- 新增 `GET /api/kline/bars?codes=a,b,c&days=30`（`data_service.fetch_bars_batch`）：
  腾讯前复权日线 + 8→24 路并发 + 内存缓存（成功 5 分钟 / 失败 1 分钟，最多 60 个代码）。
- 实测 50 只：8 并发冷启动 9.4s → 24 并发 2.2s，热缓存 0.6s。
- 前端 `loadKlineBatch()` 一次拿一整屏，结果写回 `State.klineCache`，
  之后 `loadKline()` 直接命中缓存；批量失败的代码不写缓存，留给单只接口兜底。
- 滚动时进视口的卡片攒 60ms 合成一次批量请求（`_queueDraw`），不是一张卡一次。

### 11.4 顺带修掉的 bug：全量模式下「+ 加自选」永不显示

`buildStockCard()` 原来用 `State.stockList.some(...)` 判断是否已加自选，但全量模式下
`State.stockList` 是 5000+ 只的全名单（`loadStockList` 拉的），于是每张卡都被当成已加自选。

- 新增 `State.watchCodes`（只在 `loadStockList` / `loadWatchlistStocks` 里按 `/api/watchlist` 写）。
- `addToWatchlist()` 成功后只摘掉那张卡上的「+」，不整墙重绘；全量模式下不再往 `stockList` 里塞。

### 11.5 实测（`tools/_probe_a_cards.js` / `_probe_card_click.js`）

| 项 | 结果 |
|---|---|
| 初始卡片 | 50 张，分页按钮 0 个 |
| 滚到底 | 50 → 100 → 150 → 199 → 249（持续增长） |
| 小 K 线 | 视口内 30/30 都有 canvas；`getOption()` 确认 `candlestick`、30 根、顺序 `[open,close,low,high]` |
| 卡片尺寸 | 200×156，图高 60，`日K` 角标不越界（右边缘对齐） |
| 点卡片（K 线画布上） | 详情页打开 ✅ |
| 「+」按钮 | 全量 50 张里 49 张有（1 张是自选）✅ |
| JS 异常 | 无 |


---

## 12. 「板块」缺值修掉 + 新增「行业」列（2026-11-16）

### 12.1 现场：东财自选整列「—」

用户截图里「板块」一片空。查接口确认原因很简单：

```
/api/quotes?scope=all     → 5578 只，board 100% 有值（走新浪排行，_rank_item 里 board_of(code)）
/api/quotes?scope=emwatch → 97/97 全无 board 字段
```

「全量」走新浪排行通道，`_rank_item()` 里带了 `board_of(code)`；而自选/东财自选走的是
新浪**批量行情**（`hq.sinajs.cn`，本来就不返回板块），那个分支从来没补过 `board`，
前端 `_boardCell()` 拿不到就显示「—」。不是数据源没给，是我们自己没补。

另外 ETF 也判不出来：`board_of("513870")` / `board_of("159920")` 原来一律落到 `other`，
自选里这几只场内基金也是「—」。用户自选里混 ETF 很常见。

### 12.2 改法

后端 `core/data_service.py`：

1. `board_of()` 补场内基金：
   - `5xxxxx` → `sh_fund`（沪市 50/51/52/56/58）
   - `15xxxx / 16xxxx / 18xxxx` → `sz_fund`（深市 159 ETF / 16x LOF）
2. 自选/东财自选分支在补 `rsi14/signal/volume` 的地方顺手补 `board`：
   ```python
   for sym, q in quote_map.items():
       ...
       if not q.get("board"):
           q["board"] = board_of(sym)
   ```
   纯本地推导，不加任何上游请求。
3. `BOARD_LABEL` 加 `沪基金 / 深基金`。

前端 `market.js`：`_boardOf()` 同规则；`_BOARD_TXT` 加 `沪基 / 深基`；
`_boardCell()` 在 `q.board` 为空时按代码前缀兜底（老缓存/历史数据不至于直接「—」）。

### 12.3 「行业」列：用户问「去东财看看有没有」

东财确实有，但**不是**在行情接口里：

| 尝试 | 结果 |
|---|---|
| `push2.eastmoney.com/api/qt/clist`、`ulist.np`、`push2delay` 批量 | `RemoteDisconnected`，本机一律不通 |
| `api/qt/stock/get`（单只，f127/f100 有行业） | 通，但 6 并发 50 只要 20s，5000 只没法做 |
| 新浪行业分类（`/q/view/newSinaHy`） | 只覆盖 2997 只、分类陈旧（藏格矿业→「商业百货」），弃用 |
| **`datacenter-web.eastmoney.com/api/data/v1/get`，`RPT_F10_BASIC_ORGINFO`** | ✅ 50 只一批 1.91s，50/50 命中 |

字段：`EM2016`（三级行业「电子设备-消费电子设备-消费电子设备」，列表取二级
「消费电子设备」，完整串挂 tooltip）、`SECURITY_TYPE`（「深交所主板A股」→ 板块）、
`PROVINCE`（地域）。落盘 `system/finacal/backend/data/sector_map.json`，内存 TTL 一周。

- 接口：`GET /api/quotes/sectors?codes=...`（最多 200 只，内部 50 一批、命中缓存不发请求）
- 前端：`data.js::loadSectors()` 写 `State.sectors`；`market.js::_ensureSectors()`
  渲染后按当前页惰性拉，回来只改 `.q-ind-td[data-code]` 那一格（和「近7日」同一套做法）。
- ETF/基金东财没有行业 → 保持「—」，不编。实测东财自选首屏 50 行：42 行有行业、8 行是 ETF。

列位置：`代码 名称 板块 行业 最新价 …`，`local: true`（东财不参与排行接口，只能页内排序）。
档位改成 lite 10 / std 15 / pro 20 列，档位按钮 title 一并更新。

### 12.4 列宽：加一列不能把 1440 挤爆

`table-layout: fixed` 下表宽 = 各列 w 之和，1440 窗口内容区只有 1170px：

| | 表宽 | 横向溢出 |
|---|---|---|
| 加行业列前 | 1352 | 182 |
| 加行业列（92px）后 | 1454 | 284 |
| 把名称/成交量/成交额/总市值/流通市值/行业各让几 px | 1392 | 222 |

1920 窗口下 1650px 内容区正好铺满（溢出 1px）。1280 本来就横向滚动（1010 视口），
表头和前两列 sticky，横滚仍能看清代码/名称。

### 12.5 卡片模式：补一枚板块角标

卡片原来没有任何板块信息。头部加 `.sc-tag`（`沪/深/创/科/北/沪基/深基`，
样式与表格 `.q-board` 同一套 id 但更小一号），名称 title 带行业（`平安银行 · 银行`）。
实测 50 张卡：header 高度仍是 20px，角标无溢出、名称未挤窄。

### 12.6 实测（`tools/_probe_industry_col.js`）

| 项 | 东财自选 | 全量 A 股 |
|---|---|---|
| 板块「—」 | 2（都是行情还没回来的 lazy 行，非板块缺失） | 0 |
| 行业填充 | 42/50（另 8 只 ETF 东财无行业，显示「—」） | 50/50 |
| 待回填「…」残留 | 0 | 0 |
| 点「行业」表头 | 页内降序生效，计数条显示「按行业降序（页内）」 | — |
| 表宽 / 溢出（1440） | 1392 / 222 | 1392 / 222 |
| JS 异常 | 无 | 无 |

截图：`outputs/finacal_industry_col.png`、`outputs/finacal_industry_cards.png`、
`outputs/finacal_industry_col_1920.png`、`outputs/finacal_industry_col_1280.png`。

### 12.7 补丁：ETF 的行业 + 5xxxxx 前缀发错交易所（2026-11-16 23:3x）

用户二次反馈「有的没值啊」——红框圈的正是 513870 / 159320 / 159920 / 513170 四只 ETF 的「行业」格。

**根因一：F10 不覆盖基金。** `RPT_F10_BASIC_ORGINFO` 是股票基础资料，ETF 一条都查不到。
基金有更合适的字段：**它跟踪的指数**。天天基金基本信息接口（`fundmobapi.eastmoney.com`
`/FundMNewApi/FundMNNBasicInformation?FCODE=`）返回：

| 代码 | FTYPE | INDEXNAME | 列表显示 |
|---|---|---|---|
| 513870 | 指数型-海外股票 | 纳斯达克100指数 | 纳斯达克100 |
| 159920 | 指数型-海外股票 | 恒生指数 | 恒生 |
| 159320 | 指数型-股票 | 恒生A股电网设备指数 | 恒生A股电网设备 |
| 513170 | 指数型-海外股票 | 恒生中国央企指数 | 恒生中国央企 |

- `ind` = INDEXNAME 去掉尾部「指数」（指数基金看的就是这个）；没有指数的主动型基金退到 FTYPE 后段。
- `ind_full` = 「指数型-海外股票 · 跟踪 恒生指数」，挂 tooltip。
- 只对基金代码段（`5/15/16/18`）发请求 —— `000001` 在基金里是「华夏成长混合」，
  拿股票代码去查会张冠李戴。
- 6 路并发；确认是这只基金但确实没有类型/指数时**存一条空值**（`ind: ""`），
  免得每次翻页重查，前端照样显示「—」。

**根因二（顺手挖出来的真 bug）：`_sina_prefix` 把 5xxxxx 只认了 51/58。**

```python
# 改前：只有 51/58 归沪市
if s.startswith(("60", "68", "51", "58", "11", "13", "9")):
# 改后：整个 5xxxxx 都是沪市场内基金（50/51/52/56/58）
if s.startswith(("60", "68", "5", "11", "13", "9")):
```

`560390 电网设备ETF易方达`、`520920 恒生科技ETF天弘` 被拼成 `sz560390` 发出去，
新浪原样回空串 → 这两行连价格都没有，整排「—」（之前统计「自选有值率 97%」就是它掉的那 3%）。
修完东财自选 889 只里 888 只有行情，剩 `400232`（老三板）新浪 `sz400232`/`bj400232` 都返回空，
属数据源没有，保留「—」。

**根因三：点「行业」表头会拉整份名单。** `_toggleSort` 原来用 `_pageCodes()`，在东财自选下
返回的是 889 只全名单 → 5 批 ≈ 40s 才排完。新增 `_renderedCodes()`（读 `#quote-tbody tr[data-symbol]`），
页内排序只补表格里已经渲染出来的那些行；没渲染时才回落到 `_pageCodes()`。

**复测（1440，东财自选首屏 50 行）**

| 项 | 改前 | 改后 |
|---|---|---|
| 无行情 lazy 行 | 2 | 0 |
| 板块「—」 | 2 | 0 |
| 行业「—」 | 8 | 0 |
| 行业填充 | 42/50 | **50/50** |
| 8 只基金的行业 | 全是「—」 | 纳斯达克100 / 恒生A股电网设备 / 恒生 / 恒生中国央企 / 恒生科技 / 中证全球中国教育主题人民币 |
| 点「行业」表头 | 拉 889 只 ≈ 40s | 只补当前 50 行 |

---

## 13. 表头菜单（筛选 / 说明 / 升序 / 降序）+ 类型、性质两列（2026-11-17）

### 13.1 表头点击不再是「直接排序」

原来点表头三态排序（降序→升序→取消），没法筛选、看不到完整说明。现在点表头弹一个菜单，
贴着表头下沿出现（`position: fixed` 按 `getBoundingClientRect` 定位，横向滚动不会飘）：

```
┌ 行业  页内排序/筛选                × ┐
│  [⏷筛选]  [?说明]  [↑升序]  [↓降序]  │
│  （点 ? 展开完整字段说明）           │
│  （点 ⏷ 展开筛选面板）               │
└──────────────────────────────────────┘
```

- 再点同一列 = 收起；点别处 / Esc = 收起；`mousedown` 捕获阶段判断，点表头本身不算「点别处」。
- 排序走原来的 `_setSort(id, dir)`：全市场列交给服务端（新浪排行），计算列只排当前页。

### 13.2 筛选：两套面板，按列的取值数量自动选

| 列类型 | 面板 | 例子 |
|---|---|---|
| 取值少（类型/性质/板块；去重 ≤30） | 勾选列表 + 数量 | 类型 → 股票 42 / 场内 ETF 8 |
| 数值列（价、涨跌幅、PE、市值…） | 运算符（`>= <= > < =`）+ 数值 | 市盈率 `<=` 20 |
| 取值多或文本（行业、名称） | 「包含…」输入框 | 行业含「半导体」 |

- 🔴 **筛选只作用在「已加载的行」上**：新浪排行接口只认固定字段，不支持任意条件。
  所以计数条会写清「共 889 支 · 已加载 250 行 · 筛选 类型=场内 ETF → 14 行」，
  不会假装是全市场筛选；表格右上角那枚「页内」也是这个意思。
- 表头有筛选时右上角挂一个 5px 圆点（`.has-filter`），避免「怎么只剩这么几行」。
- 计数条给「清除筛选」链接；筛出 0 行时表格里的空态也给一个清除入口。
- 卡片模式共用同一份 `_filters`（`_cardPool()` 里过一遍），切过去不会两种看法。

### 13.3 新增「类型」列：股票 / ETF / LOF

纯代码段判定，零请求：

| 代码段 | 类型 |
|---|---|
| `51/52/56/58` + `159` | ETF（场内） |
| `50`、`15`(非159)、`16`、`17`、`18` | LOF / 封基 |
| 其余 | 股票 |

### 13.4 新增「性质」列：T+0 / T+1

规则有依据，不是猜的：

- **A 股股票**（沪深主板/创业板/科创板/北交所）→ 一律 **T+1**。
- **场内基金**看东财基金类型（`FTYPE`，走 `/api/quotes/sectors` 一起取回，本轮新增字段）：
  - 货币型 / 指数型-固收（债） / 指数型-海外股票（跨境QDII） / 指数型-其他（黄金、商品）→ **T+0**
  - 指数型-股票 / 股票型 / 混合型 → **T+1**
- 没取到 `FTYPE` 就显示「—」，不硬猜。悬停给出依据，例如
  「指数型-海外股票·当日可回转」「指数型-股票·当日买入次日可卖」。

实测（东财自选首屏 50 行）：类型 股 42 / ETF 8；性质 T+1 44 / T+0 6，
T+0 的正是 513870(纳指)、159920(恒生)、513170(恒生央企)、520920(恒生科技) 这四只跨境 ETF。

### 13.5 🔴 缓存字段升级要把老缓存判过期

`FTYPE` 是新加进 `sector_map.json` 的字段，而这份缓存 TTL 是一周 —— 老条目里没有 `ftype`，
用户会有一周拿不到「性质」依据。`_fresh()` 里加了：

```python
if hit and (time.time() - hit[1]) < _SECTOR_TTL and "ftype" in (hit[0] or {}):
    return hit[0]
```

加字段时同步加这条判断（或直接删 `sector_map.json` 重新预热）。

### 13.6 实测（`tools/_probe_th_menu.js`，1440）

| 项 | 结果 |
|---|---|
| 列 | 代码 名称 板块 行业 **类型 性质** 最新价 …（pro 22 列） |
| 点「行业」表头 | 菜单出现在表头正下方（left 449 / top 223 / 176px 宽） |
| 菜单项 | 筛选 ⏷ / 字段说明 ? / 升序 ↑ / 降序 ↓ |
| 点 ? | 展开完整说明文字 |
| 类型筛选 | 勾「场内 ETF」→ 14 行，表头圆点出现，计数条「筛选 类型=场内 ETF → 14 行」 |
| 清除筛选 | 行数回到 200（自动续加载），圆点消失 |
| 行业文本筛选 | 「包含 半导体」→ 10 行 |
| 菜单降序 | 行业列按拼音降序，`sorted` 类与 ▼ 都在 |
| JS 异常 | 无 |

截图：`outputs/finacal_th_menu.png`、`finacal_th_filter.png`、`finacal_th_filtered.png`。

---

## 14. 今日涨停板改成整页表格（2026-11-17）

### 14.1 之前是什么，为什么不对

涨停板原来走 `features.js::toggleFeaturePanel('limit_up')`，和数据页的「热门板块 / 明日推荐 / 板块气泡」
挤在同一个 `#feature-panel` 浮层里：表头一行 + `max-height:340px` 的小表格，8 列，
一屏只放得下 9 行 —— 45 只涨停股要滚三次，还压着下面的行情表。
用户要求「要和其他 tab 一样展示表格全页」。

### 14.2 现在是一个 scope，不是浮层

| | 之前 | 现在 |
|---|---|---|
| 按钮 | `.feat-btn[data-feat=limit_up]` → `toggleFeaturePanel()` | `.scope-pill[data-scope=limit_up]` → `switchAStockScope('limit_up')` |
| 状态 | `FeatureState.active` | `State.aStockScope` |
| 容器 | `#feature-panel`（340px 浮层） | `#limitup-panel`（吃满 `#view-market`） |
| 互斥 | 手动 `closeFeaturePanel()` | `#view-market.lu-mode` + CSS `!important`（同红利股 `div-mode` 那套） |
| 刷新 | 点开关才拉 | 进 tab 拉一次（缓存秒开）+ 交易时段 60s 自动刷 + 再点 tab 强制刷 |

`#view-market` 是固定高度的 flex 列且自身不滚动，所以面板自己 `flex:1; min-height:0`
并在 `.lu-table-wrap` 内部滚 —— 表格底边到页脚只剩 22px（`--main` 的 padding），没有白块。

### 14.3 列（10 列）

代码 / 名称 / **板块** / 最新价 / 涨幅 / **封板时间** / **连板** / **开板次数** / 成交额 / 流通市值

- 板块同行情表规则由代码前缀推（`_luBoardOf`），沪主板/深主板/创业板/科创板/北交所。
- 连板 ≥2 的行给 `inset 3px` 红左边条，一眼挑出接力票；`zbc=0`（首板）显示 1，不显示 0。
- 统计行：共 N 只 / 最高连板 / 一字板（`fbt ≤ 09:30` 且 `open_count=0`）/ 开板只数。

### 14.4 排序

点表头升序、再点降序（`▲/▼` 在表头右侧）。数值列按数值排（别用字符串：
"13" 和 "9" 按字符串会反），文本列 `localeCompare`。默认 `fbt` 升序 —— 封板越早越强。
说明行跟着排序走：`13:30:25 抓取 · 按连板降序`（抓取时间不随重画变）。

### 14.5 三个踩过的坑

1. **服务端行情轮询不认 `limit_up`**
   `startQuotePolling()` 每 5s 用 `State.aStockScope` 去 `loadQuotes()`，
   `limit_up` 不在它的分支里 → 会按自选去拉，把 `State.quotes['A股']` 洗掉。
   现在轮询里遇到 `limit_up` 直接 `return`，改成 60s 自己 `showLimitUpPage()`（服务端本来就是 60s 缓存）。
2. **重画会吃掉点击**
   60s 轮询每次 `innerHTML` 重建 tbody，鼠标按下和抬起之间行节点被换掉 → `click` 丢失
   （探针里表现成「点行不开详情」，复现 1/3）。现在先算数据指纹（symbol:price:pct:zbc:fbt:open_count），
   没变就完全不动 DOM。
3. **`init()` 是异步的**
   探针在 `init()` 还没跑完时 `switchMarket('A股')`，随后 `init()` 末尾的
   `switchFeature('overview')` 会把行情视图藏掉 → 点击时按钮宽 0。等 3.5s 再切。

### 14.6 实测（`tools/_probe_limitup_full.js`，1440×900 / 1280×800 各跑一遍）

| 项 | 1440 | 1280 |
|---|---|---|
| 面板 / 视图高度 | 718 / 772（0.93） | 618 / 672（0.92） |
| 表格底到页脚 | 22px | 22px |
| 列数 / 行数 | 10 / 45 | 10 / 45 |
| 行情表、卡片网格、搜索栏 | 全部 `display:none` | 同 |
| 旧浮层 `#feature-panel` | `none` | `none` |
| 表头吸顶 | `position: sticky` | 同 |
| 横向溢出 | 无（表宽 1170 / 容器 1172） | 无（1010 / 1012） |
| 点连板表头 | 升序首行 1 ▲ → 降序首行 13 ▼ | 同 |
| 点行 | 开详情（广百股份），返回后整页还原 | 同 |
| 切东财自选 | lu-mode 去掉、面板收起、行情表回来、胶囊高亮跟着走 | 同 |
| 切回涨停板 | 1.06s（命中前端缓存） | 1.05s |
| 在整页里点「热门板块」 | 整页收起、回全量、小面板接管（100 行） | 同 |
| JS 异常 | 无 | 无 |

截图：`outputs/finacal_limitup_full.png`、`finacal_limitup_sorted.png`、`finacal_limitup_back.png`。

---

## 15. 涨停板 UI 对齐 A 股表格（2026-11-17 傍晚）

用户反馈：「字段在现有基础上对齐前面的 tab，整体 UI 对齐统一下」。原来这一页是自己另造的一套外观
（带边框阴影的卡片头 + 4 个统计胶囊 + 12px 小表格 + 82/112px 宽列 + `lu-board` 自制板块标），
切过来像换了个软件。

### 15.1 逐项对齐

| 元素 | 之前 | 现在 | 依据 |
|---|---|---|---|
| 头部条 | `.lu-head` 卡片（border+shadow+圆角 12） | 套 `.market-toolbar`（同一根 `--bg2` 色带 + `border-bottom`） | 和 A 股搜索栏同一条带 |
| 统计 | 4 个 `.lu-chip` 胶囊 | 一行文案 `#lu-count` | 照 `#market-count`：「xx共 N 支 · 已加载 M · 按xx降序」 |
| 按钮 | `.btn-sm` 灰按钮 | 普通 `<button>`，吃 `.market-toolbar button`（accent） | 和「搜索」按钮一致 |
| 表格 | `quote-table small q-fixed` | `quote-table q-fixed` | 去掉 small，行高才对齐 |
| 行高 | 36（small 的 7px 10px） | **36**（q-fixed 的 8px 12px）实际与 A 股同为 36 | 实测两表 rowH 都是 36 |
| 表头高 | — | **34**，与 A 股表头同为 34 | 实测 |
| 表头字号 | 12px | **11.5px** | q-fixed 表头 |
| 表头说明 | 无 | 每列一个 `.qth[data-tip]`（纯 CSS 气泡） | A 股同款 |
| 排序箭头 | 自制 `.lu-ind`（10px） | `.sort-ind` + `th.sorted`（9px，accent） | A 股同款，语义统一 **▲=升序 / ▼=降序** |
| 板块格 | 自制 `.lu-board`，写「深主板」三字 | `.q-board.b-xx`，**只写一个字**（沪/深/创/科/北），全称挂 title | 与 A 股行情表逐像素一致 |
| 列宽 | 82/112/78/82/82/94/62/86/92/96 | **64/84/56/70/74/84/56/74/74/78** | 代码 64、名称 84、板块 56、最新价 70 直接抄 `_A_COLS` |
| 列名 | 「涨幅」 | **「涨跌幅」** | A 股叫涨跌幅 |
| 数字列 | 混用 `.up` 写死红色 | `colorClass(pct)` + `.q-dim` 次要值 | A 股同款配色语义 |

列还是那 10 个（代码 名称 板块 最新价 涨跌幅 封板时间 连板 开板次数 成交额 流通市值），
只是文案/宽度/样式换成行情表那一套。没加行业/类型/性质：涨停股恒为股票 T+1，加了是噪音。

### 15.2 顺手修掉的板块条挤压

用户圈出的那颗按钮是「北交所」：`.board-tabs` 之前是 `flex: 0 1 auto`（允许收缩），
`.board-btn` 又没有 `white-space: nowrap`，窄窗口下整行放不下时会被压成半个字、紧贴「东财自选」。
现在：

```css
.market-scope-row .board-tabs { flex: 0 0 auto; flex-wrap: nowrap; }   /* 6 颗板块不参与收缩 */
.market-scope-row .board-btn  { flex: 0 0 auto; white-space: nowrap; }
.market-scope-row .scope-pill,
.market-scope-row .top-scope-tabs .feat-btn { flex: 0 0 auto; white-space: nowrap; }
```

行宽不够时由 `#top-scope-tabs` 自己换行（它本来就是 `flex-wrap: wrap`），而不是把文字挤没。
实测 1440/1280/1180/1080 四档：每颗板块按钮恒为 44/56px，`scrollWidth === clientWidth`，无裁切。

### 15.3 实测（`tools/_probe_limitup_full.js`、`tools/_shot_ab_compare.js`、`tools/_probe_scope_row_w.js`）

| 项 | A 股表格 tab | 涨停板 tab |
|---|---|---|
| 行高 / 单元格 padding / 字号 | 36 / 8px 12px / 12px | 36 / 8px 12px / 12px |
| 表头高 / 字号 | 34 / 11.5px | 34 / 11.5px |
| 列宽（代码/名称/板块/最新价） | 64/84/56/70 | 64/84/56/70 |
| 板块标 | `.q-board` 单字 | `.q-board` 单字 |
| 「?」说明 | 有 | 10 个全有 |
| 排序箭头 | ▲/▼ `.sort-ind` | ▲/▼ `.sort-ind`（连板升 1▲ → 降 14▼） |
| 铺满 / 到页脚 | — | 0.93 视图高，表底距页脚 22px |
| JS 异常 | 无 | 无 |

对照图：`outputs/finacal_tab_a_table.png` / `outputs/finacal_tab_limitup.png`；
整页与排序图：`outputs/finacal_limitup_{full,sorted,back}.png`。

### 15.4 表头交互的对齐（→ 见 §16）

这一版只统一了外观，涨停板表头仍是「点一下直接切排序」。§16 把菜单抽成
`modules/th_menu.js` 之后，两边连交互也一致了。


---

## 16. 表头菜单组件化：A 股与涨停板共用一份（2026-11-17 晚）

### 16.1 为什么要抽

菜单原本长在 `market.js` 里，和 `_A_COLS` / `_lastRows` / `_setSort` / `_filters` 死绑：

```js
function _openThMenu(th, id) {           // 内部直接读 _A_COLS[id]、_lastRows、写 _filters
  ...
  if (act === 'apply-num') { _filters.set(id, {...}); renderAStockList(); }
}
```

涨停板想用同一款菜单，只能复制 100 行再改 6 处引用 —— 两份 UI 迟早走形（这次就是
「自己造了一套卡片头/胶囊/板块标」才被用户看出来）。所以先抽组件，再接第二处。

### 16.2 组件契约（`app/finacal/static/modules/th_menu.js`）

```js
openThMenu(th, {
  id, label, tip, hint,        // 列 id（同 id 再点 = 收起）/ 标题 / ? 文案 / 标题右侧小字
  numeric,                     // true → 数值筛选面板；false → 取值勾选（≤30 项）或「包含」
  values: Map<string, count>,  // 该列在已加载行里的取值分布
  curDir: -1|0|1,              // 点亮升/降按钮
  curFilter: {mode,...}|null,  // 回显当前筛选
  onSort(dir),                 // dir: -1 升序 / 1 降序
  onFilter(filter|null),       // null = 清除
});
closeThMenu();
```

组件只做四件事：**弹层 + 定位 + 交互 + 收集意图**。数据从哪来、排序走服务端还是页内、
筛选怎么匹配，全在调用方。菜单的「点别处 / Esc / resize 收起」也在组件里，
调用方不用再挂 document 监听（market.js 里那 6 行 listener 已删）。

### 16.3 两边的接线

| | market.js（A 股行情表） | features.js（涨停板） |
|---|---|---|
| 取值分布 | `_lastRows` + `_filterText(q,id)` | `_luRows` + `_luFilterText(it,id)` |
| 数值列 | `_NUM_COLS`（16 列） | `_LU_NUM_COLS`（6 列） |
| 排序 | `_setSort(id, dir)`（服务端 / 页内分流） | `_luSortKey/_luSortDir` + 重画 |
| 筛选 | `_filters` Map + `_applyFilters` | `_luFilters` Map + `_luMatchFilter` |
| 筛选摘要 | 计数条「筛选 类型=场内 ETF → 14 行」 | 同款，`#lu-count` 里 |
| 清除 | `#market-count .q-clear-filter` | `#lu-count .q-clear-filter`（每次重画重绑） |

🔴 **两页 `dir` 语义相反**：A 股 `dir>0` = 降序，涨停板 `dir>0` = 升序。
菜单统一发 `onSort(-1)` 表示「升序」、`onSort(1)` 表示「降序」，由各自主页翻译：

```js
// 涨停板
onSort: (dir) => { _luSortKey = id; _luSortDir = dir > 0 ? -1 : 1; }
```

照抄 A 股那行会把升降序弄反（第一次接就踩了）。

### 16.4 涨停板筛选的统计口径

`#lu-count` 里的「共 37 只 / 连板最高 14 板 / 一字板 3 / 开板 0」**始终按全部涨停股算**，
筛选只体现在尾巴上「筛选 板块=深 → 18 行」。一开始把 `maxZbc` 也按筛选后的行算，
出现「共 37 只 · 连板最高 12 板」这种自相矛盾的句子。

### 16.5 实测

`tools/_probe_limitup_full.js`（涨停板，菜单版）：

| 项 | 结果 |
|---|---|
| 点「连板」表头 | 菜单弹在表头正下方，标题「连板 · 页内排序/筛选 · ×」 |
| 四个按钮 | 筛选（漏斗 SVG 13px）/ ?（字符）/ 升序（上三角 12px）/ 降序（下三角 12px） |
| 点降序 | 首行连板 14，箭头 ▼ |
| 点升序 | 首行连板 1，箭头 ▲ |
| 点筛选（板块） | 勾选列表 深18 / 沪14 / 创4 / 北1，含「确定 / 清除」 |
| 勾「深」+ 确定 | 37 → 18 行；表头出现筛选圆点；计数条「筛选 板块=深 → 18 行 清除筛选」 |
| 点清除筛选 | 回到 37 行，圆点与链接消失 |
| ? 说明 | 展开封板时间完整释义 |
| Esc | 菜单关闭 |
| 点行 / 返回 / 切东财自选 / 切回 | 全部正常，无 JS 异常 |

`tools/_probe_th_menu.js`（A 股，重构后回归）：菜单尺寸 176px、位置 left 449 / top 223（与重构前一致），
四个图标尺寸不变，类型筛选 14 行、行业「包含 半导体」13 行、清除后回 250 行、降序箭头 ▼、无异常。

截图：`outputs/finacal_limitup_menu.png`、`finacal_limitup_filter.png`。

---

## 17. 胶囊行统一成一套 chip（2026-11-17 晚）

### 17.1 病根

`#market-scope-row` 里挤了 13 个按钮，却叠了三套互相打架的样式：

| 类 | 常态 | 选中 |
|---|---|---|
| `.board-btn`（全部/沪主板/深主板/创业板/科创板/北交所） | 白底 `--bg3`、999px、12px/400、灰字 | 白底 + 主色描边 + 主色字 + 600 |
| `.scope-pill`（东财自选/今日涨停板/红利股） | **透明无底**、999px、12.5px/500 | **实心主色** + 白字 + 700 |
| `.top-scope-tabs .feat-btn`（热门板块/明日推荐/板块气泡） | **透明无底** + **10px 圆角**、12.5px/500 | 实心主色 |

所以「今日涨停板 / 红利股」夹在白底胶囊中间就是两三个光秃秃的字，圆角还比邻居小一大截；
三个类各自继承了不同年代的规则（1667 老胶囊 / 1805 功能按钮 / 4954 tab 语言 / 5859 页内实心 / 7514 合并行）。

### 17.2 做法

只加**一组** `.market-scope-row` 前缀的规则（写进 7514 那块合并行样式里），13 个按钮共用：

```css
.market-scope-row .board-btn,
.market-scope-row .scope-pill,
.market-scope-row .top-scope-tabs .feat-btn,
.market-scope-row .market-features .feat-btn {
  min-height: 28px; height: 28px; padding: 0 9px;
  font-size: 12.5px; font-weight: 400; gap: 5px;
  color: var(--text3); background: var(--bg3);
  border: 1px solid transparent; border-radius: 999px;
}
.market-scope-row .scope-pill.active, /* + board-btn.active / feat-btn.active */
{ color: var(--accent); background: var(--surface); border-color: var(--accent);
  font-weight: 600; box-shadow: none; }
```

* 选中态跟板块筛选一档：**白底 + 主色描边 + 主色字**，不再是实心蓝（`.scope-pill.active` 的全局实心规则靠
  `.market-scope-row` 前缀 + 更晚位置压过去，不影响 `#view-predictor` 里的胶囊）。
* 全局 `.scope-pill.active svg * { stroke:#fff }` 只适合实心底，行内另补 `stroke: currentColor`。
* `.feat-count` 改 `color: inherit`，避免出现「深底上用主色字」。
* `padding` 用 **9px** 而不是 10px：10px 时整行 1014px > 1280 窗口的行宽 1012px，会**多折一行**（改之前是一行）；
  9px 后 1280 / 1440 都是单行，1180 才折。

### 17.3 附带

`.board-tabs.is-off` 透明度 `.55 → .72`。板块组现在也是白底胶囊了，`.55` 一淡下去像「另一套/坏掉了」，
`.72` 仍能表达「当前 scope 下板块筛选不生效」。

### 17.4 实测

`tools/_probe_scope_pills.js`（1440）：13 个按钮全部 `bg #fff / radius 999px / pad 0 9px / fs 12.5 / fw 400 / h 28`，
只有 active 那颗变成 `color #3478f6 / border #3478f6 / fw 600`。

`tools/_probe_scope_row_w.js`：1440 rowH 42（单行）、1280 rowH 42（单行）、1180 rowH 84（折行），板块条无裁切。

回归：`tools/_probe_limitup_full.js` 全绿（10 列 / 37 行 / 菜单四件套 / 降序 14▼ 升序 1▲ / 筛选 37→18 / 行点击 / 切 tab / errors none）；
`tools/_probe_th_menu.js` 全绿（菜单 176px、left 449 top 223、漏斗 13px、三角 12px）。

---

## 18. 涨停板 / 红利股 与 A 股表「完全一致」（2026-11-17 深夜）

用户：「还是不一样，需要完全一致，在涨停板和红利现有字段基础上，加上前面的字段，包括上面搜索框都要」。

### 18.1 病根：三个页面各有一套行结构和列定义

| | 行数据来源 | 列 | 工具栏 |
|---|---|---|---|
| A 股 | `/api/quotes`（新浪批量 + 腾讯补估值） | `_A_COLS` 22 列 | 有 |
| 涨停板 | `/api/limit_up`（东财涨停池，**只有 10 个字段**） | 手写 10 列 | **被 `display:none` 掉** |
| 红利股 | `/api/em/dividend`（东财选股器，只有股息率/PE/ROE/市值） | 手写 13 列 | 被隐藏 |

行缺字段 → 列只能各写一套 → 宽度/字号/格式化/筛选口径全不一致。**只改 CSS 永远修不好**。

### 18.2 修法：先把行补成同一个形状，再复用同一份列定义

1. **后端** `data_service.fetch_quote_rows(symbols)`：把原来内联在 `get_stock_quotes` 里的
   「新浪批量 + 腾讯补金额/PE/换手/量比/振幅/市值/市净率」抽成一个函数（自选也改走它，行为不变）。
2. `market_intel._merge_quotes()`：`/api/limit_up` 拿到 37 只后，按代码把整行行情并进去，
   `symbol/name/price/change_pct/turnover/circ_mc` 保留涨停池自己的口径。
3. `em.api_em_dividend()`：同样并入，并把 `code→symbol`、`chg→change_pct`、`turnover→turnover_rate` 归一。
4. **前端** `market.js` 导出 `A_COLS / aSortVal / aFilterText / aFilterMatch / getStockTier`；
   涨停板、红利股的列 = `A_COLS` 的单元格渲染函数 + 自己的几列，**同一份标签/宽度/tip/颜色/排序/筛选**。

### 18.3 列与档位

* 涨停板 25 列：A 股 pro 22 列 + `封板时间 / 连板 / 开板次数`（插在涨跌幅后面，不用横滚就能看到）。
* 红利股 28 列：A 股 pro 22 列 + `股息率(紧跟涨跌幅) / ROE / 评分 / 近20日 / 60日位置 / 标记`。
  原来的「市值(亿)」与 A 股「总市值」是同一个数（还少两位小数），合并成一列。
* 档位（工具栏 精简/标准/专业）对三页都生效：涨停板 12/17/25，红利 12/17/28。
  实现：`market.js` 广播 `window.__wbTierHooks`，两个模块各 push 一个「面板可见就重画」的钩子。

### 18.4 工具栏与搜索

* `#view-market.lu-mode` 不再隐藏 `#market-toolbar`（原来 `display:none !important`）；
  `.lu-bar`（自带头部条）整个删掉——自带一条就比 A 股多一行。
* 统计数字写进工具栏那颗 `#market-count`（同一个位置、同一套措辞），
  「刷新」从按钮改成计数行末尾的链接（和「清除筛选」一个样式）。
* 搜索框对两页都生效：`nav.js` 的 `doMarketSearch/clearMarketSearch` 广播 `window.__wbSearchHooks`，
  两页各自按 `State.searchQuery` 过滤 `symbol/name` 或 `code/name`。
* 唯一有意保留的差异：`卡片/表格` 这对按钮在 lu-mode / div-mode 下隐藏——这两页只有表格视图，
  留着就是「点了没反应」的按钮。

### 18.5 顺手修掉的真实 bug：总市值 < 流通市值

腾讯 `qt.gtimg.cn` 的行情串里 **44 = 流通市值、45 = 总市值**，`fetch_tencent_quotes` 按反了：
中国铝业显示「总市值 1053.63 亿 / 流通市值 1368.95 亿」——总市值比流通还小，不可能。
已对调（`mkt_cap←45`、`circ_mc←44`）。全量档走新浪排行（`mktcap`=总 / `nmc`=流通）本来就是对的，
所以之前只有「自选 / 东财自选 / 涨停板 / 红利股」这几条腾讯链路是错的。

### 18.6 实测（`tools/_probe_tabs_parity.js`，1440 / 1280 两档）

| | A 股 | 涨停板 | 红利股 |
|---|---|---|---|
| 列数 | 22 | 25 | 28 |
| 表头字号 / 内边距 | 11.5px / 8px 12px | 同 | 同 |
| 单元格字号 / 内边距 | 12px / 8px 12px | 同 | 同 |
| 行高 | 36 | 36 | 36 |
| 共享列宽度（代码/名称/板块…） | 64/84/56/74… | 完全一致 | 完全一致 |
| 工具栏 | flex h57 | flex h57 | flex h57 |
| 搜索框 | 有 | 有 | 有 |
| 卡片/表格按钮 | 显示 | 隐藏（只有表格） | 隐藏（只有表格） |
| 菜单（漏斗/?/升/降） | 有 | 有（连板降序 14▼ / 升序 1▲） | 有（股息率） |
| 精简档 | 12 列 | 12 列 | 12 列 |

搜索实测：涨停板搜「摩恩」→ 1 行；红利搜「中国」→ 3 行（中国铝业/中国海油/中国平安）；无 JS 异常。

## 19. 红利股去顶部三块，信息摊进表格列（2026-11-18 中午）

用户：「红利这个红框的东西都去掉，变成对应的列如股息率、ai分析等加到表格里」。
红框里其实是三块东西：① 标题 + 四个条件选择器（股息率/市值/PE/ROE + 重新筛选 + AI 判断）
② 四张统计卡（≥5% 21 / ≥4% 40 / 优选 7 / 可关注 9）③ AI 判断卡（四行文字）。

### 19.1 为什么能删

这三块讲的全是「某一行或某一行所属档位」的属性，不是页面级指标：

| 原来 | 现在 |
|---|---|
| 卡「股息率 ≥5% = 21 只」 | `股息档` 列：每行标 ≥5% / ≥4% / ≥3% / <3%（计数自然可数） |
| 卡「优选 7 / 可关注 9」 | `评级` 列：优选 / 可关注 / 观察（从 score 单元格里那颗小 tag 独立出来） |
| AI 判断卡（四行） | `AI 分析` 列：每行标 首选 / 次选 / 回避，鼠标悬停看模型原话 |
| 条件选择器 | 表头菜单的数值筛选（股息率/ROE/市盈率/总市值 都能 `>=` `<=`），口径不变 |
| 「重新筛选」「AI 判断」按钮 | 收进计数行 `#market-count` 末尾，和涨停板的「刷新」同一个位置 |

所以面板里现在只剩 `.div-table-wrap` 一张表，纵向空间全给数据。

### 19.2 AI 结论怎么落到行上

模型输出仍是四行纯文本（结论/首选/次选/回避，320 字以内），不改提示词、不改校验
（`_div_ok` 只认这四行前缀）。前端 `_parseAi()` 做一次映射：

1. 只扫以 `首选/次选/回避` 开头的行（`结论` 行跳过 —— 它句子里也含「首选/回避」两个词）；
2. 先抓 6 位代码 `\b\d{6}\b`，代码必须在当前 40 行里；
3. 名称兜底：`body.includes(r.name)`（模型有时只写名称不写代码）；
4. 同一代码只认第一次出现的档位（首选 > 次选 > 回避）；
5. 模型没点名的行显示「—」，**不猜**。

实测今天这次（amd 渠道）：「首选 601600 中国铝业 / 000807 云铝股份；次选 601336 新华保险 /
600066 宇通客车；回避 600938 中国海油 / 000333 美的集团」→ `首选2 次选2 回避2` 六个 tag 全部落到行上。

代价：AI 只覆盖前 12 只里的 6 只，其余 34 行是「—」。这是模型输出长度决定的上限，
不是解析丢数据 —— 列 tip 里写清了「只覆盖模型点名的那几只」。

### 19.3 顺手修的两个坑

- **计数行被 A 股覆盖**：切到红利后 A 股那边晚到的 `loadQuotes/renderQuoteTable` 会把
  `#market-count` 整行改写成「自选共 5605 支 · 显示 5605」，「重新筛选」「AI 分析」一起消失
  （第一次跑探针时 AI 明明在算，探针读不到 busy 元素就是这个原因）。market.js 三处计数行
  写入统一改成 `_countEl()`，`aStockScope` 是 `dividend` / `limit_up` 时直接返回 null。
- **`_render()` 忘了 `_bind()`**：重写时把 `_paint()` 里的 `_bind()` 丢了，
  面板只剩表格后表头点不开菜单、行点不进详情，探针表现是 `NO-MENU`。

### 19.4 实测（`tools/_probe_div_nopanel.js`，1440 / 1280）

```
panelKids: ["table-wrap div-table-wrap"]   hasHead/hasStats/hasAiCard: false
31 列（pro）/ 17（std）/ 12（lite）
bandDist {≥5%:21, ≥4%:19}    ← 与旧卡片的 21 / 40 完全对上
rateDist {优选:7, 可关注:9, 观察:24}  ← 与旧卡片的 7 / 9 对上
aiDist  {首选:2, 次选:2, 回避:2}
rowH 36.25 · headFont 11.5px · cellFont 12px · toolbar flex
表头菜单：股息档 → 筛选/字段说明/升序/降序 + 勾选面板「≥5% 21 ≥4% 19」
errors []
```

## 20. 涨停板 / 红利股 隐藏板块筛选条（2026-11-18 傍晚）

用户截图圈住涨停板页表头上方那排 `全部 / 沪主板 / 深主板 / 创业板 / 科创板 / 北交所`：「红框的这些去掉」。

### 20.1 为什么该藏

`board` 是**服务端排行接口**的过滤参数（`/api/quotes?board=` → 新浪排行 node），
只作用于全量 A 股。涨停板是固定涨停池（东财涨停池接口）、红利股是选股器结果，
这两个数据集按 board 过滤没有意义 —— 之前保留纯属历史遗留（`_syncBoardTabs()` 无条件
`display: ''`，只要不是 all 就只是淡化）。涨停板表里本来就有「板块」列，表头菜单也能筛板块。

### 20.2 改法（两处，防时序）

1. `market.js` 的 `_syncBoardTabs()`：`aStockScope` 是 `limit_up` / `dividend` 时直接
   `display:none; return`，不再走到「淡化」那条分支。
2. `style.css` 加 `!important` 兜底：`#view-market.lu-mode #board-tabs` /
   `#view-market.div-mode #board-tabs { display:none !important; }`。
   进这两个 scope 时 A 股那边晚一拍的 `updateAStockSubtabs()` 会把 inline 置空，只靠 JS 会闪一下。

**不能整条删掉**：`「全量 A 股」胶囊早就删了，板块条的「全部」是回到全量的唯一入口。
所以只在 lu/div 两个 scope 藏，A 股（自选 / 全量 / 东财自选）照常显示。

### 20.3 实测（`tools/_probe_board_tabs.js`，新增）

| 状态 | boardTabs | 计数行 |
|---|---|---|
| A 股（全量） | flex / h28 | 全量共 5579 支 · 已加载 50 |
| 涨停板 | **none / h0** | 今日涨停板共 41 只 · 连板最高 4 板… |
| 红利股 | **none / h0** | 命中 86 只，按评分取前 40 只… |
| 东财自选 | flex / h28 | 东财自选共 889 支 · 已加载 50 |
| 再点「全部」 | flex / h28 | 全量共 5579 支 · 已加载 50（回全量的路没断） |

`_probe_tabs_parity.js` 也加了 `boardTabs` 字段：A股 flex、涨停板 none、红利 none，其余断言不变，`errors []`。

## 21. 板块筛选从「一排按钮」搬进「板块列的漏斗」（2026-11-18 晚二）

用户截图圈住 A 股全量页胶囊行里的 `沪主板 / 深主板 / 创业板 / 科创板 / 北交所`：「这些还没删掉，板块这能过滤」。

### 21.1 删按钮 ≠ 删能力

那 5 颗按钮背后是 `setStockBoard(code)` → `/api/quotes?board=xxx` → 新浪排行 `node`，
是**全市场**板块筛选。直接删掉会让「筛创业板」退化成「在当前已加载的 50 行里筛」，
反而更差。所以做法是**把入口换到表头「板块」列**，能力不降：

- `index.html`：`#board-tabs` 只留 `全部` 一颗（它不是板块筛选，是**回到全量 A 股的入口**，
  「全量 A 股」胶囊早就删了；再删就回不去了）。沪/深/创/科/北 五颗删除。
- `market.js` `_openThMenu('board')`：
  - 取值列表给**固定全集**（沪市主板/深市主板/创业板/科创板/北交所），不用已加载行统计 ——
    正按「创业板」筛时池子里只有创业板，菜单就只剩一项，换不了板块。
  - 计数给空串：板块是服务端筛的，页内计数（0）会误导。
  - `hint` 改「全市场筛选（服务端）」。
- 新增 `_applyBoardFilter(f)`：单选一个板块 → `setStockBoard(code)`（服务端 node）；
  多选 → 服务端一次只认一个 node，退化成页内筛；清空 → `setStockBoard('all')`。
  `_filters` 里**不放** board，避免和 `State.aStockBoard` 两套状态打架。
- 表头的漏斗高亮：`filt = _filters.has(id) || (id==='board' && State.aStockBoard!=='all')`，
  菜单重开时 `curFilter` 由 `State.aStockBoard` 反推，勾选态能回显。

### 21.2 实测（`tools/_probe_board_col_filter.js`，新增）

```
初始      boardBtns ["全部"]            全量共 5579 支 · 已加载 50
菜单      "板块 全市场筛选（服务端）"   [沪市主板 深市主板 创业板 科创板 北交所]
筛创业板  has-filter=true              全量共 1411 支 · 已加载 50 · 创业板
          首 12 行 300001…300012 全创业板
重开菜单  勾选态 ["创业板"]  → 清除 → 全量共 5579 支
涨停板/红利股  boardTabs display:none（上一轮的行为保留）
errors []
```

`_probe_board_tabs.js`、`_probe_tabs_parity.js` 回归全绿（A股 22 列 / 涨停板 25 / 红利 31，行高 36）。

---

## 22. 热门板块 / 明日推荐整页化（四个整页 scope 互斥）

### 22.1 为什么必须整页化

原来这两个功能是 `#feature-panel` 浮层（右上角一块 420px 宽的小面板）。问题不是「不好看」，是**同屏存在两套 tab**：

- 上排 `#view-mode-tabs`（自选 / 全量 / 东财自选）+ 涨停板、红利、热门板块、明日推荐 四个 `feat-btn`
- 浮层里还有自己的一套小 tab / 列表
- 而且浮层打开时，底下的 A 股表格**仍然在**，用户不知道当前看的到底是哪个数据集 —— 计数行写着「全量共 5579 支」，屏幕上却是热门板块 5 行。

整页化后：一个 scope = 一个 panel = 屏幕上唯一的一张表，工具栏 / 表头菜单 / 档位 / 搜索框全部和涨停板、红利股共用同一套。

### 22.2 四个整页面板 + 统一互斥

`nav.js` 里把原本的 `_setLuPanel` / `_setDivPanel`（两两配对、互相关对方）换成一个表 + 一个函数：

```js
const _PAGE_PANELS = [
  { kind: 'lu',  mode: 'lu-mode',  id: 'limitup-panel' },
  { kind: 'div', mode: 'div-mode', id: 'dividend-panel' },
  { kind: 'hs',  mode: 'hs-mode',  id: 'hotsector-panel' },
  { kind: 'rec', mode: 'rec-mode', id: 'recommend-panel' },
];

function _setPagePanel(kind) {
  const view = document.getElementById('view-market');
  _PAGE_PANELS.forEach(p => {
    const on = p.kind === kind;
    const el = document.getElementById(p.id);
    if (el) el.style.display = on ? '' : 'none';
    if (view) view.classList.toggle(p.mode, on);
  });
}
```

要点：

- **传 `null` 就是全关**，回到全量 A 股时不用逐个 hide。
- 加第五个整页面板只需往数组里加一行 —— 这是这次抽出来的主要目的（原来加一个面板要改三处配对逻辑）。
- CSS 侧用 `!important` 兜底隐藏 `#stock-grid` / `#stock-table-wrap` / `#view-mode-tabs` / `#board-tabs`。
  为什么不能只靠 JS：`loadQuotes` 回来晚一拍会重设 `display`，闪一下旧表格。

scope 值：`limit_up` / `dividend` / `hot_sector` / `recommend`，都进 `market.js` 的 `_PAGE_SCOPES`，
所以计数行（`#market-count`）不会被 A 股晚到的渲染冲掉（见 §19.3）。

### 22.3 热门板块：10 列

| # | 列 | 来源 | 说明 |
|---|---|---|---|
| 1 | 排名 | 计算 | 服务端返回顺序（东财按涨跌幅排） |
| 2 | 板块 | `f14` | |
| 3 | 板块代码 | `f12` | BKxxxx |
| 4 | 指数 | `f2` | 板块点位 |
| 5 | 涨跌幅 | `f3` | 已带 `%` |
| 6 | 成交额 | `f6` | 元 → 亿 |
| 7 | 上涨/下跌 | `f104` / `f105` | 显示 `30 / 7` |
| 8 | 上涨占比 | 算 | `f104/(f104+f105)`，本地计算 |
| 9 | 领涨股 | `f128` + `f140` | 名称 + 小字代码，可点进个股详情 |
| 10 | 领涨涨幅 | `f136` | |

档位：lite 6（排名/板块/涨跌幅/上涨占比/领涨股/领涨涨幅）、std 9（多 code/index/turnover/updown）、pro 10。

**🔴 字段错位的坑**：东财 `push2.eastmoney.com/api/qt/clist/get?fs=m:90+t:2` 里
**`f128` = 领涨股名称，`f140` = 领涨股代码**。原代码写成
`leader_name: item.get("f140") or item.get("f128")`，于是「领涨股」列显示 `000889` 这种纯代码。
现在拆成两个字段：

```python
"leader_symbol": item.get("f140") or "",   # 代码
"leader_name":   item.get("f128") or "",   # 名称
"leader_pct":    float(item.get("f136", 0) or 0),
```

实测单元格文本 `中嘉博创000889`（名称 + 代码）。

### 22.4 明日推荐：9 列 + 三视图

| # | 列 | 说明 |
|---|---|---|
| 1 | 排名 | |
| 2 | 代码 | 可点进详情 |
| 3 | 名称 | |
| 4 | 板块 | |
| 5 | 现价 | |
| 6 | 基准价 | 推荐时的价格，用来算已实现涨幅 |
| 7 | 今日涨跌 | |
| 8 | 综合分 | 0–100 |
| 9 | 因子明细 | 前 3 个因子 chip + `+6`，悬停看全量 |

档位：lite 5 / std 8 / pro 9。

**三个视图不再开浮层**，改成计数行里的三个链接（`今日推荐 / 历史评估 / 因子权重`），
点了就换表格内容，标题行不变：

- 今日推荐：上面 9 列。
- 历史评估：预测日期 / 推荐数 / 命中 / 命中率 / 平均涨跌幅。
- 因子权重：因子 / 当前权重 / 权重条 / 近20日IC（9 行）。

**因子明细为什么要改 chip**：原来 9 个因子画 9 条进度条横排在 200px 宽的格子里，
被 `overflow:hidden` 截成「3 个半」。现在只画权重最高的 3 个 + `+6`，完整串放 `title`。

### 22.5 排序方向：三页不一致（最容易踩的坑）

| 页面 | `dir > 0` 语义 | 比较器 |
|---|---|---|
| A 股 / 红利 / 热门板块 / 明日推荐 | 降序 | `(vb - va) * dir` |
| **涨停板** | **升序** | `(va - vb) * dir` |

共用菜单 `th_menu.js` 统一发 `onSort(-1)` = 升序、`onSort(1)` = 降序，
所以 `dir > 0` 到底是什么方向，取决于每个页面的比较器写法。

这次就踩了：热门板块 / 明日推荐我照抄了涨停板那行 `(va - vb)`，
结果「按排名升序」首行是第 20 名。已在涨停板那处加注释
`// 注意：涨停板 dir>0 = 升序，其余页 dir>0 = 降序`。

### 22.6 实测（`tools/_probe_hs_rec_pages.js`，新增）

东财 `push2 clist` 这段时间间歇 `RemoteDisconnected`，所以探针先把 5 条假数据
灌进 `window.__featureState.cache.hot_sectors`，只验表格本身（列 / 排序 / 档位 / 互斥）。

```
热门板块   cols 10          rows 5      leaderCell "中嘉博创000889"
           firstRow ["1","通信服务","BK0736","1,234.50","+3.50%","81.23亿","30 / 7","81%","中嘉博创000889","+10.10%"]
           档位 lite 6 / std 9 / pro 10      菜单 [筛选 字段说明 升序 降序]
热门面板   visible ["hotsector-panel"] count 1  toolbar flex  viewModeTabs none  boardTabs none
           featActive ["hot_sectors"]
推荐表格   cols 9  rows 21  links ["今日推荐","历史评估","因子权重"]
推荐面板   visible ["recommend-panel"] count 1  featActive ["recommend"]
推荐三视图 因子权重 cols 4 rows 9  · 浮层 display none  · 回今日推荐 9 列
涨停板面板 visible ["limitup-panel"] count 1
红利面板   visible ["dividend-panel"] count 1
回到全量   visible [] count 0  viewModeTabs flex  boardTabs flex  "全量共 5579 支 · 已加载 50"
errors []
```

**「同时只展示 1 个 tab」是硬断言**：每次切换后统计 `visible panel count`，全程 == 1（或 0 = 全量）。

截图：`outputs/_hs_rec_pages.png`（热门板块）、`outputs/_hs_rec_pages_rec.png`（明日推荐）。

### 22.7 顺手修的两个 bug

1. **`feat-btn` 选中态不亮**：`switchAStockScope` 里 `updateAStockSubtabs()` 在分支**之前**跑，
   而分支里 `closeFeaturePanel()` 会把所有 `.feat-btn` 的 `active` 抹掉。
   修法：`_setPagePanel()` 之后补一次 `updateAStockSubtabs()`。
2. **刷新失败会清空表格**：原来 `catch` 里直接 `_renderHotSector([])`，
   上游抖一下表就空了。现在有旧数据就保留，只在计数行尾巴加
   `<span class="div-err">刷新失败：…</span>`。

---

## 23. 加载进度条收进表格区域 + 「全部」tab 回归（2026-11-19）

### 23.1 用户报的两个现象

> `进度条只在红框区域显示，另外点涨停板和后面的怎么全部tab消失了`

- 「点涨停板和后面的」= 涨停板 / 红利股 / 热门板块 / 明日推荐 四个整页 scope；
  「全部 tab 消失」是字面意思 —— 那排 tab 现在从「东财自选」开始，最左边的 `全部` 没了。
- 进度条那条：用户随后明确 `进度条放表格区域的中间，左边栏和字段名的上面不用动`。

### 23.2 两个根因

**A. `#board-tabs` 被 `!important` 整条藏掉**（我 11-18 晚加的）：

```css
#view-market.lu-mode #board-tabs,
#view-market.div-mode #board-tabs,
#view-market.hs-mode #board-tabs,
#view-market.rec-mode #board-tabs { display: none !important; }
```

当时理由是「涨停池/红利结果是独立数据集，board 参数不生效」。但沪/深/创/科/北 五颗删掉之后，
这条里只剩 `全部` 一颗 —— 而 `全部` 现在不是「板块筛选」，是**回全量 A 股的唯一入口**
（「全量 A 股」胶囊早就删了）。藏掉它 = 进了这四个页面就出不来，只能绕道「东财自选」。

**B. ui-kit 的加载进度条带整屏白板**：

```css
.ui-progress.is-on { box-shadow: … , 0 0 0 100vmax var(--ui-load-mask); }
```

那条 `100vmax` 扩散阴影是给「首屏白屏」设计的（盖住骨架），但它在**任何** fetch 上都会挂。
切 tab 触发请求时，整屏（含左侧栏、tab 行、工具栏）被刷成纯白，只剩正中一条 5px 蓝条 ——
用户看到的就是「tab 全没了」，而蓝条恰好落在表格区域中央。

### 23.3 改法

**A. 板块条常驻**（`market.js` / `style.css`）

- `_syncBoardTabs()` 不再因 `_PAGE_SCOPES` 返回 `none`，四个 scope 下都 `display:''`，
  只加 `.is-off`（opacity .88）表示「当前不在全量」。
- `setStockBoard()` 收面板从「红利 + 涨停板两个」改成四个一起收：
  ```js
  ['limitup-panel','dividend-panel','hotsector-panel','recommend-panel'].forEach(…hide);
  ['lu-mode','div-mode','hs-mode','rec-mode'].forEach(c => mv.classList.remove(c));
  closeFeaturePanel();
  ```
  之前从热门板块/明日推荐点「全部」，表格回来了但面板还盖在上面。
- 删掉 style.css 里那四条 `#board-tabs` 的 `!important` 隐藏规则。

**B. 进度条锚定 + 去白板**（`ui-kit.js` / `ui-kit.css` / `app.js` / `index.html`）

- `ui-kit.css` 新增开关：
  ```css
  body[data-ui-mask="off"] .ui-progress.is-on { box-shadow: 0 0 0 .5px var(--ui-line), 0 2px 10px rgba(0,0,0,.05); }
  ```
  finacal 的 `<body data-ui-mask="off">`。另外两个应用不写这个属性 → 行为不变。
- `ui-kit.js` 新增 `place()` + `UIProgress.setAnchor(fn)`：
  默认仍是视口正中；给了锚点就把条摆到那块元素的中心（`left/top` 用 px 写，`transform` 仍是 `translate(-50%,-50%)`）。
  `reveal()` 里量一次，`frame()` 每帧再量（切 tab / 展开行会改表格高度，条要跟着回正）。
  锚点拿不到或尺寸 < 40×20 时退回视口中心。
- `app.js` 注册锚点解析函数，顺序 = 涨停板 / 红利 / 热门板块 / 明日推荐 的 `.table-wrap`
  → `#stock-table-wrap` → `#stock-grid`，只认「可见且够大」的那个。

### 23.4 实测（`tools/_probe_tabbar_bar2.js`，新增）

```
0-全量      boardTabs flex  allBtnVisible true   allBtnActive true
1-涨停板    boardTabs flex  allBtnVisible true   allBtnActive false  panels [limitup-panel]
2-红利股    boardTabs flex  allBtnVisible true   allBtnActive false  panels [dividend-panel]
3-热门板块  boardTabs flex  allBtnVisible true   allBtnActive false  panels [hotsector-panel]
4-明日推荐  boardTabs flex  allBtnVisible true   allBtnActive false  panels [recommend-panel]
5-点全部    panels []        countLine "全量共 5579 支 · 已加载 50"   allBtnActive true
6-进度条    shadowLayers 2  hasMaskShadow false
            barCenter (830,509) == tableCenter (830,509)  dx 0  dy 0
errors []
```

行高复核：1440 / 1080 两个宽度下 `#market-scope-row` 都是 42px 单行（多出 45px 的「全部」没把行挤折）。

截图：`outputs/_tb_limit_up.png`（涨停板页，最左「全部」在）、
`outputs/_probe_tabbar_bar2_back.png`（点「全部」回全量，卡片/表格 + 精简/标准/专业 一起回来）、
`outputs/_bar_visual.png`（进度条落在表格区域正中，左侧栏 / tab 行 / 表头都正常）。

### 23.5 顺手记的两个坑

1. `UIProgress.begin()` 内部有 `if (pageHasData()) return;` —— 表格已经有数据时**不会**显示条。
   要验位置得先把 `table tbody tr` 清空制造「没数据」的瞬间（探针 `_probe_bar_visual.js` 就是这么干的）。
2. 我把「全部」按钮当板块筛选用，但它的真实语义是「回全量」。
   `setStockBoard('all')` 会把 `aStockScope` 拉回 `all`、清搜索词、收四个面板 —— 别在别处再手写一遍。

---

## 24. 热门板块下钻：板块 → 成分股（2026-11-19）〔已被 §26 改成行内展开，方案作废，仅留排查记录〕

### 24.1 现象

> `这里需要点击可以下钻展示领涨股`

热门板块那 10 列里，「领涨股」只是个名字（点名字能进个股详情），但**整行点不动**，
板块本身没有下钻入口 —— 用户点板块名、点板块代码、点别处都没反应。

### 24.2 交互设计

| 点哪 | 发生什么 |
|---|---|
| 板块行的**任意位置** | 下钻：同一张表换成该板块成分股 |
| 「领涨股」格（名字 + 代码，整格是同一个 `<a>`） | 直接进个股详情（`stopPropagation` 挡住行点击） |
| 成分股行任意位置 | 进该股详情 |
| 计数行「‹ 返回热门板块」 | 回板块榜 |
| 成分股拉取失败 | 计数行给「重试」链接，不整页空态 |

下钻后的表：**8 列** = 排名 / 代码 / 名称 / 现价 / 涨跌幅 / 成交额 / 总市值 / 主力净流入，
档位 lite 5 / std 7 / pro 8，表头照样是共用 `openThMenu`（排序 + 筛选 + 说明）。
默认按涨跌幅降序，所以**领涨股天然排第一**，另加 `.is-leader` 淡红底 + 名称后「领涨」标签。
计数行写明上下级关系：`‹ 返回热门板块 · 航空机场 BK0420 · 共 14 只 · 领涨 吉祥航空 +2.85% · 按涨跌幅降序 · 10:41:02 抓取`。

### 24.3 实现要点

- **数据**：`GET /api/sectors/constituents?sector_id=BKxxxx&limit=200`。
  `sector_id` 直接给裸 `BK` 码 —— 后端 `_parse_sector_id()` 认这个形式（`raw.startswith("BK")` → `eastmoney:concept:BKxxx`），
  不用前端拼 `eastmoney:concept:`。返回 `items[]`：`symbol/name/price/change_pct/turnover(成交额)/volume/mkt_cap/circ_mc/net_inflow`。
- **状态**：`_hsDrill`（null = 板块榜），`_renderHotSector()` 一进来就 `if (_hsDrill) { _renderDrill(); return; }`，
  所以板块榜的定时/手动刷新不会把表格换回列表。
- **列集合切换**：`_hsCols()` 看 `_hsDrill` 决定返回 `_HS_COLS` 还是 `_ST_COLS`；`_hsMatch()` / `_hsFilterSummary()`
  同步换成 `_ST_BY_ID` + `_hsDrill.filters`（筛选 Map 也分家，别串）。
- **行点击用事件委托**：`_bindHsRowClicks()` 挂在 `#hotsector-panel` 上一次（`dataset.rowBound` 守），
  tbody 每次 innerHTML 重绘不用重新绑。
- **下钻状态的存活**：`showHotSectorPage(force)` 只在 `force` 时清 `_hsDrill`。
  从成分股点进详情、`closeDetailView()` 会走 `switchMarket('A股')` → `showHotSectorPage()`（force=false），
  之前这里无条件清空，导致「点进个股再返回」直接掉回板块榜。切到别的 scope 时由
  `resetHotSectorDrill()`（`nav.js` 的 `switchAStockScope` 里调）清掉。

### 24.4 🔴 后端：这条路径必须重试

`push2.eastmoney.com/api/qt/clist/get` 的 `fs=b:BKxxxx`（板块成分股）在本机是**间歇成功**：
同一个 URL 连两次，一次空一次正常，实测单次成功率约 40%。板块榜（`fs=m:90+t:2`）抖一下只是
列表少几行，看不出来；下钻却是"点开就是空表"。

`sector_service._fetch_constituent_rows()` 现在对 clist 重试 **5 次**（退避 0.3/0.6/0.9/1.2s），
仍失败再退回 `slist` 口（`secid=90.BKxxxx`），成功才写缓存（`sector_constituents:<code>:<limit>`，60s / stale 1800s）。
实测连打同一板块 3 次：`0 / 0 / 42` → 改完 `27 / 27 / 27`（第二次起走缓存）。

### 24.5 实测（`tools/_probe_hs_drill2.js`，新增）

```
板块榜   cols 10  rows 100   首行 ["1","航空机场","BK0420","4,024.30","+0.76%",…,"吉祥航空603885","+2.95%"]
加载中   cols  8  backLink true   "成分股加载中…"
成分股   cols 8   rows 14  leaderRowIdx 0  leaderTagCount 1
         首行 ["1","603885","吉祥航空领涨","10.80","+2.76%","9534.48万","234.25亿","+1201.35万"]
点成分股 detail flex  detailName 吉祥航空
回下钻   仍在 8 列 14 行（不再掉回板块榜）
回板块榜 10 列 100 行
errors none
```

`tools/_probe_hs_drill.js`：点「领涨股」格 → `detail flex` + `detailName 吉祥航空`（整格一个链接，
`leaderText` 是 `吉祥航空603885`）。`_probe_hs_rec_pages.js` 回归全绿（四面板互斥仍成立）。

截图：`outputs/_hs_drill.png`（下钻到 航空机场：14 只，第一行 吉祥航空 带「领涨」标签）。

## 25. 整页表格自己的加载条：`.is-busy`（2026-11-19 晚）

### 25.1 用户诉求与第一次尝试为什么没成

原话：

> 进度条只在红框区域显示，另外点涨停板和后面的怎么全部 tab 消失了
> 进度条放表格区域的中间，左边栏和字段名的上面不用动
> 这个应该是在中间的进度条

第 23 节把 ui-kit 的全局条锚到了表格中心、并关掉了 `100vmax` 整屏白板，位置是对的，
但**切 tab 时它根本不露面**。原因在 ui-kit 自己的设计上：

```js
function begin() { active++; if (active > 1) return; if (pageHasData()) return; … }
function watch()  { if (!showing) return; if (pageHasData()) { hardStop(); return; } … }
```

`pageHasData()` 只认「画面里有没有表格行」。切涨停板时旧表的行还在 DOM 里（探针里 `why()` 返回
`row:000889中嘉博创 …`），所以 `begin()` 直接 return —— **条一次都不出现**；
即便偶尔出现，`watch()` 也会在 80ms 后看到旧行把它立刻收掉。
`_probe_bar_limitup.js` 逐帧采样：`t+0ms on:true` → `t+200ms on:false` → 之后一直 false。

所以这不是"位置不对"，是"这条根本不该管这四个页面"。

### 25.2 做法：面板级 `.is-busy`，CSS 画一条扫动条

`features.js` 加一个 3 行的 helper：

```js
function _panelBusy(id, on) {
  const p = document.getElementById(id);
  if (!p) return;
  p.classList.toggle('is-busy', !!on);
  // 面板条一开就把 ui-kit 那条收掉：两者都锚在同一块表格中心，首次加载会叠成两条
  if (on && window.UIProgress && UIProgress.isShowing()) {
    try { UIProgress.end(); } catch (_) {}
  }
}
```

接线位置（每条加载路径都 `try { … } finally { _panelBusy(id, false) }`，别漏 `finally` ——
`showRecommendPage` 的 try 里有两处提前 `return`，没有 `finally` 条会一直扫下去）：

| 面板 | 入口 | 注意 |
|---|---|---|
| `limitup-panel` | `showLimitUpPage()` 的 else 分支 | 缓存命中时不该出条 |
| `dividend-panel` | `showDividend()` 的 `if (!_st.rows.length || force)` 分支 | `.div-panel` 不是 `.lu-panel`，CSS 要带上 |
| `hotsector-panel` | `showHotSectorPage()` 的加载分支 | |
| `recommend-panel` | `showRecommendPage()` 的 else 分支 | 三个视图共用 |

CSS（`static/style.css`，挂在 `.lu-panel` 那段后面）：

```css
.lu-panel, .div-panel { position: relative; }      /* ::after 的定位基准 */

.lu-panel.is-busy::after,
.div-panel.is-busy::after {
  content: ''; position: absolute; left: 50%; top: 50%;
  width: 260px; height: 4px; transform: translate(-50%, -50%);
  border-radius: 999px;
  background-image:
    linear-gradient(90deg, color-mix(in srgb, var(--accent) 20%, var(--bg2)),
                           color-mix(in srgb, var(--accent) 20%, var(--bg2))),
    linear-gradient(90deg, transparent, var(--accent) 30%, var(--accent) 70%, transparent);
  background-size: 100% 100%, 120px 100%;
  background-repeat: no-repeat;
  background-position: 0 0, -120px 0;
  animation: wb-panel-sweep 1.1s ease-in-out infinite;
  pointer-events: none; z-index: 6;
}
.div-panel.is-busy::after { top: calc(50% - 3px); }   /* 面板上下 padding 2/8px，50% 会低 3px */
```

### 25.3 两个细节

1. **一定要画底槽**（第一层 `color-mix(accent 20%, bg2)`）。只画会扫动的亮段时，
   扫到两端的帧里条是空的 —— 加载本来就一两百毫秒，正好被看到就是"还是没条"。
2. **`pointer-events: none`**：条压在表格中间，不能挡住行点击 / hover。
   `z-index: 6` 保证压在 `.table-wrap` 的 sticky 表头上方（表头有自己的层叠上下文）。

### 25.4 实测（`tools/_probe_panel_busy.js`，新增）

真实点击 pill（不 await），280ms 时采样；四个面板全部 `busy=true / visible=true`：

```
1440×900                          1080×720
涨停板   dx/dy 0/0  span 552ms    0/0
红利股   dx/dy 0/0  span 363ms    0/0
热门板块  dx/dy 0/0  span 482ms    0/0
明日推荐  dx/dy 0/0  span 152ms    0/0（280ms 时已加载完，属正常）
::after  260×4  animation wb-panel-sweep  pointer-events none
overSidebar false   aboveThead false      ← 不压左栏、不压表头
控制台错误 none
```

截图：`outputs/_probe_pbusy_hot_sector_live.png`（表格正中一条 260px 的条，上下什么都没有）、
`_probe_pbusy_limit_up_live.png`、`_probe_pbusy_*_forced.png`（强制挂 `.is-busy` 的静态图）。

回归（`tools/_probe_tabbar_bar2.js`）：「全部」tab 在四个 scope 下仍可见（`allBtnVisible true`），
只在全量时 active；四面板仍互斥；主表那条 ui-kit 条 `shadowLayers 2 / hasMaskShadow false`，位置 `dx dy 0`。

## 26. 热门板块改成「行内展开」（2026-11-19 下午）

### 26.1 用户原话与为什么推掉 §24

> 这个点了下钻展示直接在行下面展开

§24 的做法是**整表替换**：点板块 → 10 列的板块榜变成 8 列成分股，计数行换成
「‹ 返回热门板块 · 航空机场 BK0420 · 共 14 只 …」。问题不在数据，在导航感：
一按就"丢了"板块榜，想横着比另一个板块得先点返回；滚动位置也全没了。

现在改成**手风琴**：点板块行 → 只在这一行下面插一条展开行，板块榜原地不动。

### 26.2 结构

```
#hs-tbody
├─ tr.hs-row[data-sector=BK0420].is-open   ← 板块行（左侧一条主色竖条）
├─ tr.hs-exp-row > td[colspan=10]          ← 展开行（整宽一格）
│    └─ div.hs-exp-box
│         ├─ div.hs-exp-head               ← 航空机场 BK0420 · 共 14 只 · 领涨 吉祥航空 +3.04% · 13:42 抓取 [收起]
│         └─ div.hs-exp-scroll             ← max-height: min(480px, 46vh)，内部滚动
│              └─ table.hs-exp-table       ← 8 列小表（表头可点排序、sticky 在小框里）
├─ tr.hs-row …
```

- 列不再分叉：`_hsCols()` 永远返回板块榜那 10 列（去掉 §24 里 `if (_hsDrill) return _ST_TIERS…` 的分支），
  另外新加 `_stCols()` 只给小表用。
- 状态 `_hsDrill` 语义变成「哪个板块被展开了 + 那份成分股」：`{code,name,leader_*,items,sortKey,sortDir,busy,err,at}`。
  同一时刻只有一个（再点别的行会自动挪过去）。
- 渲染入口只剩一处：`_renderHotSector()` 里按 `_hsDrill.code === it.symbol` 决定要不要在该行后拼展开行，
  所以板块榜的自动刷新 / 换档 / 排序 / 筛选都不会把展开状态弄丢。
- 小表默认按涨跌幅降序（领涨股天然第一行 + `.is-leader` 淡红底 + 「领涨」标签）；
  点小表表头只改 `_hsDrill.sortKey/sortDir` 再重绘，不弹 §24 那套筛选菜单（成分股几十只，用不上）。

### 26.3 🔴 两个必须踩住的坑

1. **点击判定顺序**：`ev.target.closest('#hs-tbody tr')` 会先命中**嵌套小表的行**
   （它是 `#hs-tbody` 的后代），于是点成分股被当成点板块行 → 什么都不发生。
   必须先 `closest('.hs-exp-table tbody tr')` 判成分股，再判 `.hs-exp-row`（这格里点空白什么都不做），
   最后才当板块行处理。
2. **`.q-fixed` 的冻结前两列会污染嵌套表**：`.quote-table.q-fixed td:nth-child(1)` / `td:nth-child(2)`
   是 `position:sticky`，展开格本身是第一个 td、小表的第 1/2 列也是后代 td，全会被粘住。
   CSS 里给 `#hs-table tbody tr.hs-exp-row > td` 和 `.hs-exp-table th/td` 都加了
   `position:static !important; left:auto !important; z-index:auto !important; box-shadow:none !important`，
   只让 `.hs-exp-scroll .hs-exp-table thead th` 重新 sticky（在小滚动框里吸顶）。

### 26.4 实测（`tools/_probe_hs_expand.js`，新增）

真实点击单元格（走事件委托），成分股接口在东财 flaky 时会重试 5 次，探针轮询等到位为止：

```
1440×900 / 1080×720
1-初始      boardCols 10  boardRows 100  expCount 0
2-点行      立即出现 1 条展开行「航空机场BK0420 · 成分股加载中…收起」，boardRows 仍 100
3-展开完成  expInnerCols 8  expInnerRows 14  leaderRowIdx 0  leadTag 1
            高度 527（1440）/ 378（1080，被 46vh 压住，inView true）
4-点成分股  详情 flex，标题 吉祥航空
5-返回      展开仍在（14 行，仍在 BK0420 下面）
6-再点同行  expCount 0（收起），boardRows 100
7-点别的行  只有 1 条展开，跟着 BK0473 走（证券Ⅱ 48 只，高度被压到 527，内部滚动）
8-小表排序  点「现价」→ 首行 中金公司
errors none
```

顺手修掉的一个**会卡死页面**的 bug（三个整页表都有）：`if (!force && sig === _hsSig && …) return;`
在列表为空时 `sig` 是空串、和初始 `_hsSig` 相等，于是被判定「数据没变」直接 return，
页面永远停在「加载中…」（东财返回 `stale` 空数组时必现）。三处都加了 `list.length` / `n` 前置判断。

版本：`style.css?v=20261119f`、`app.js?v=20261119h`。
截图：`outputs/_hs_expand_live.png`（1440 展开）、`_hs_expand_other.png`（48 只被内滚压住）、
`_hs_expand_detail.png`（点进吉祥航空）、`_hs_expand_back.png`（返回后展开还在）。

## 27. 热门板块晚上「没数据」的排查与兜底（2026-11-19 晚）

### 27.1 现象

> 为什么会没数据，白天还能看到

22:06 的截图：热门板块整页空白，中间只有一条扫动条；
计数行是「暂无板块数据（非交易日或数据源未更新）」。同一时刻「今日涨停板 (23)」有数据。

### 27.2 逐层排查（结论：只有 `push2.eastmoney.com` 这台主机不通）

| 探测 | 结果 |
|---|---|
| `GET /api/hot_sectors` | `{"code":0,"data":[],"msg":"ok"}` |
| curl 直连 `push2.../api/qt/clist/get?fs=m:90+t:2` | `curl: (56) schannel: server closed abruptly`，body 0 字节 |
| requests（后端同款）直连 | `RemoteDisconnected('Remote end closed connection without response')` |
| requests 走本机代理（`HTTPS_PROXY`） | `ProxyError: Unable to connect to proxy` |
| headless Chrome 内 `fetch` 同一 URL | `Failed to fetch` |
| 同主机 `ulist.np`（22:29 还通，22:40 后） | 也变 0 字节 |
| `push2ex.eastmoney.com`（涨停池） | 618 字节，正常 → 所以涨停板有 23 只 |
| `datacenter-web.eastmoney.com` | 158 字节，正常 |

所以不是代码、不是参数、也不是"板块榜下线"——是**这台机器到 push2 主机的连接在晚上被中途断掉**
（clist / ulist 全挂，curl / requests / 浏览器三种客户端都一样；白天是好的，同一个 URL 中午拿到过 100 个板块）。

### 27.3 为什么会从「有数据」变成「一直空白」

三个原因叠在一起，缺一个都不会白屏：

1. **空结果被写进了缓存**。`api_hot_sectors` 原来无论 `results` 是否为空都执行 `cache_set(cache_key, results)`，
   于是第一次拉空之后，**接下来 60 秒所有人拿到的都是这个空列表**（`msg` 还是 `ok`，前端看不出是失败）。
2. **过期兜底期只有 15 分钟**（`cache_get(ttl=60, stale_ttl=900)`）。22:00 断源，22:15 之后旧数据就彻底没了。
3. **没有落盘快照**。进程一重启（今天就重启过好几次）内存缓存清空，连"昨天的收盘榜"都没有了。

前端那句「暂无板块数据（非交易日或数据源未更新）」又把三种完全不同的情况（真空 / 断源 / 非交易日）混成一句话，
所以看起来像"数据就没了"。

### 27.4 修复

后端 `routes/market_intel.py::api_hot_sectors`：

- 空结果**不再写缓存**（`if not is_stale and cached:` 用真值判断，空列表不算命中）。
- 成功时把榜单落盘到 `backend/data/sector_hot_last.json`；拉不到时读这份快照，回
  `{"msg":"stale","data":[…],"ts":快照时间}`。
- 返回值统一带 `ts`，前端不用再拿"当前时间"冒充抓取时间。

后端 `core/data_service.py::fetch_eastmoney_industry_rank`：

- 两级取数：`clist` → 失败则用 `ulist.np` + 落盘的板块清单 `backend/data/sector_bk_list.json`
  （ulist 与 clist 同主机，只在"clist 路径被限"时有效；板块清单在每次 clist 成功且条数 > 20 时刷新）。
- 超时 15s → **6s**：这条接口要么 200ms 回、要么直接 reset，15s 会让 `/api/hot_sectors`
  单次请求拖到 30s（直连 + 代理各超时一次），前端就一直在转圈。实测现在整次请求 1.02s。

前端 `features.js`：

- 改用自己的 `fetch` 读 `msg` / `ts`：`msg === 'stale'` 时计数行显示
  「数据源未更新，榜单截至 22:00」（`.hs-stale-tag`，琥珀色），而不是「22:33 抓取」。
- 空态的文案改成「暂无板块数据 · 东财板块榜接口暂时连不上 [重试]（拿到一次之后会留快照，断源时显示收盘榜单）」，
  并在 `tbody` 里也绑了「重试」（原来只绑了计数行那个）。

### 27.5 现状与遗留

- 今晚 push2 仍然不通，所以页面还是空态（这时没有任何可显示的真实数据，不编）。
- **明天开盘后第一次成功拉到，就会自动落盘快照 + 板块清单**；之后晚上/断源时会显示上一次的榜单并标注时间。
- 诊断脚本留在 `tools/_probe_em_fetch.js`（浏览器内 fetch 同一 URL，用来区分"CORS"和"真连不上"）。

版本：`app.js?v=20261119i`（后端改动需重启子应用）。
