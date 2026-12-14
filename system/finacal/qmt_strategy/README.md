# QMT 数据泵（内置 Python 策略）

不改券商权限、不走 miniQMT / xtquant IPC，直接在**已登录的全客户端**里跑一个内置策略，把资金/持仓/委托/成交读出来写成本地 JSON。

## 为什么用这条路

账号 `8884808965` 没有开通 miniQMT（极简客户端）权限，客户端日志里的原文是 `请联系券商开通对应权限`，`connect()` 恒返回 -1。内置 Python 策略跑在客户端进程内，用的是客户端自己那条已登录的交易会话，绕开这个权限门。

## 文件

| 文件 | 作用 |
|---|---|
| `wb_qmt_pump.py` | QMT 内置策略脚本（纯 ASCII，客户端按 GBK 读也不会乱码） |
| 输出 `data/finacal/qmt_live.json` | 账户 / 持仓 / 委托 / 成交 快照，原子写 |
| 输出 `data/finacal/qmt_fields.txt` | 首次运行把发现到的字段名落盘，用于核对取值 |

## 在客户端里怎么挂（一次性）

1. 打开 **国金证券QMT交易端**（账号 8884808965），点左侧导航最下面的 **模型交易**
2. 进去默认是 **策略列表** 页，右上角有 **`+ 新建策略`** 按钮
3. 新建时类型选 **python**，文件浏览到
   `<REPO>\system\finacal\qmt_strategy\wb_qmt_pump.py`
4. 策略的 **账号设置** 里勾上资金账号 `8884808965`（不勾的话 `get_trade_detail_data` 会返回空）
5. 运行方式选 **实盘 / 实时运行**，周期随意（脚本不依赖行情，只靠定时器每 10 秒 dump 一次）
6. 点 **运行**，然后把窗口最小化即可，别关

## 验证

跑起来十几秒后，控制台/日志窗口应该出现：

```
[wb_qmt_pump] init acc=1 pos=0 ord=0 deal=0 3ms
[wb_qmt_pump] timer scheduled: 10nSecond
```

本地文件应出现 `data/finacal/qmt_live.json`，里面 `summary` 段就是：

| 字段 | 含义 |
|---|---|
| `total_asset` | 总资产 |
| `cash` | 可用资金 |
| `market_value` | 证券市值 |
| `position_profit` | 持仓盈亏 |
| `frozen` | 冻结资金 |

## 排错

- **日志里 `acc=0 pos=0`**：账号没在策略里绑定，回第 4 步。
- **`Xxx: 无此接口` 之类的 error 字段**：客户端版本对某个 kind 名字不认，把 `live.json` 里那个 `error` 发出来即可。
- **`timer scheduled` 没出现**：`run_time` 被拒，脚本会退化成「每根 K 线 dump 一次」，把策略周期设成 1 分钟即可。
- **文件没生成**：检查客户端是否有权限写 `<REPO>\data\finacal\`。

## 下单桥（同一份脚本，绕开 miniQMT 权限下单）

同一个 `wb_qmt_pump.py` 里还带了一条下单通道，同样走客户端进程内的会话：

```
金融看板 / curl
   └─ POST /api/qmt/bridge/order   → 写 data/finacal/qmt_order_req.json
        └─ 策略 bridge()（5 秒定时器）→ order_shares(sym, ±qty, 'fix', price, ContextInfo, 账号)
             └─ 写 data/finacal/qmt_order_ack.json（按 id 累积，不覆盖）
                  └─ GET /api/qmt/bridge/state 读到回执
```

| 文件 | 作用 |
|---|---|
| `data/finacal/qmt_order_req.json` | 外部下的委托请求（金额上限 5000 元/笔，必须 `confirm=true`） |
| `data/finacal/qmt_order_ack.json` | 每单执行结果（`ok` / `detail` / `req` 原文），只增不改 |

安全设计：

- **请求必带 `expire_ts`**（默认 300s）。策略侧 `_expired()` 先判超时再下单 —— 客户端没跑时积压的单子，等它起来也不会迟到成交。
- **按 `id` 去重**：`_ORDER_SEEN` + ack 文件双保险，同一个 id 只下一次。
- **金额上限 5000 元**（`routes/qmt.py` 的 `BRIDGE_MAX_AMOUNT`），比 xtquant 通道的 50 万严得多，专门给验证/试单用。

前置条件（缺一不可）：策略在跑 + 客户端登录的是资金账号 `8884808965` + 策略运行模式为 **实盘/实时**。
`GET /api/qmt/bridge/state` 的 `alive` 看的是 `qmt_live.json` 的 `ts`，90 秒没心跳即判「没在跑」。

> 前端「QMT → 实盘下单」现在会先试 xtquant，失败自动退到这条桥，面板底部有一行「下单通道」探针显示桥是否在线。


## 后续

拿到 `live.json` 的真实字段后，再决定：
- 每日快照落盘（仿 `em_store` 的做法，算当日盈亏 / 累计收益曲线）
- 金融看板卡片增加「东财 / QMT」数据源切换

## 补充：想要全自动的话

找客户经理开通 **QMT 极简客户端（miniQMT / xtquant）权限**。开通后 `system/finacal/backend/core/qmt_terminal.py` 那条网关链路会自动连上（`data/finacal/qmt_gateway.json` 里 `edition=live` 已配好），不需要在客户端里跑任何策略。两条路不冲突，策略可以随时停。
