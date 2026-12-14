# finacal 缺口 3 风控边界 · 实现落地说明

> 配套设计文档：`docs/finacal_缺口2_3_闭环与风控设计方案.md`
> 实现日期：2026-09-08　状态：代码完成 + 单元/集成验证通过（未重启后端）

## 1. 改动清单

| 文件 | 改动 | 说明 |
|------|------|------|
| `system/finacal/backend/core/risk_guard.py` | 新增（约 300 行） | 风控判断核心模块，R1–R5 全部规则 + 阈值表 + 状态表 |
| `system/finacal/backend/routes/limit_up_predictor.py` | 编辑 `_scheduled_auto_buy._run()` | 主闸门：买前一次全局拦截（R1+R2）+ 飞书告警；循环内策略级副闸门（R3+R4） |
| `system/finacal/backend/core/qmt_strategy.py` | 编辑 `run_strategy_buy()` | 副闸门：函数开头 R3/R4 兜底检查；成交分支 R5 滑点记录 |
| `system/finacal/backend/routes/qmt.py` | 新增 3 路由 | `risk/state` / `risk/release` / `risk/config` |

## 2. 双闸门设计

```
交易日 09:35 定时任务 _scheduled_auto_buy
  └─ 主闸门 check_market_open_preconditions (R1 前置 + R2 回撤，全局一次)
       ├─ 不通过 → 飞书告警 + 跳过当日全部买入
       └─ 通过 → for sid in 策略:
            └─ 副闸门 check_strategy_allowed (R3 连续亏损 / R4 仓位上限)
                 ├─ 不通过 → 该策略 skip（只卖不买）
                 └─ 通过 → run_strategy_buy(...)
                                └─ 副闸门再校验一次（防御手动买入等其它调用方绕过）
                                └─ 成交后 R5 滑点记录（超阈值飞书告警，不拦截）

另：手动买入接口 /api/qmt/strategy/<s>/buy 也走 run_strategy_buy，因此同样受副闸门保护。
```

## 3. 规则明细（默认值，可在 `risk_config` 表覆盖）

| 规则 | 含义 | 默认阈值 | 行为 |
|------|------|----------|------|
| R1 | 交易前置（QMT 连接 + 当日预测数据新鲜度） | — | 任一不满足 → 跳过当日 |
| R2 | 单策略单日回撤熔断 | 3% | 回撤 > 阈值 → 停止当日该策略买入 |
| R3 | 策略连续亏损暂停 | 连续 5 日 return_pct<0 | 暂停该策略买入，需人工解除 |
| R4 | 策略仓位上限 | 单策略持仓 / 全策略总权益 > 20% | 该策略只卖不买 |
| R5 | 滑点监控 | 成交价 vs 预测 close 偏差 > 2% | 记录 + 飞书告警（不拦截） |
| enabled | 总开关 | 1 | 0 = 应急关闭全部风控 |

## 4. "人工解除"为何需要 override 机制（设计纠偏）

初版 `check_strategy_allowed` 每次都从 `qmt_equity` 重算 R3/R4，导致 `release_strategy` 把
`risk_state.active` 置 0 后，**下一次检查会立刻重新熔断**，"人工恢复"形同虚设。

修正方案：
- `release_strategy` 在清除暂停标记的同时，写入一条 `{rule}_override` 有效行（`active=1`，`triggered_at=now`）。
- `check_strategy_allowed` 开头调 `_auto_clear_stale_states`（次日失效）+ 检查 override：
  若存在当日有效的 `{rule}_override`，则该规则**当日放行**。
- 次日 override 自动失效，若权益数据仍触发条件则重新熔断（保守、人工可控）。

## 5. 新增接口

### GET `/api/qmt/risk/state`
返回当前风控配置与暂停状态（可观测）。
```json
{ "code": 0, "data": { "config": {...}, "states": [ {strategy, rule, triggered_at, active, detail}, ... ] } }
```

### POST `/api/qmt/risk/release`
人工解除某策略某规则暂停。Body：
```json
{ "strategy": "s1", "rule": "R3", "by": "operator" }
```
`rule` ∈ {R1,R2,R3,R4,R5}。返回解除结果（当日有效）。

### POST `/api/qmt/risk/config`
更新阈值（可回滚）。单条：`{"key": "drawdown_pct", "value": 5.0}`；
批量：`{"config": {"drawdown_pct": 5.0, "enabled": 0}}`（`enabled=0` 应急关闭全部风控）。

## 6. 验证结果

- **语法**：`py_compile` 对 4 个改动文件全部通过。
- **桩测试（内存 sqlite，无真实 QMT）**：11 项全过
  - 默认/自定义配置读写
  - R1 无客户端拦截、有预测数据不报新鲜度
  - R3 连续 5 日亏损拦截 + 写 state
  - 人工解除后当日放行
  - R4 仓位上限拦截（含加入轻仓策略后仍拦截 / 轻仓策略放行）
  - R5 滑点记录（预测 100 → 成交 103 = 3%）
- **集成冒烟（venv flask 3.1.3）**：`qmt` / `limit_up_predictor`（此前损坏文件）/ `risk_guard` / `qmt_strategy`
  四个模块全部 `import` 成功；3 个风控路由以正确 METHODS 注册。

## 7. 红线与待办

- **仿真盘优先**：实盘启用前必须在仿真盘验证整套闸门。
- **参数不自动生效于实盘**：`risk_config` 阈值需人工显式放宽，不随优化自动下发。
- **未重启**：finacal 后端改动需重启才生效；重启后建议先在仿真盘观察 `risk/state` 与飞书告警。
- 缺口 2（反思→优化回路：L1 权重动态化 / L2 失败归因 / L3 walk-forward）尚未实现，见设计文档。
