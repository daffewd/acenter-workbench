"""统一策略网格搜索优化器。

支持三个模块：
  - paper_strategy: 7 个固定池选时策略
  - stock_picker: 4 个全市场选股策略
  - limit_up_predictor: 涨停预测模型（仅 top_k 可调）

优化目标：
  - paper/picker: 综合得分 = 0.6 * 收益率 - 0.4 * 最大回撤
  - predictor: 综合得分 = 命中率（无回撤概念）

网格搜索：枚举用户选中的参数组合，每个组合跑一次回测，按综合得分排序。
"""
from __future__ import annotations

import itertools
import json
import sqlite3
from datetime import datetime
from typing import Callable

# ── 模块注册 ──────────────────────────────────
MODULES = {
    'paper_strategy': {
        'name': '模拟实盘策略',
        'desc': '固定标的池的选时策略（双MA、MACD、RSI、布林突破等）',
    },
    'stock_picker': {
        'name': '选股策略',
        'desc': '全 A 股动态选股策略（动量、超跌反弹、突破、涨停板）',
    },
    'limit_up_predictor': {
        'name': '涨停预测模型',
        'desc': '涨停板预测模型，优化目标是命中率',
    },
}

# predictor 模块没有 STRATEGIES 字典，手动定义
_PREDICTOR_STRATEGY = {
    'limit_up_predict': {
        'name': '涨停预测',
        'desc': '规则初筛 + ML 排序，预测次日涨停板',
        'params': {
            'top_k': {'default': 20, 'min': 5, 'max': 50, 'desc': '预测数量 Top K'},
        },
    }
}


# ════════════════════════════════════════════
# 参数空间查询
# ════════════════════════════════════════════
# paper_strategy 模块通用风控参数（所有策略都附加）
# 用 risk_ 前缀标识，_run_single 会提取出来传给 run_strategy
_RISK_PARAMS = {
    'risk_stop_loss': {
        'default': -8, 'min': -15, 'max': -3,
        'desc': '个股止损线(%)：浮亏达此值强制卖出。-8=亏损8%卖出，0=关闭',
    },
    'risk_circuit': {
        'default': 15, 'min': 5, 'max': 30,
        'desc': '账户熔断阈值(%)：从历史最高净值回撤达此值清仓+冷却，0=关闭',
    },
    'risk_cooldown': {
        'default': 5, 'min': 1, 'max': 15,
        'desc': '熔断后冷却交易日数：期间禁止买入',
    },
}


def list_strategies(module: str) -> list[dict]:
    """返回某模块下所有策略及其参数 schema。"""
    if module == 'paper_strategy':
        from core import paper_strategy
        src = paper_strategy.STRATEGIES
    elif module == 'stock_picker':
        from core import stock_picker
        src = stock_picker.STRATEGIES
    elif module == 'limit_up_predictor':
        src = _PREDICTOR_STRATEGY
    else:
        return []

    out = []
    for sid, s in src.items():
        params = {
            k: {
                'default': v['default'],
                'min': v['min'],
                'max': v['max'],
                'desc': v.get('desc', ''),
            }
            for k, v in s.get('params', {}).items()
        }
        # paper_strategy 模块所有策略附加通用风控参数
        if module == 'paper_strategy':
            for rk, rv in _RISK_PARAMS.items():
                params[rk] = {
                    'default': rv['default'],
                    'min': rv['min'],
                    'max': rv['max'],
                    'desc': rv['desc'],
                    'is_risk': True,
                }
        out.append({
            'id': sid,
            'name': s['name'],
            'desc': s['desc'],
            'params': params,
        })
    return out


# ════════════════════════════════════════════
# 网格生成
# ════════════════════════════════════════════
def _gen_values(default, mn, mx, n_points=4):
    """在 [min, max] 区间生成 n 个候选值（含 default）。"""
    if isinstance(default, int) or (isinstance(default, float) and default == int(default)):
        # 整数参数
        mn, mx = int(mn), int(mx)
        if mx - mn <= n_points:
            return list(range(mn, mx + 1))
        step = max(1, (mx - mn) // (n_points - 1))
        vals = list(range(mn, mx + 1, step))
        if mn not in vals:
            vals.insert(0, mn)
        if mx not in vals:
            vals.append(mx)
        if int(default) not in vals:
            vals.append(int(default))
        return sorted(set(vals))
    else:
        # 浮点参数
        step = (mx - mn) / (n_points - 1)
        vals = [round(mn + i * step, 2) for i in range(n_points)]
        if default not in vals:
            vals.append(round(float(default), 2))
        return sorted(set(vals))


def build_grid(param_schema: dict, selected: dict) -> list[dict]:
    """根据用户选中的参数和候选值生成网格。

    Args:
        param_schema: {param_name: {default, min, max, desc}}
        selected: {param_name: [v1, v2, ...]} 用户指定的候选值列表；
                  若为空则用 _gen_values 自动生成

    Returns:
        [{param_name: value, ...}, ...] 所有组合
    """
    names = []
    value_lists = []
    for name, schema in param_schema.items():
        if name in selected and selected[name]:
            vals = selected[name]
        else:
            vals = _gen_values(schema['default'], schema['min'], schema['max'])
        names.append(name)
        value_lists.append(vals)

    combos = []
    for combo in itertools.product(*value_lists):
        combos.append(dict(zip(names, combo)))
    return combos


# ════════════════════════════════════════════
# 单次回测适配器
# ════════════════════════════════════════════
def _run_single(conn, module: str, strategy_id: str, params: dict,
                start_date: str, end_date: str,
                universe=None, init_cash: float = 1_000_000.0,
                klines_cache: dict | None = None) -> dict:
    """统一调用三个模块的回测函数，返回标准化结果。

    Args:
        klines_cache: paper_strategy 的 K 线缓存，跨多次回测复用，避免重复 SQL
    """
    if module == 'paper_strategy':
        from core import paper_strategy
        if universe is None:
            # 默认用 5 只蓝筹
            universe = [('600519', '贵州茅台'), ('000858', '五粮液'),
                        ('601318', '中国平安'), ('600036', '招商银行'),
                        ('000333', '美的集团')]
        # 从 params 中提取风控参数（避免污染策略自身参数）
        strategy_params = dict(params)
        stop_loss = strategy_params.pop('risk_stop_loss', None)
        circuit = strategy_params.pop('risk_circuit', None)
        cooldown = strategy_params.pop('risk_cooldown', None)
        return paper_strategy.run_strategy(
            conn, strategy_id, strategy_params, universe, start_date, end_date,
            init_cash=init_cash, klines_cache=klines_cache,
            stop_loss_pct=float(stop_loss) if stop_loss is not None else None,
            max_dd_circuit=float(circuit) if circuit is not None else None,
            cooldown_days=int(cooldown) if cooldown is not None else 5,
        )
    elif module == 'stock_picker':
        from core import stock_picker
        return stock_picker.run_picker_strategy(
            conn, strategy_id, params, start_date, end_date,
            init_cash=init_cash,
        )
    elif module == 'limit_up_predictor':
        from core import limit_up_predictor as predictor
        top_k = int(params.get('top_k', 20))
        result = predictor.backtest(conn, start_date, end_date, top_k=top_k)
        # 标准化结构
        if 'error' in result:
            return {'ok': False, 'msg': result['error']}
        return {
            'ok': True,
            'strategy_id': 'limit_up_predict',
            'params': params,
            'start_date': start_date,
            'end_date': end_date,
            '_predictor_result': result,
        }
    return {'ok': False, 'msg': f'未知模块: {module}'}


# ════════════════════════════════════════════
# 评估函数
# ════════════════════════════════════════════
# 默认权重：回撤权重 0.5（与收益持平），更重视风控
DEFAULT_RET_WEIGHT = 0.5
DEFAULT_DD_WEIGHT = 0.5
# 默认最大允许回撤阈值（%），超过直接淘汰
DEFAULT_MAX_DRAWDOWN = 25.0


def evaluate(result: dict, module: str,
             ret_weight: float = DEFAULT_RET_WEIGHT,
             dd_weight: float = DEFAULT_DD_WEIGHT,
             max_drawdown: float = DEFAULT_MAX_DRAWDOWN) -> dict:
    """从回测结果提取标准化指标 + 综合得分。

    Args:
        ret_weight: 收益率权重
        dd_weight:  最大回撤权重
        max_drawdown: 最大允许回撤阈值(%)，超过则 score=-999（淘汰）

    Returns:
        {
            'score': float,         # 综合得分（越大越好）
            'return_pct': float,    # 收益率%
            'max_drawdown': float,  # 最大回撤%（绝对值）
            'win_rate': float,      # 胜率 0-1
            'sharpe': float,        # 夏普
            'n_trades': int,        # 交易次数
            'hit_rate': float,      # 命中率（仅 predictor）
            'eliminated': bool,     # 是否被回撤阈值淘汰
        }
    """
    if module == 'limit_up_predictor':
        r = result.get('_predictor_result', {})
        hit_rate = r.get('overall_hit_rate', 0)
        return {
            'score': round(hit_rate, 6),
            'return_pct': None,
            'max_drawdown': None,
            'win_rate': None,
            'sharpe': None,
            'n_trades': r.get('total_predicted', 0),
            'hit_rate': round(hit_rate, 4),
            'n_days': r.get('n_days', 0),
            'eliminated': False,
        }

    if not result.get('ok'):
        return {'score': -999, 'return_pct': None, 'max_drawdown': None,
                'win_rate': None, 'sharpe': None, 'n_trades': 0,
                'eliminated': True}

    summary = result.get('summary', {})
    account = summary.get('account', {})
    stats = summary.get('stats', {})

    ret = account.get('return_pct', 0) or 0
    dd = abs(stats.get('max_drawdown', 0) or 0)
    win_rate = stats.get('win_rate', 0) or 0
    sharpe = result.get('sharpe', 0) or 0
    n_trades = stats.get('n_trades', 0) or 0
    # 风控触发次数（仅 paper_strategy 模块有）
    n_stop_loss = result.get('n_stop_loss', 0) or 0
    n_circuit = result.get('n_circuit', 0) or 0

    # 回撤硬性阈值：超过直接淘汰
    eliminated = dd > max_drawdown

    # 综合得分 = w1 * 收益率 - w2 * 最大回撤
    score = ret_weight * ret - dd_weight * dd

    # 夏普奖励（风险调整后的收益，夏普 1.0 ≈ +0.3 分）
    score += 0.3 * sharpe

    # 负收益惩罚：避免靠"不交易/亏一点"换低回撤胜出
    if ret < 0:
        score -= abs(ret) * 0.3  # 亏 1% 额外扣 0.3 分

    # 低活跃度惩罚：交易次数过少视为无效策略（5 只股票至少要 5 笔交易）
    min_trades = 5
    if n_trades < min_trades:
        score -= (min_trades - n_trades) * 0.5  # 0 笔交易扣 2.5 分

    # 高回撤额外惩罚：超过 15% 即使没达阈值也压分
    if dd > 15:
        score -= (dd - 15) * 0.5  # 每超 1% 回撤额外扣 0.5 分

    # 淘汰的组合得分置 -999（但不影响展示其原始指标）
    if eliminated:
        score = -999

    return {
        'score': round(score, 4),
        'return_pct': round(ret, 2),
        'max_drawdown': round(dd, 2),
        'win_rate': round(win_rate, 4),
        'sharpe': round(sharpe, 4),
        'n_trades': n_trades,
        'n_stop_loss': n_stop_loss,
        'n_circuit': n_circuit,
        'eliminated': eliminated,
    }


# ════════════════════════════════════════════
# 网格搜索主函数
# ════════════════════════════════════════════
def grid_search(conn, module: str, strategy_id: str, param_grid: list[dict],
                start_date: str, end_date: str,
                universe=None, init_cash: float = 1_000_000.0,
                progress_cb: Callable[[int, str], None] | None = None,
                ret_weight: float = DEFAULT_RET_WEIGHT,
                dd_weight: float = DEFAULT_DD_WEIGHT,
                max_drawdown: float = DEFAULT_MAX_DRAWDOWN) -> dict:
    """执行网格搜索。

    Args:
        param_grid: 参数组合列表（来自 build_grid）
        progress_cb: fn(progress_0_100, message)
        ret_weight: 收益率权重（默认 0.5）
        dd_weight:  最大回撤权重（默认 0.5）
        max_drawdown: 最大允许回撤阈值(%)，超过直接淘汰（默认 25）

    Returns:
        {
            'module', 'strategy_id', 'start_date', 'end_date',
            'n_combos', 'results': [
                {
                    'params': {...},
                    'metrics': {score, return_pct, max_drawdown, ...},
                    'ok': bool,
                    'error': str | None,
                },
            ],
            'best': {...},  # 最高分组合
            'created_at': str,
        }
    """
    def _cb(p, msg):
        if progress_cb:
            try:
                progress_cb(p, msg)
            except Exception:
                pass

    total = len(param_grid)
    results = []
    _cb(2, f'开始网格搜索：{total} 组参数 · 回撤阈值 {max_drawdown}%')

    # K 线缓存：paper_strategy 模块复用，避免每组参数都重新加载 5 只股票 × 360 天的 K 线
    klines_cache: dict = {} if module == 'paper_strategy' else None

    for i, params in enumerate(param_grid):
        pct = 5 + int(90 * i / max(total, 1))
        param_str = ', '.join(f'{k}={v}' for k, v in params.items())
        _cb(pct, f'回测 {i+1}/{total}: {param_str}')

        try:
            result = _run_single(
                conn, module, strategy_id, params,
                start_date, end_date, universe, init_cash,
                klines_cache=klines_cache,
            )
            metrics = evaluate(result, module,
                               ret_weight=ret_weight,
                               dd_weight=dd_weight,
                               max_drawdown=max_drawdown)
            ok = result.get('ok', False)
            error = result.get('msg') if not ok else None
            results.append({
                'params': params,
                'metrics': metrics,
                'ok': ok,
                'error': error,
            })
        except Exception as e:
            results.append({
                'params': params,
                'metrics': {'score': -999, 'eliminated': True},
                'ok': False,
                'error': str(e)[:200],
            })

    # 按综合得分降序排序
    results.sort(key=lambda x: x['metrics'].get('score', -999), reverse=True)
    _cb(98, '排序完成')

    # 最优组合 = 第一个未被淘汰的（淘汰的不算最优）
    best = next((r for r in results if not r['metrics'].get('eliminated', False)), None)
    if best is None:
        best = results[0] if results else None
    n_eliminated = sum(1 for r in results if r['metrics'].get('eliminated', False))
    _cb(100, f'完成：测试 {total} 组，淘汰 {n_eliminated} 组，最优得分 '
             f'{best["metrics"]["score"] if best else "N/A"}')

    return {
        'module': module,
        'strategy_id': strategy_id,
        'start_date': start_date,
        'end_date': end_date,
        'n_combos': total,
        'results': results,
        'best': best,
        'n_eliminated': n_eliminated,
        'ret_weight': ret_weight,
        'dd_weight': dd_weight,
        'max_drawdown': max_drawdown,
        'created_at': datetime.now().isoformat(timespec="seconds"),
    }


# ════════════════════════════════════════════
# 持久化
# ════════════════════════════════════════════
def ensure_tables(conn: sqlite3.Connection):
    """建优化结果表。"""
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS grid_search_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            module TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            start_date TEXT,
            end_date TEXT,
            n_combos INTEGER,
            best_params_json TEXT,
            best_score REAL,
            all_results_json TEXT,
            created_at TEXT
        )
    """)
    conn.commit()


def save_run(conn: sqlite3.Connection, run_result: dict) -> int:
    """保存一次网格搜索结果，返回 run_id。"""
    ensure_tables(conn)
    best = run_result.get('best') or {}
    best_params = best.get('params', {})
    best_score = best.get('metrics', {}).get('score', 0)
    c = conn.cursor()
    c.execute(
        "INSERT INTO grid_search_runs "
        "(module, strategy_id, start_date, end_date, n_combos, "
        " best_params_json, best_score, all_results_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_result['module'],
            run_result['strategy_id'],
            run_result['start_date'],
            run_result['end_date'],
            run_result['n_combos'],
            json.dumps(best_params, ensure_ascii=False),
            best_score,
            json.dumps(run_result['results'], ensure_ascii=False),
            run_result.get('created_at', datetime.now().isoformat()),
        ),
    )
    conn.commit()
    return c.lastrowid


def list_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    """历史优化记录。"""
    c = conn.cursor()
    c.execute(
        "SELECT id, module, strategy_id, start_date, end_date, n_combos, "
        "       best_params_json, best_score, created_at "
        "FROM grid_search_runs ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return [{
        'id': r[0], 'module': r[1], 'strategy_id': r[2],
        'start_date': r[3], 'end_date': r[4], 'n_combos': r[5],
        'best_params': json.loads(r[6]) if r[6] else {},
        'best_score': r[7],
        'created_at': r[8],
    } for r in c.fetchall()]


def get_run(conn: sqlite3.Connection, run_id: int) -> dict | None:
    """某次优化结果详情。"""
    c = conn.cursor()
    c.execute(
        "SELECT id, module, strategy_id, start_date, end_date, n_combos, "
        "       best_params_json, best_score, all_results_json, created_at "
        "FROM grid_search_runs WHERE id=?",
        (run_id,),
    )
    r = c.fetchone()
    if not r:
        return None
    return {
        'id': r[0], 'module': r[1], 'strategy_id': r[2],
        'start_date': r[3], 'end_date': r[4], 'n_combos': r[5],
        'best_params': json.loads(r[6]) if r[6] else {},
        'best_score': r[7],
        'results': json.loads(r[8]) if r[8] else [],
        'created_at': r[9],
    }
