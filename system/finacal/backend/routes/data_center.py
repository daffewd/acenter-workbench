"""数据中心路由：库 / 表 / 字段 / 日期范围 / 覆盖完整性盘点。

扫描 finacal/data 下所有 SQLite 库，对每张表统计行数、字段、日期范围、
股票数与覆盖密度。大表全量聚合较慢（分钟级），采用进程内缓存 + 后台线程
刷新：首次请求触发后台构建并返回 computing，前端轮询直到 ready。
"""

import os
import re
import sqlite3
import threading
import time
from datetime import datetime

from flask import Blueprint, jsonify, request

# 时间轴列优先级（取第一个命中的作为主日期列）
_DATE_COLS = ['date', 'trade_date', 'predict_date', 'buy_date', 'ann_date',
              'end_date', 'report_date', 'trade_day', 'created_at', 'run_at',
              'updated_at']
# 股票代码列优先级
_SYMBOL_COLS = ['symbol', 'ts_code', 'stock_code', 'code']

# 字段含义字典（按列名全局映射，歧义列用 _TABLE_COLUMN_DESC 表级覆盖）
_COLUMN_DESC = {
    'symbol': '股票代码', 'name': '股票名称', 'market': '市场/板块',
    'date': '日期', 'trade_date': '交易日期', 'predict_date': '预测日期（预测产生日）',
    'target_date': '目标验证日（预期涨停日）', 'predicted_for': '预测目标日',
    'buy_date': '买入日期', 'run_at': '运行时间', 'created_at': '创建时间',
    'updated_at': '更新时间', 'verified_at': '验证时间', 'eval_at': '评估时间',
    'open': '开盘价', 'high': '最高价', 'low': '最低价', 'close': '收盘价',
    'volume': '成交量', 'amount': '成交额', 'turnover': '成交额',
    'pct_chg': '涨跌幅%', 'change_pct': '涨跌幅%', 'adj_factor': '复权因子',
    'source': '数据源', 'turnover_rate': '换手率%', 'vol_ratio': '量比',
    'amplitude': '振幅%', 'pe': '市盈率', 'pb': '市净率',
    'mkt_cap': '总市值', 'circ_mc': '流通市值', 'sector': '所属板块',
    'industry': '行业', 'industry_full': '行业全称',
    'strategy': '策略编号', 'strategy_id': '策略 ID', 'strategy_name': '策略名称',
    'score': '综合评分', 'rank': '排名',
    'features_json': '特征快照 JSON', 'factors_json': '因子快照 JSON',
    'params_json': '参数 JSON', 'weights_json': '因子权重 JSON',
    'filters_json': '过滤条件 JSON', 'universe_json': '股票池 JSON',
    'equity_json': '净值曲线 JSON', 'trades_json': '交易明细 JSON',
    'positions_json': '持仓快照 JSON', 'best_params_json': '最优参数 JSON',
    'all_results_json': '全部结果 JSON',
    'actual_limit_up': '次日实际涨停（旧口径）', 'actual_pct': '实际涨跌幅%',
    'actual_d1_touch': '次日是否摸板', 'high_confidence': '是否高置信',
    'hc_prob': '高置信概率', 'market_regime': '当日市场环境',
    'n_predicted': '预测股票数', 'n_hit': '命中数', 'hit_rate': '命中率',
    'verified': '是否已验证', 'n_hc': '高置信股票数', 'n_hc_hit': '高置信命中数',
    'hc_hit_rate': '高置信命中率', 'hc_verified': '高置信是否已验证',
    'n_rows': '当日行情记录数',
    'rsi_14': '14 日 RSI', 'vol_ratio_14': '14 日量比',
    'max_5': '5 日最高价', 'max_10': '10 日最高价', 'max_20': '20 日最高价',
    'avg_close_5': '5 日均价', 'avg_close_14': '14 日均价',
    'mom_5d': '5 日动量', 'mom_10d': '10 日动量', 'mom_20d': '20 日动量',
    'rank_5d': '5 日动量排名', 'rank_10d': '10 日动量排名', 'rank_20d': '20 日动量排名',
    'cash': '现金', 'init_cash': '初始资金', 'position_value': '持仓市值',
    'total_value': '总资产', 'return_pct': '收益率%', 'n_positions': '持仓股票数',
    'qty': '数量（股）', 'quantity': '数量（股）', 'avg_cost': '持仓成本价',
    'buy_price': '买入价', 'action': '买/卖方向', 'side': '买/卖方向',
    'price': '价格', 'fee': '手续费', 'pnl': '盈亏额', 'pnl_pct': '盈亏率%',
    'cash_after': '交易后现金', 'synced': '是否已同步 QMT', 'note': '备注',
    'order_id': '订单号', 'qmt_order_id': 'QMT 订单号', 'buy_order_id': '买入订单号',
    'traded_qty': '成交数量', 'status': '状态', 'message': '消息/描述',
    'start_date': '开始日期', 'end_date': '结束日期', 'hold_mode': '持有模式',
    'hold_days': '持有天数', 'final_value': '期末资产', 'max_drawdown': '最大回撤%',
    'sharpe': '夏普比率', 'win_rate': '胜率%', 'n_trades': '交易次数',
    'n_buys': '买入次数', 'n_sells': '卖出次数', 'n_combos': '参数组合数',
    'best_score': '最优得分', 'module': '模块名',
    'n_recommended': '推荐股票数', 'n_hits': '命中数', 'avg_pct': '平均涨跌幅%',
    'total_return': '累计收益', 'base_price': '基准价（预测日收盘）',
    'actual_close': '实际收盘价', 'hit': '是否命中',
    'top_k': '选股数量', 'enabled': '是否启用', 'is_active': '是否启用',
    'description': '描述', 'definition': '定义', 'formula': '公式',
    'usage': '用法', 'category': '分类', 'term': '术语',
    'email': '邮箱', 'smtp_host': 'SMTP 服务器', 'smtp_port': 'SMTP 端口',
    'smtp_user': 'SMTP 账号', 'smtp_pass': 'SMTP 密码',
    'alert_up_pct': '上涨预警阈值%', 'alert_down_pct': '下跌预警阈值%',
    'alert_cooldown_min': '预警冷却分钟', 'virtual_cash': '虚拟资金',
    'qmt_max_order_amount': 'QMT 单笔最大金额',
    'alert_type': '预警类型', 'sent': '是否已发送',
    'version': '版本号', 'factor_name': '因子名', 'weight': '权重',
    'ic_20d': '20 日 IC', 'id': '主键 ID',
}
# 表级覆盖：(表名, 列名) -> 含义（处理同名列在不同表中的歧义）
_TABLE_COLUMN_DESC = {
    ('limit_up_predictions', 'rank'): '当日预测排名',
    ('recommendations', 'rank'): '当日推荐排名',
}

# 表功能描述（数据中心列表行展示，点开后看字段明细）
_TABLE_DESC = {
    'qfq_daily': '前复权日K行情主表（全市场 2005 年至今）',
    'qfq_date_stats': '行情表逐日记录数统计（覆盖度核算用）',
    'daily_snapshot': '全市场每日快照（PE/PB/市值/换手/量比等）',
    'stock_names': '全市场股票代码与名称清单',
    'stock_industries': '股票行业分类',
    'stock_indicator_daily': '每日技术指标（RSI/量比/均线）',
    'stock_momentum_daily': '每日动量指标与排名',
    'limit_up_predictions': '涨停预测明细（每策略每日 Top-50 双层口径）',
    'limit_up_daily_stats': '涨停预测逐日命中统计（主名单+高置信）',
    'strategies': '自定义推荐策略（因子权重/过滤条件）',
    'recommendations': '每日推荐股票记录',
    'recommendation_eval': '推荐结果验证评估',
    'strategy_recommendations': '分策略每日推荐记录',
    'strategy_daily_stats': '分策略逐日命中统计',
    'strategy_eval': '分策略推荐结果验证',
    'factor_weights': '因子权重与 IC 版本记录',
    'backtest_runs': '策略回测运行记录',
    'picker_strategy_runs': '选股策略回测记录',
    'grid_search_runs': '参数网格搜索记录',
    'sim_account': '模拟组合账户',
    'sim_positions': '模拟组合持仓',
    'sim_trades': '模拟组合交易记录',
    'sim_equity': '模拟组合净值曲线',
    'strategy_sim_account': '分策略模拟账户',
    'strategy_sim_positions': '分策略模拟持仓',
    'strategy_sim_trades': '分策略模拟交易记录',
    'strategy_sim_equity': '分策略模拟净值曲线',
    'paper_account': '模拟实盘账户',
    'paper_positions': '模拟实盘持仓',
    'paper_trades': '模拟实盘交易记录',
    'paper_equity': '模拟实盘净值曲线',
    'paper_strategy_runs': '模拟实盘策略运行记录',
    'qmt_positions': 'QMT 实盘持仓',
    'qmt_trades': 'QMT 实盘成交记录',
    'qmt_trade_log': 'QMT 下单日志',
    'qmt_equity': 'QMT 实盘净值曲线',
    'holdings': '手工录入持仓',
    'transactions': '虚拟交易记录',
    'watchlist': '自选股清单',
    'alert_log': '价格预警发送记录',
    'user_config': '用户配置（邮箱/预警阈值/资金）',
    'knowledge': '股票知识库词条',
}
# 超过该行数则跳过 distinct 统计（后台构建也避免过久）
_DISTINCT_ROW_LIMIT = 5_000_000
_CACHE_TTL = 600  # 秒

_cache = {'ts': 0.0, 'data': None}
_building = False
_lock = threading.Lock()


def _fmt_date(v):
    """归一化日期显示：20260602 -> 2026-06-02，其余原样截前 10 位。"""
    if v is None:
        return None
    v = str(v)
    if re.fullmatch(r'\d{8}', v):
        return f'{v[:4]}-{v[4:6]}-{v[6:]}'
    return v[:10]


def _table_info(c, name, all_names):
    """统计单张表：字段、行数、日期范围、股票数、覆盖密度。"""
    t = {'name': name, 'desc': _TABLE_DESC.get(name, '')}
    cols = []
    for r in c.execute('PRAGMA table_info("%s")' % name):
        cname = r[1]
        cols.append({
            'name': cname,
            'type': (r[2] or '').upper(),
            'desc': _TABLE_COLUMN_DESC.get((name, cname)) or _COLUMN_DESC.get(cname, ''),
        })
    t['columns'] = cols
    colnames = [x['name'] for x in cols]

    # 表占用空间（dbstat 虚拟表，不可用时留空）
    try:
        row = c.execute(
            'SELECT SUM(pgsize) FROM dbstat WHERE name=?', (name,)).fetchone()
        t['size_bytes'] = int(row[0] or 0)
    except Exception:
        pass

    # qfq_daily 用 qfq_date_stats 的聚合值，避免 1500 万行全表 COUNT
    if name == 'qfq_daily' and 'qfq_date_stats' in all_names:
        t['rows'] = c.execute(
            'SELECT COALESCE(SUM(n_rows),0) FROM qfq_date_stats').fetchone()[0]
    else:
        t['rows'] = c.execute('SELECT COUNT(*) FROM "%s"' % name).fetchone()[0]

    date_col = next((k for k in _DATE_COLS if k in colnames), None)
    sym_col = next((k for k in _SYMBOL_COLS if k in colnames), None)
    t['date_col'] = date_col
    t['symbol_col'] = sym_col

    if date_col:
        try:
            dmin, dmax = c.execute(
                'SELECT MIN(substr("%s",1,10)), MAX(substr("%s",1,10)) FROM "%s"'
                % (date_col, date_col, name)).fetchone()
            t['date_min'] = _fmt_date(dmin)
            t['date_max'] = _fmt_date(dmax)
        except Exception:
            pass
        # qfq_daily 走 qfq_date_stats 快路径，不受行数上限约束
        qfq_fast = name == 'qfq_daily' and 'qfq_date_stats' in all_names
        if qfq_fast:
            t['n_dates'] = c.execute(
                'SELECT COUNT(*) FROM qfq_date_stats').fetchone()[0]
        elif t['rows'] and t['rows'] <= _DISTINCT_ROW_LIMIT:
            t['n_dates'] = c.execute(
                'SELECT COUNT(DISTINCT substr("%s",1,10)) FROM "%s"'
                % (date_col, name)).fetchone()[0]
    if sym_col and t['rows'] and t['rows'] <= _DISTINCT_ROW_LIMIT:
        t['n_symbols'] = c.execute(
            'SELECT COUNT(DISTINCT "%s") FROM "%s"' % (sym_col, name)).fetchone()[0]
    # qfq_daily 股票数用全市场清单 stock_names 作为基准
    if name == 'qfq_daily' and 'n_symbols' not in t and 'stock_names' in all_names:
        t['n_symbols'] = c.execute(
            'SELECT COUNT(*) FROM stock_names').fetchone()[0]

    # 覆盖密度 = 实际行数 / (股票数 × 交易日数)
    nd, ns = t.get('n_dates'), t.get('n_symbols')
    if nd and ns:
        t['density'] = round(t['rows'] / (nd * ns), 4)
    return t


def _build(data_dir):
    """全量盘点，返回 overview data 结构。"""
    out = {
        'status': 'ready',
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'databases': [],
        'qfq_recent': [],
        'universe': None,
    }
    for fn in sorted(os.listdir(data_dir)):
        if not fn.endswith('.db'):
            continue
        path = os.path.join(data_dir, fn)
        db = {'name': fn,
              'size_mb': round(os.path.getsize(path) / 1e6, 2),
              'tables': []}
        try:
            conn = sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=15)
        except Exception as e:
            db['error'] = str(e)
            out['databases'].append(db)
            continue
        try:
            c = conn.cursor()
            names = [r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            db['n_tables'] = len(names)
            for name in names:
                try:
                    db['tables'].append(_table_info(c, name, names))
                except Exception as e:
                    db['tables'].append({'name': name, 'error': str(e)})
            db['total_rows'] = sum(t.get('rows', 0) for t in db['tables'])

            # qfq_daily 近 30 日逐日覆盖（依赖 qfq_date_stats + stock_names）
            if fn == 'stock_wealth.db' and 'qfq_date_stats' in names:
                out['qfq_recent'] = [
                    {'date': r[0], 'n_rows': r[1]} for r in c.execute(
                        'SELECT date, n_rows FROM qfq_date_stats '
                        'ORDER BY date DESC LIMIT 30')]
                if 'stock_names' in names:
                    out['universe'] = c.execute(
                        'SELECT COUNT(*) FROM stock_names').fetchone()[0]
        finally:
            conn.close()
        out['databases'].append(db)
    out['total_size_mb'] = round(sum(d['size_mb'] for d in out['databases']), 2)
    out['total_tables'] = sum(d.get('n_tables', 0) for d in out['databases'])
    out['total_rows'] = sum(d.get('total_rows', 0) for d in out['databases'])
    return out


def _start_build(data_dir):
    """后台构建盘点数据（同一时刻仅一个构建线程）。"""
    global _building
    with _lock:
        if _building:
            return
        _building = True

    def _job():
        global _building
        try:
            data = _build(data_dir)
            _cache['data'] = data
            _cache['ts'] = time.time()
        except Exception:
            pass
        finally:
            with _lock:
                _building = False

    threading.Thread(target=_job, daemon=True).start()


def create_data_center_blueprint(deps):
    """创建数据中心 Blueprint。

    依赖：
        data_dir: SQLite 数据文件所在目录（finacal/data）。
    """
    data_dir = deps['data_dir']
    dc_bp = Blueprint('data_center', __name__)

    @dc_bp.route('/api/data_center/overview')
    def api_overview():
        force = request.args.get('refresh') == '1'
        data = _cache['data']
        fresh = data is not None and (time.time() - _cache['ts'] < _CACHE_TTL)
        if force or data is None or not fresh:
            _start_build(data_dir)
        if data is None:
            return jsonify({'code': 0, 'msg': 'ok',
                            'data': {'status': 'computing'}})
        resp = dict(data)
        resp['refreshing'] = force or not fresh
        return jsonify({'code': 0, 'msg': 'ok', 'data': resp})

    return dc_bp
