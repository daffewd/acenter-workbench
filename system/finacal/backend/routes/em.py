# -*- coding: utf-8 -*-
"""东方财富客户端本地数据路由（东财自选 + 东财持仓）。

数据源：
  - 自选分组：东财客户端本地 SQLite `config/User/<uid>/self_stock.db`
    （客户端运行时实时写入，copy-before-read 只读，绝不影响客户端）
  - 名称/现价/涨跌幅：东财公开行情接口 push2.eastmoney.com（无鉴权，
    与客户端登录态无关；仅股票/ETF/指数类 secid 有效，期货/期权等缺失时留空）
  - 真实持仓：仿真人操作客户端（登录/关弹窗/开交易面板）+ 读屏 OCR，
    见 core/em_grab.py（懒加载，不影响服务启动）

所有接口 URL 以 /api/em/* 开头，与 EMT（掘金交易）路由完全隔离。
"""

import glob
import json
import os
import shutil
import sqlite3
import subprocess
import time
import sys
import tempfile
import threading
import time
import urllib.request

from flask import Blueprint, jsonify, request

# 东财客户端安装根目录（mainfree.exe 所在）
EM_ROOT = os.environ.get('EM_CLIENT_ROOT', r'D:\program\dongfangcaifu')

QUOTE_BATCH = 100        # push2 批量查询每批 secid 数
SINA_BATCH = 150         # 新浪 hq.sinajs.cn 每批代码数（URL 长度留余量）
CACHE_TTL = 60.0         # 整表缓存秒数（客户端写库 + 行情都非高频）

# 全进程缓存（60s），避免每次切页都 copy 库 + 打行情接口
_CACHE = {'ts': 0.0, 'data': None}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# 抓取路由级锁：防两个 POST 同时拉起子进程抢鼠标（文件缓存与子进程内部各有保障）
_EM_GRAB_LOCK = threading.Lock()

# 个股 AI 复盘缓存：同一只票同一天不重复烧 token（force 可绕过）
_STOCK_AI_CACHE = {}
_STOCK_AI_TTL = 6 * 3600.0


def _friendly_llm_err(e):
    """把 urllib 的 SSL/连接栈翻译成人话（原样抛给前端没人看得懂）。"""
    s = '%s' % e
    if '所有模型渠道都失败' in s:
        # 渠道链全挂：把每个渠道的第一句原因压成一行，别把整串堆栈丢给用户
        return '所有模型渠道都连不上（%s），稍后重试' % s.split('（', 1)[-1].rstrip('）')[:180]
    if 'UNEXPECTED_EOF' in s or 'SSL' in s or 'timed out' in s or 'urlopen' in s:
        return '模型接口暂时连不上（网络/上游抖动），稍后重试即可'
    if '不构成投资建议' in s:
        return s
    return 'AI 分析失败：%s' % s


def _grab_via_subprocess(force, extra_args=None, timeout=330):
    """子进程方式抓东财数据（持仓 / --profit 收益分析）。

    实测 flask 进程内直调时 onnx OCR 慢 ~8 倍（首次 90s+/次，整链必超时），
    独立子进程则 ~12s/次、全链 74s——故抓取统一走 `python core/em_grab.py`
    子进程，stdout 最后一行 JSON 即结果。
    """
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        r = subprocess.run(
            [sys.executable, os.path.join('core', 'em_grab.py')] + list(extra_args or []),
            cwd=backend, capture_output=True, text=True, timeout=timeout,
            encoding='utf-8', errors='replace',
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    except subprocess.TimeoutExpired:
        return {'code': 1, 'msg': '抓取超时（%ds），客户端可能弹了异常窗口，请重试' % timeout}
    out = (r.stdout or '')
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith('{'):
            try:
                return json.loads(line)
            except Exception:
                continue
    tail = ((r.stderr or '') + ' ' + out).strip()[-300:]
    return {'code': 1, 'msg': '抓取子进程无有效输出：%s' % tail}


def create_em_blueprint(deps=None):
    """创建东财本地数据 Blueprint（无外部依赖，deps 留空）。"""
    em_bp = Blueprint('em', __name__)

    # 服务启动即后台预热 OCR 模型（首次初始化 ~60-90s，不预热首次抓取必超时）
    try:
        from core.em_grab import warm_ocr
        warm_ocr()
    except Exception:
        pass

    # ─────────────────────────────────────────────
    # 工具函数
    # ─────────────────────────────────────────────

    def _find_self_stock_db():
        """在 config/User/*/self_stock.db 里选最近修改的非 guest 库。"""
        best, best_mtime = None, 0.0
        for p in glob.glob(os.path.join(EM_ROOT, 'config', 'User', '*', 'self_stock.db')):
            if os.path.basename(os.path.dirname(p)) == 'guest':
                continue
            try:
                m = os.path.getmtime(p)
            except OSError:
                continue
            if m > best_mtime:
                best, best_mtime = p, m
        return best

    def _stock_type(mkt, code):
        """市场.代码 → 中文类型标签（A 股按代码段细分）。"""
        if mkt in ('1', '0'):
            c = code
            if mkt == '1':
                if c in ('000001', '000016', '000300', '000905', '000688', '000852'):
                    return '指数'
                if c[:2] in ('51', '56', '58') or c[:2] == '50':
                    return 'ETF'
                if c[:2] == '11':
                    return '转债'
                if c[:2] == '68':
                    return '科创板'
                if c.startswith('6') or c.startswith('9'):
                    return '沪A'
                return '沪'
            if c[:2] in ('15', '16'):
                return 'ETF'
            if c[:2] == '12':
                return '转债'
            if c[:2] == '30':
                return '创业板'
            if c[:3] in ('000', '001', '002', '003'):
                return '深A'
            if c[:2] == '20':
                return '深B'
            return '深'
        fixed = {
            '116': '港股', '117': '港股', '118': '港股',
            '105': '美股', '106': '美股', '107': '美股',
            '150': '基金', '90': '板块', '101': '黄金',
            '113': '期货', '114': '期货', '115': '期货',
            '142': '期货', '220': '期权', '225': '期货',
        }
        return fixed.get(mkt, '其他')

    def _read_groups_http():
        """兜底：本地 self_stock.db 读不到时，走官方同步接口（myfavor.eastmoney.com）。

        前提是客户端**登过**（cookie 持久化在 CEF 里），不需要客户端此刻在跑。
        代价：没有「自选基金 / 持仓股」这类只在本地出现的组，也没有行情（调用方补）。
        """
        try:
            from core import em_watchlist
        except Exception as e:
            return None, '兜底模块不可用: %s' % e
        snap = em_watchlist.snapshot()
        if not snap.get('ok'):
            return None, snap.get('error') or '官方自选接口不可用'
        groups = []
        for g in snap['groups']:
            stocks = []
            for s in g['stocks']:
                mkt = {'SH': '1', 'SZ': '0', 'HK': '116', 'US': '105'}.get(s['market'], '')
                code = s['code']
                stocks.append({
                    'secid': '%s.%s' % (mkt, code) if mkt else code,
                    'market': mkt,
                    'code': code,
                    'type': _stock_type(mkt, code),
                    'added_price': (float(s['add_price'])
                                    if s.get('add_price') not in (None, '', '-') else None),
                    'added_ts': s.get('add_time'),
                })
            groups.append({
                'key': g['gid'], 'name': g['gname'] or g['gid'], 'id': g['gid'],
                'type': 'http', 'version': g.get('ver'),
                'count': len(stocks), 'stocks': stocks,
            })
        groups.sort(key=lambda g: g['count'], reverse=True)
        return groups, None

    def _read_groups():
        """读 self_stock.db 全部分组。返回 (groups, err)。本地库不可用时退到官方接口。"""
        src = _find_self_stock_db()
        if not src:
            groups, _err = _read_groups_http()
            if groups:
                return groups, None
            return None, '未找到东财自选库（config/User/*/self_stock.db），' \
                         '官方接口也没有可用数据，请确认东财客户端已安装/登录过'
        tmp = os.path.join(tempfile.gettempdir(), '_finacal_em_selfstock.db')
        try:
            shutil.copy2(src, tmp)   # 客户端持有写锁，copy 后再读
            con = sqlite3.connect(tmp)
            try:
                rows = con.execute(
                    'SELECT group_key, group_name, group_id, group_type, group_version,'
                    ' stock_code_arr, stock_price_arr FROM selfstock').fetchall()
            finally:
                con.close()
        except Exception as e:
            groups, _err = _read_groups_http()
            if groups:
                return groups, None
            return None, '读取自选库失败: %s' % e
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

        groups = []
        for gkey, gname, gid, gtype, gver, codes, prices in rows:
            code_list = [c.strip() for c in (codes or '').split(',') if c.strip()]
            added = {}
            for item in (prices or '').split(','):
                parts = item.split(':')
                if len(parts) >= 3 and parts[0] and parts[2]:
                    try:
                        added[parts[0]] = {'ts': parts[1], 'price': float(parts[2])}
                    except ValueError:
                        pass
            stocks = []
            for c in code_list:
                mkt, _, code = c.partition('.')
                a = added.get(c, {})
                stocks.append({
                    'secid': c,
                    'market': mkt,
                    'code': code,
                    'type': _stock_type(mkt, code),
                    'added_price': a.get('price'),
                    'added_ts': a.get('ts'),
                })
            groups.append({
                'key': gkey, 'name': gname or gkey, 'id': gid,
                'type': gtype, 'version': gver,
                'count': len(stocks), 'stocks': stocks,
            })
        groups.sort(key=lambda g: g['count'], reverse=True)
        return groups, None

    def _http_json(url, timeout=6):
        req = urllib.request.Request(url, headers={'User-Agent': 'finacal/1.0'})
        with _OPENER.open(req, timeout=timeout) as r:   # 直连，绝不过代理
            return json.loads(r.read().decode('utf-8', 'replace'))

    def _sina_symbol(mkt, code):
        """东财 secid 市场号 -> 新浪代码。py 里返回 None 表示这个市场不做。"""
        if mkt == '1':
            return 'sh' + code
        if mkt == '0':
            return 'sz' + code
        if mkt in ('116', '117', '118'):
            return 'hk' + code
        if mkt in ('105', '106', '107'):
            return 'gb_' + code.lower()
        return None

    def _parse_sina(sym, body):
        """一条 `var hq_str_xxx="a,b,c"` 的主体 -> {name, price, pct}，解析不出返回 None。

        三个市场的字段位完全不同（实测，别混）：
          A 股 sh/sz : 0名称 1今开 2昨收 3现价 4最高 5最低 ...
                       涨跌幅要自己算 (现价-昨收)/昨收
          港股 hk    : 0英文名 1中文名 2今开 3昨收 4最高 5最低 6现价 7涨跌 8涨跌幅%
          美股 gb_   : 0名称 1现价 2涨跌幅% 3时间 4涨跌额 5开 6高 7低 ...
        """
        f = body.split(',')
        try:
            if sym.startswith(('sh', 'sz')):
                if len(f) < 4 or not f[0].strip():
                    return None
                price = float(f[3])
                prev = float(f[2]) if f[2] else 0.0
                if price <= 0:          # 停牌时现价为 0，退回昨收，涨跌幅记 0
                    price, pct = (prev or None), 0.0
                else:
                    pct = ((price - prev) / prev * 100.0) if prev else None
                return {'name': f[0].strip(), 'price': price,
                        'pct': None if pct is None else round(pct, 2)}
            if sym.startswith('hk'):
                if len(f) < 9:
                    return None
                return {'name': (f[1] or f[0]).strip(),
                        'price': float(f[6]) if f[6] else None,
                        'pct': float(f[8]) if f[8] else None}
            if sym.startswith('gb_'):
                if len(f) < 3:
                    return None
                return {'name': f[0].strip(),
                        'price': float(f[1]) if f[1] else None,
                        'pct': float(f[2]) if f[2] else None}
        except (ValueError, IndexError):
            return None
        return None

    def _fetch_quotes_sina(secids):
        """新浪批量补名称/现价/涨跌幅。返回与 _fetch_quotes 同构的 dict。

        为什么不用 push2：push2 对本机 IP 限流极狠（十几次后返回空串），
        urllib 还会被 TLS 指纹掐断；新浪 hq.sinajs.cn 一次几十上百只都稳。
        期货/板块/期权新浪没有对应代码，这些留空由前端显示 —。
        """
        out = {}
        for i in range(0, len(secids), SINA_BATCH):
            pairs = []
            for s in secids[i:i + SINA_BATCH]:
                mkt, _, code = str(s).partition('.')
                sym = _sina_symbol(mkt, code)
                if sym:
                    pairs.append((s, sym))
            if not pairs:
                continue
            url = 'https://hq.sinajs.cn/list=' + ','.join(sym for _s, sym in pairs)
            back = {sym: secid for secid, sym in pairs}
            try:
                req = urllib.request.Request(url, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                    'Referer': 'https://finance.sina.com.cn',
                })
                with _OPENER.open(req, timeout=8) as r:
                    txt = r.read().decode('gbk', 'replace')
            except Exception:
                continue
            for line in txt.splitlines():
                line = line.strip()
                if '="' not in line:
                    continue
                head, _, rest = line.partition('="')
                sym = head.replace('var hq_str_', '').strip()
                body = rest.rstrip('";')
                if not body:
                    continue
                q = _parse_sina(sym, body)
                if not q:
                    continue
                secid = back.get(sym)
                if not secid:
                    continue
                out[secid] = q
                out[str(secid).split('.', 1)[-1]] = q     # 兜底键：仅 code
        return out

    def _fetch_quotes(secids):
        """批量补名称/现价/涨跌幅：先新浪（稳），新浪一只都没拿到才退回 push2。

        返回双键 dict：精确键 'f13.f12'（市场号，与 secid 前缀同体系）
        + 兜底键 'f12'（仅 code）。
        """
        out = _fetch_quotes_sina(secids)
        if out:
            return out
        for i in range(0, len(secids), QUOTE_BATCH):
            batch = secids[i:i + QUOTE_BATCH]
            url = ('https://push2.eastmoney.com/api/qt/ulist.np/get'
                   '?fltt=2&invt=2&fields=f2,f3,f12,f13,f14&secids=' + ','.join(batch))
            try:
                j = _http_json(url)
            except Exception:
                continue
            diff = ((j or {}).get('data') or {}).get('diff') or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            for d in diff:
                code = str(d.get('f12', ''))
                if not code:
                    continue
                q = {
                    'name': d.get('f14', ''),
                    'price': d.get('f2') if isinstance(d.get('f2'), (int, float)) else None,
                    'pct': d.get('f3') if isinstance(d.get('f3'), (int, float)) else None,
                }
                out[code] = q                      # 兜底键
                if d.get('f13') is not None:
                    out['%s.%s' % (d['f13'], code)] = q   # 精确键
        return out

    # ─────────────────────────────────────────────
    # 路由
    # ─────────────────────────────────────────────

    @em_bp.route('/api/em/watchlist')
    def api_em_watchlist():
        """东财自选：全部分组 + 名称/现价/涨跌幅（60s 缓存）。"""
        now = time.time()
        if _CACHE['data'] is not None and now - _CACHE['ts'] < CACHE_TTL:
            return jsonify({'code': 0, 'data': _CACHE['data'], 'cached': True})

        groups, err = _read_groups()
        if err:
            return jsonify({'code': 1, 'msg': err}), 503

        all_secids = []
        seen = set()
        for g in groups:
            for s in g['stocks']:
                if s['secid'] not in seen:
                    seen.add(s['secid'])
                    all_secids.append(s['secid'])
        quotes = _fetch_quotes(all_secids)

        # 行情挂接：先精确键 'f13.code'（如 '1.000001'=上证指数 ≠ '0.000001'=平安银行），
        # 再 code 兜底；期货/板块等 push2 查不到的自然留空
        for g in groups:
            for s in g['stocks']:
                q = quotes.get(s['secid']) or quotes.get(s['code'])
                if q:
                    s['name'] = q['name']
                    s['price'] = q['price']
                    s['pct'] = q['pct']
                else:
                    s.setdefault('name', '')
                    s.setdefault('price', None)
                    s.setdefault('pct', None)

        src = _find_self_stock_db()
        data = {
            'groups': groups,
            'group_count': len(groups),
            'stock_total': len(all_secids),
            'source': src,
            'source_mtime': os.path.getmtime(src) if src else None,
            'fetched_at': now,
        }
        _CACHE.update(ts=now, data=data)
        return jsonify({'code': 0, 'data': data})

    @em_bp.route('/api/em/watchlist/refresh')
    def api_em_watchlist_refresh():
        """强制刷新（清缓存后重新拉取）。"""
        _CACHE.update(ts=0.0, data=None)
        return api_em_watchlist()

    @em_bp.route('/api/em/watchlist/codes')
    def api_em_watchlist_codes():
        """东财自选的 A 股代码清单（轻量，给 A股页「东财自选」scope 用）。

        Query: ?group=自选股  分组名，缺省取股数最多的组
        返回 {group, total, codes:[6位代码]}；行情由 /api/quotes?scope=emwatch 补。
        """
        gname = (request.args.get('group') or '自选股').strip()
        try:
            from core import em_watchlist
        except Exception as e:
            return jsonify({'code': 1, 'msg': 'em_watchlist 不可用：%s' % e}), 500
        try:
            codes = em_watchlist.a_codes(gname)
        except Exception as e:
            return jsonify({'code': 1, 'msg': str(e)}), 500
        if not codes:
            return jsonify({'code': 1,
                            'msg': '拿不到东财自选（本地 self_stock.db 与官方接口都没数据）'}), 503
        return jsonify({'code': 0, 'data': {
            'group': gname, 'total': len(codes), 'codes': codes,
        }})

    @em_bp.route('/api/em/cookie/probe')
    def api_em_cookie_probe():
        """登录态探针：两个域的 cookie 还在不在。

        `.18.cn`（证券交易/收益分析）和 `.eastmoney.com`（门户账号/自选）是两套，
        掉哪一个都是**静默**失效——收益分析退旧快照、自选拉不到，都不报错。
        Query: ?live=1 额外打一发真实接口，确认「cookie 在且能用」（多 1~2 个请求）。
        """
        try:
            from core import em_web
        except Exception as e:
            return jsonify({'code': 1, 'msg': 'em_web 不可用：%s' % e}), 500
        live = str(request.args.get('live') or '').lower() in ('1', 'true', 'yes')
        try:
            data = em_web.probe(live=live)
        except Exception as e:
            import traceback
            return jsonify({'code': 1, 'msg': str(e),
                            'trace': traceback.format_exc()}), 500
        return jsonify({'code': 0, 'data': data})

    @em_bp.route('/api/em/session/wake', methods=['POST'])
    def api_em_session_wake():
        """唤醒东财 `.18.cn` 会话：让客户端真打开一次「收益分析」页（不做 OCR 解析）。

        场景：客户端停在行情/自选页时，`.18.cn` 的**服务端**会话会过期 —— Cookie 库里
        `jyweb_session` 还在（exp 2027-12，没过期），接口却回「您的登录已超时」，探针
        也看不出（除非 ?live=1）。只有真打开收益分析页才会续会话。
        约 20~60s，期间接管鼠标键盘；完成后用 em_web.available() 验证是否续上。
        """
        if not _EM_GRAB_LOCK.acquire(blocking=False):
            return jsonify({'code': 1, 'msg': '已有一次抓取在进行中，请稍候'}), 200
        try:
            r = _grab_via_subprocess(True, extra_args=['--wake'], timeout=300)
        except Exception as e:
            return jsonify({'code': 1, 'msg': '唤醒失败：%s' % (str(e) or e.__class__.__name__)}), 200
        finally:
            _EM_GRAB_LOCK.release()
        av = ((r.get('data') or {}).get('available') or {})
        if r.get('code') == 0 and not av.get('ok'):
            return jsonify({'code': 1,
                            'msg': '页面已打开但会话仍未续上：%s' % (av.get('msg') or '未知'),
                            'data': r.get('data')}), 200
        return jsonify(r)

    @em_bp.route('/api/em/session/guard')
    def api_em_session_guard():
        """登录态守卫状态：上次校验/拉起时间、是否还允许自动拉起、下次定时。

        定时策略见 core/em_session_guard：每天 18:00 校验一次，失效自动拉起客户端。
        """
        try:
            from core import em_session_guard as guard
            return jsonify({'code': 0, 'data': guard.status()})
        except Exception as e:
            return jsonify({'code': 1, 'msg': '守卫不可用：%s' % e}), 200

    @em_bp.route('/api/em/session/guard/check', methods=['POST'])
    def api_em_session_guard_check():
        """立刻校验一次；失效且没被节流就自动拉起东财客户端续会话。

        会阻塞到拉起结束（20~60s，期间接管鼠标键盘），前端要显示进度别让人以为卡死。
        body: {"allow_wake": true|false, "trigger": "page"|"manual"}
        """
        body = request.get_json(silent=True) or {}
        allow = body.get('allow_wake')
        allow = True if allow is None else bool(allow)
        trigger = str(body.get('trigger') or 'manual')[:20]
        try:
            from core import em_session_guard as guard
            return jsonify({'code': 0, 'data': guard.check(trigger=trigger, allow_wake=allow)})
        except Exception as e:
            import traceback
            return jsonify({'code': 1, 'msg': '校验失败：%s' % (str(e) or e.__class__.__name__),
                            'trace': traceback.format_exc()}), 200

    def _attach_live_prices(c):
        """给持仓叠一层实时行情。

        为什么必须叠：客户端读屏是**抓取那一刻**的价格（缓存常常是几个小时前的，
        隔夜就是昨天的收盘价），直接把那份「最新价」画到界面上，市值/浮动盈亏全是过期的。
        所以成本价不动（那是账户事实），价格相关的派生字段一律按实时价重算：
        price / pnl / pct / mkt_value，并把 OCR 原值存到 ocr_* 供前端对照说明。

        行情拿不到时（停牌、代码不认、网络失败）保持 OCR 值并标 live=false，
        前端据此提示「这是抓取时的价」，不假装是实时的。
        """
        if not c or not c.get('positions'):
            return c
        rows = c['positions']
        codes = [str(p.get('code') or '').strip() for p in rows]
        codes = [s for s in codes if s]
        try:
            from core.data_service import fetch_sina_quotes
            qm = fetch_sina_quotes(codes) or {}
        except Exception as e:
            print('[em positions live] %s' % e)
            qm = {}
        n = 0
        for p in rows:
            code = str(p.get('code') or '').strip()
            q = qm.get(code)
            px = (q or {}).get('price')
            if not px:
                p['live'] = False
                continue
            p.setdefault('ocr_price', p.get('price'))
            p.setdefault('ocr_pnl', p.get('pnl'))
            p.setdefault('ocr_pct', p.get('pct'))
            p['price'] = round(float(px), 3)
            p['live'] = True
            p['live_chg'] = (q or {}).get('change_pct')   # 当日涨跌幅，别跟持仓盈亏混
            if (q or {}).get('name'):
                p['live_name'] = q.get('name')
            qty, cost = p.get('qty'), p.get('cost')
            if isinstance(qty, (int, float)) and isinstance(cost, (int, float)) and cost:
                p['pnl'] = round((p['price'] - cost) * qty, 2)
                p['pct'] = round((p['price'] / cost - 1) * 100, 3)
                p['mkt_value'] = round(p['price'] * qty, 2)
            n += 1
        c['live_at'] = time.time()
        c['live_count'] = n
        # live = 全部持仓都拿到了实时价；部分拿到时前端按 live_count/总数 说明
        c['live'] = bool(n and n == len(rows))
        return c

    @em_bp.route('/api/em/positions', methods=['GET', 'POST'])
    def api_em_positions():
        """东财真实持仓：仿真人操作客户端 + 读屏 OCR（约 15-90s，会短暂接管鼠标）。

        GET  → 只读文件缓存（可能过期：stale=true / age_sec 表示多久前抓的），无缓存返回 null
        POST → 子进程真抓；body 可选 {"force": true} 绕过缓存
        core.em_grab 懒加载，OCR 依赖缺失/客户端未装时只影响本接口，不拖累整个服务。
        """
        from core.em_grab import cached_positions
        if request.method == 'GET':
            return jsonify({'code': 0, 'data': _attach_live_prices(cached_positions())})
        body = request.get_json(silent=True) or {}
        if not body.get('force'):
            c = cached_positions()
            if c:
                return jsonify({'code': 0, 'data': _attach_live_prices(c)})
        if not _EM_GRAB_LOCK.acquire(blocking=False):
            return jsonify({'code': 1, 'msg': '已有一次抓取在进行中，请稍候'}), 200
        try:
            r = _grab_via_subprocess(force=True)
            if r.get('code') == 0 and isinstance(r.get('data'), dict):
                r['data'] = _attach_live_prices(r['data'])
            return jsonify(r)
        except Exception as e:
            return jsonify({'code': 1, 'msg': '东财持仓抓取失败：%s' % (str(e) or e.__class__.__name__)}), 200
        finally:
            _EM_GRAB_LOCK.release()

    @em_bp.route('/api/em/profit', methods=['GET', 'POST'])
    def api_em_profit():
        """东财收益分析：交易面板左菜单「收益分析」页 OCR（5 周期逐个读数）。

        GET  → 只读文件缓存（1 天内有效，数据变化慢；手动抓取可强制刷新），无缓存返回 null
        POST → 子进程真抓；body 可选 {"force": true} 绕过缓存
        与持仓共用 _EM_GRAB_LOCK——两者都要接管同一客户端的鼠标/键盘。
        """
        from core.em_grab import cached_profit
        if request.method == 'GET':
            return jsonify({'code': 0, 'data': cached_profit()})
        body = request.get_json(silent=True) or {}
        if not body.get('force'):
            c = cached_profit()
            if c:
                return jsonify({'code': 0, 'data': c})
        if not _EM_GRAB_LOCK.acquire(blocking=False):
            return jsonify({'code': 1, 'msg': '已有一次抓取在进行中，请稍候'}), 200
        try:
            r = _grab_via_subprocess(force=True, extra_args=['--profit'], timeout=480)
            return jsonify(r)
        except Exception as e:
            return jsonify({'code': 1, 'msg': '东财收益抓取失败：%s' % (str(e) or e.__class__.__name__)}), 200
        finally:
            _EM_GRAB_LOCK.release()

    def _refresh_arg():
        return (request.args.get('refresh') or '').strip() in ('1', 'true', 'yes', 'force')

    @em_bp.route('/api/em/profit/api')
    def api_em_profit_api():
        """当月明细（收益日历 + 累计 + 当日收益）。

        数据源：**本地每日快照** core/em_store（每天只拉一次东财，历史月不再请求）。
          month=YYYY-MM   可选，翻看历史月份（历史月走 em_web 的 60s 内存缓存）
          refresh=1       强制重建今天的快照（页面上「刷新」按钮）
        """
        from core import em_web, em_store
        month = (request.args.get('month') or '').strip() or None
        cur = time.strftime('%Y-%m')
        try:
            if month and month != cur:
                snap = em_web.snapshot(month)
                snap['source'] = 'api'
                snap['stale'] = False
            else:
                snap = em_store.current_month(_refresh_arg())
        except Exception as e:
            return jsonify({'code': 1, 'msg': '收益接口调用失败：%s' % (str(e) or e.__class__.__name__)}), 200
        if not snap.get('ok'):
            msg = snap.get('msg') or (snap.get('total') or {}).get('msg') \
                or (snap.get('month') or {}).get('msg') or '接口不可用'
            return jsonify({'code': 1, 'msg': msg, 'data': snap}), 200
        return jsonify({'code': 0, 'data': snap})

    @em_bp.route('/api/em/profit/api/year')
    def api_em_profit_api_year():
        """某一年的逐月收益（历史年不变，走 em_web 内存缓存）。?year=YYYY"""
        from core import em_web
        try:
            year = int(request.args.get('year') or 0) or None
        except ValueError:
            year = None
        r = em_web.profit_year(year)
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/trend')
    def api_em_profit_api_trend():
        """区间曲线。?unit=W|M|Y|P1Y|ALL&mode=asset|profit|profitrate&index=000300.SH

        读本地当日缓存（_trend.json，一天一次）；unit=ALL 直接由快照的月度序列重建。
        """
        from core import em_store
        unit = (request.args.get('unit') or 'ALL').strip().upper()
        mode = (request.args.get('mode') or 'profit').strip()
        index = (request.args.get('index') or '').strip() or None
        r = em_store.trend(unit, mode, index, force=_refresh_arg())
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/series')
    def api_em_profit_api_series():
        """按粒度取趋势序列。?grain=D|W|M|Y&mode=asset|profit|profitrate&index=000300.SH

        2026-11-24 收益 tab 改版：日（近一年逐日）/ 周（近一年按周聚合）/
        月（全部月份）/ 年（全部年份）。口径与 trend 一致，前端只认 mode。
        """
        from core import em_store
        grain = (request.args.get('grain') or 'M').strip().upper()[:1]
        mode = (request.args.get('mode') or 'profit').strip()
        index = (request.args.get('index') or '').strip() or None
        r = em_store.series(grain, mode, index)
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/backfill', methods=['GET', 'POST'])
    def api_em_profit_api_backfill():
        """补录缺失交易日。GET=只看缺哪几天，POST=立刻补一次。

        背景：东财会话是服务端过期，客户端没开的那几天根本拉不到数据，日趋势里就少了
        那几个点（2026-11-26/27 就是这么缺的，老版本还把它误标成「休市」）。
        东财 P1Y 一次返回整年日频 → 重拉一次即补齐；后台线程每小时还会自己试。
        """
        from core import em_store
        if request.method == 'POST':
            r = em_store.backfill(force=True)
            return jsonify({'code': 0 if r.get('ok') else 1,
                            'msg': r.get('msg') or '', 'data': dict(r,
                            status=em_store.backfill_status())}), 200
        return jsonify({'code': 0, 'msg': '', 'data': em_store.backfill_status()}), 200

    @em_bp.route('/api/em/profit/api/monthly')
    def api_em_profit_api_monthly():
        """全历史逐月：收益额 + 月收益率 + 基准月收益率 + 累计收益率。"""
        from core import em_store
        r = em_store.monthly(_refresh_arg())
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/yearly')
    def api_em_profit_api_yearly():
        """按年汇总（年收益额 / 年收益率链式 / 涨跌月数 / 最好最差月）。"""
        from core import em_store
        r = em_store.yearly(_refresh_arg())
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/stats')
    def api_em_profit_api_stats():
        """交易画像。?unit=ALL —— 交易次数/胜率/盈亏比 + 击败投资者比例 + 资产构成。"""
        from core import em_store
        unit = (request.args.get('unit') or 'ALL').strip().upper()
        r = em_store.stats(unit, _refresh_arg())
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/status')
    def api_em_profit_api_status():
        """本地快照状态：数据日期 / 天数 / 体积 / 是否 stale。"""
        from core import em_store
        return jsonify({'code': 0, 'data': em_store.status()}), 200

    @em_bp.route('/api/em/profit/api/contrib')
    def api_em_profit_api_contrib():
        """某一天的收益贡献（按标的）。?date=YYYY-MM-DD"""
        from core import em_web
        date = (request.args.get('date') or '').strip() or time.strftime('%Y-%m-%d')
        r = em_web.profit_contrib(date)
        return jsonify({'code': 0 if r.get('ok') else 1, 'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/profit/api/check')
    def api_em_profit_api_check():
        """自检：客户端 cookie 在不在、接口通不通（排查「抓不到」时先看这里）。"""
        from core import em_web
        ok, msg = em_web.available()
        jar = em_web.cookie_jar()
        return jsonify({'code': 0, 'data': {
            'ok': ok, 'msg': msg,
            'cookie_names': sorted(jar.keys()),
            'uid': jar.get('jyweb_uid') or '',
            'has_session': bool(jar.get('jyweb_session')),
        }})

    # ── 个股：历史成交 + AI 持仓复盘（数据源 jywgmix 会话，不读屏）─────────
    def _live_price(code):
        """单只标的实时价（新浪）。拿不到返回 None —— 绝不用假数据顶上。"""
        from core import em_trades
        mkt = em_trades.market_id(code)
        if not mkt:
            return None
        q = _fetch_quotes_sina(['%s.%s' % (mkt, code)]).get(code) or {}
        px = q.get('price')
        return px if isinstance(px, (int, float)) and px > 0 else None

    def _apply_live(ctx):
        """把持仓现价换成实时价并重算市值/现金流盈亏。

        持仓缓存来自读屏（可能是隔夜甚至更久，带 stale 标记），拿它当「现价」
        喂模型会得出过期结论。新浪一只票一次请求，成本可忽略。
        """
        pos = ctx.get('position')
        if not pos:
            return ctx
        px = _live_price(ctx.get('code') or pos.get('code') or '')
        if not px:
            return ctx
        s = ctx.get('summary') or {}
        qty = pos.get('qty') or 0
        pos = dict(pos)
        pos['price'] = px
        pos['price_source'] = 'sina_live'
        if pos.get('cost'):
            pos['pnl'] = round((px - pos['cost']) * qty, 2)
            pos['pct'] = round((px / pos['cost'] - 1) * 100, 3)
        ctx = dict(ctx)
        ctx['position'] = pos
        ctx['mkt_value'] = round(px * qty, 2)
        if (s.get('buy') or {}).get('amount') is not None:
            ctx['total_pnl'] = round(
                ctx['mkt_value'] + (s.get('sell') or {}).get('amount', 0)
                - (s.get('buy') or {}).get('amount', 0)
                - s.get('fee_total', 0) + (s.get('dividend') or {}).get('amount', 0), 2)
        return ctx

    @em_bp.route('/api/em/stock/trades')
    def api_em_stock_trades():
        """单只股票的历史成交流水 + 交易画像 + 当前持仓。?code=601288&cache=0

        数据源是东财账户分析的「持仓+交易合并流水」，靠客户端 cookie 里的
        jyweb_session 直连；没登录过交易面板时会返回 ok=False（不编数据）。
        """
        from core import em_trades
        code = (request.args.get('code') or '').strip()
        if not code:
            return jsonify({'code': 1, 'msg': '缺少 code 参数'}), 400
        use_cache = request.args.get('cache') not in ('0', 'false', 'no')
        if use_cache:
            r = _apply_live(em_trades.analyze_context(code))
        else:
            r = em_trades.fetch(code, use_cache=False)
        return jsonify({'code': 0 if r.get('ok') else 1,
                        'msg': r.get('msg') or '', 'data': r}), 200

    @em_bp.route('/api/em/stock/ai', methods=['GET', 'POST'])
    def api_em_stock_ai():
        """结合真实成交流水，让模型做一次持仓复盘。?code=601288&name=农业银行

        GET  → 只读缓存（同一天同一只股票不重复烧 token）
        POST → 真分析；body {"code","name","force":true} 强制重算
        """
        from core import em_trades
        body = request.get_json(silent=True) or {}
        code = (body.get('code') or request.args.get('code') or '').strip()
        name = (body.get('name') or request.args.get('name') or '').strip()
        force = bool(body.get('force'))
        if not code:
            return jsonify({'code': 1, 'msg': '缺少 code 参数'}), 400

        day = time.strftime('%Y-%m-%d')
        ckey = '%s|%s' % (code, day)
        hit = _STOCK_AI_CACHE.get(ckey)
        if hit and not force and time.time() - hit[0] < _STOCK_AI_TTL:
            return jsonify({'code': 0, 'data': {**hit[1], 'cached': True}}), 200
        if request.method == 'GET' and not hit:
            return jsonify({'code': 1, 'msg': '尚无缓存，请 POST 触发分析', 'data': None}), 200

        ctx = _apply_live(em_trades.analyze_context(code))
        if not ctx.get('ok'):
            return jsonify({'code': 1, 'msg': ctx.get('msg') or '取不到成交流水', 'data': ctx}), 200
        try:
            from core import llm_helper
            text = llm_helper.analyze_stock(ctx, name=name)
            used = getattr(llm_helper, 'LAST_PROVIDER', '')
        except Exception as e:
            msg = _friendly_llm_err(e)
            # 模型接口抖动时别把界面清空：有旧结果就继续显示，并标注刷新失败
            if hit:
                return jsonify({'code': 0, 'data': {**hit[1], 'cached': True,
                                                    'warn': '刷新失败，显示上次结果：%s' % msg}}), 200
            return jsonify({'code': 1, 'msg': msg, 'data': ctx}), 200

        data = {
            'code': code, 'name': name, 'text': text, 'llm_provider': used,
            'summary': ctx.get('summary'), 'position': ctx.get('position'),
            'total_pnl': ctx.get('total_pnl'), 'realized_est': ctx.get('realized_est'),
            'total': ctx.get('total'), 'generated_at': time.time(),
        }
        _STOCK_AI_CACHE[ckey] = (time.time(), data)
        return jsonify({'code': 0, 'data': data}), 200

    # ── 持仓下钻：AI 诊断（技术面 + 消息面 + 持仓面，见 core/pos_ai.py）──────
    #   GET  /api/em/pos/ai?code=601288               只读缓存（展开时先探一下）
    #   POST /api/em/pos/ai  {code,name,pos,force}    真分析（首次 10~30 秒）
    # 为什么不做成流式：模型单次 700~950 字，前端一个骨架屏等 10 几秒即可，
    # 加 SSE 要改网关与前端事件循环，收益不大。
    _POS_AI_CACHE = {}
    _POS_AI_TTL = 6 * 3600.0

    @em_bp.route('/api/em/pos/ai', methods=['GET', 'POST'])
    def api_em_pos_ai():
        body = request.get_json(silent=True) or {}
        code = (body.get('code') or request.args.get('code') or '').strip()
        name = (body.get('name') or request.args.get('name') or '').strip()
        force = bool(body.get('force'))
        pos = body.get('pos') or {}
        if not isinstance(pos, dict):
            pos = {}
        if not code:
            return jsonify({'code': 1, 'msg': '缺少 code 参数'}), 400

        ckey = '%s|%s' % (code, time.strftime('%Y-%m-%d'))
        hit = _POS_AI_CACHE.get(ckey)
        if hit and not force and time.time() - hit[0] < _POS_AI_TTL:
            return jsonify({'code': 0, 'data': {**hit[1], 'cached': True}}), 200
        if request.method == 'GET':
            return jsonify({'code': 1, 'msg': '尚无缓存，请 POST 触发分析', 'data': None}), 200

        from core import pos_ai
        try:
            data = pos_ai.analyze(code, name=name, pos=pos)
        except Exception as e:
            msg = _friendly_llm_err(e)
            if hit:
                return jsonify({'code': 0, 'data': {**hit[1], 'cached': True,
                                                    'warn': '刷新失败，显示上次结果：%s' % msg}}), 200
            return jsonify({'code': 1, 'msg': msg, 'data': None}), 200
        _POS_AI_CACHE[ckey] = (time.time(), data)
        return jsonify({'code': 0, 'data': data}), 200

    # ── 持仓「一行 AI 观点」：技术面 + 资金面 + 交易画像，一次轻量调用 ──────
    #   GET  /api/em/stock/brief?codes=601288,159937   只读缓存（进页面点亮已有结论）
    #   POST /api/em/stock/brief                       单只 {code,name,force}
    #   POST /api/em/stock/brief/batch                 批量 {items:[{code,name}],force}
    # 为什么批量放在后端：4 只票串行要 2 分钟，前端各发一次会把网关打到限流。
    # 这里限 2 并发（实测 amd 渠道 3 并发开始偶发 429/断连），40~70 秒能跑完 4 只。
    _BRIEF_CACHE = {}
    _BRIEF_TTL = 3 * 3600.0
    _BRIEF_WORKERS = 2
    # 结论落盘：一天一个文件（data/em_brief/YYYY-MM-DD.json），几 KB 而已。
    # 为什么必须落盘：之前只在内存，重启清空 → 界面上按钮全灰、用户以为功能坏了；
    # 而且这些建议本身有复盘价值（同一只票不同日期的判断可以对照）。
    _BRIEF_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'em_brief')
    _BRIEF_FILE_MTIME = {}          # day -> 已加载文件的 mtime，避免每次读盘

    def _brief_path(day):
        return os.path.join(_BRIEF_DIR, '%s.json' % day)

    def _brief_load(day):
        """把某天的落盘结果读进内存（内存里更新的保留）。"""
        p = _brief_path(day)
        try:
            st = os.stat(p)
        except OSError:
            return
        if _BRIEF_FILE_MTIME.get(day) == st.st_mtime:
            return
        try:
            with open(p, 'r', encoding='utf-8') as f:
                rows = json.load(f)
        except Exception as e:
            print('[brief] 读缓存失败 %s: %s' % (p, e))
            return
        if not isinstance(rows, dict):
            return
        for code, data in rows.items():
            if not isinstance(data, dict) or not data.get('ok'):
                continue
            ckey = '%s|%s' % (code, day)
            if ckey not in _BRIEF_CACHE:
                _BRIEF_CACHE[ckey] = (data.get('generated_at') or 0, data)
        _BRIEF_FILE_MTIME[day] = st.st_mtime

    def _brief_dump(day):
        """当天全部结论整份重写（一天就几条，增量没必要）。"""
        rows = {}
        for ckey, (_ts, data) in list(_BRIEF_CACHE.items()):
            code, _, d = ckey.partition('|')
            if d == day and data.get('ok'):
                rows[code] = data
        if not rows:
            return
        try:
            os.makedirs(_BRIEF_DIR, exist_ok=True)
            tmp = _brief_path(day) + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(rows, f, ensure_ascii=False, indent=1)
            os.replace(tmp, _brief_path(day))
            _BRIEF_FILE_MTIME.pop(day, None)
        except Exception as e:
            print('[brief] 写缓存失败: %s' % e)

    def _brief_one(code, name='', force=False):
        from core import llm_helper, stock_brief
        day = time.strftime('%Y-%m-%d')
        _brief_load(day)
        ckey = '%s|%s' % (code, day)
        hit = _BRIEF_CACHE.get(ckey)
        if hit and not force and time.time() - hit[0] < _BRIEF_TTL:
            return dict(hit[1], cached=True)
        try:
            ctx = _apply_live(stock_brief.build_ctx(code))
            if not ctx.get('ok'):
                return {'code': code, 'name': name, 'ok': False,
                        'msg': ctx.get('msg') or '取不到持仓/成交数据'}
            text, used = llm_helper.analyze_brief(ctx, name=name)
        except Exception as e:
            return {'code': code, 'name': name, 'ok': False, 'msg': _friendly_llm_err(e)}
        data = {
            'code': code, 'name': name, 'ok': True,
            'text': text, 'llm_provider': used,
            'position': ctx.get('position'), 'total_pnl': ctx.get('total_pnl'),
            'tech': ctx.get('tech'), 'generated_at': time.time(),
            # 事实条随结论一起回：批量生成时前端就不用再逐只补拉 /facts
            'facts': {
                'position': {k: (ctx.get('position') or {}).get(k)
                             for k in ('qty', 'cost', 'price', 'pnl', 'pct')},
                'avg_buy_price': ((ctx.get('summary') or {}).get('buy') or {}).get('avg_price'),
                'realized_est': ctx.get('realized_est'),
                'total_pnl': ctx.get('total_pnl'),
                'tech': ctx.get('tech') or {}, 'flow': ctx.get('flow') or {},
            },
        }
        _BRIEF_CACHE[ckey] = (time.time(), data)
        _brief_dump(day)
        return data

    @em_bp.route('/api/em/stock/brief/facts')
    def api_em_stock_brief_facts():
        """「下钻」用的客观事实卡：持仓口径 + 技术面 + 资金面，**不调 LLM**。

        AI 结论要十几到几十秒，用户点一下不能干等空白。这些数字是模型判断的依据、
        本身就有信息量，先秒出，AI 文本回来再补在后面。
        """
        from core import stock_brief
        code = (request.args.get('code') or '').strip()
        if not code:
            return jsonify({'code': 1, 'msg': '缺少 code 参数'}), 400
        try:
            ctx = _apply_live(stock_brief.build_ctx(code))
        except Exception as e:
            return jsonify({'code': 1, 'msg': _friendly_llm_err(e), 'data': None}), 200
        if not ctx.get('ok'):
            return jsonify({'code': 1, 'msg': ctx.get('msg') or '取不到数据',
                            'data': None}), 200
        s = ctx.get('summary') or {}
        pos = ctx.get('position') or {}
        b = s.get('buy') or {}
        data = {
            'code': code,
            'name': pos.get('name') or '',
            'position': {k: pos.get(k) for k in ('qty', 'cost', 'price', 'pnl', 'pct')},
            'avg_buy_price': b.get('avg_price'),
            'buy_count': b.get('count'), 'sell_count': (s.get('sell') or {}).get('count'),
            'sell_avg_price': (s.get('sell') or {}).get('avg_price'),
            'pattern': s.get('pattern') or '',
            'first_date': s.get('first_date') or '', 'last_date': s.get('last_date') or '',
            'total_count': s.get('total_count') or ctx.get('total') or 0,
            'realized_est': ctx.get('realized_est'),
            'total_pnl': ctx.get('total_pnl'),
            'mkt_value': ctx.get('mkt_value'),
            'tech': ctx.get('tech') or {},
            'flow': ctx.get('flow') or {},
        }
        return jsonify({'code': 0, 'data': data}), 200

    @em_bp.route('/api/em/stock/brief', methods=['GET', 'POST'])
    def api_em_stock_brief():
        if request.method == 'GET':
            codes = [c.strip() for c in (request.args.get('codes') or '').split(',') if c.strip()]
            # ?day=YYYY-MM-DD 回看历史（不过滤 TTL）；默认今天，只返回 3h 内的
            day = (request.args.get('day') or '').strip() or time.strftime('%Y-%m-%d')
            backfill = bool(request.args.get('day'))
            _brief_load(day)
            out = {}
            for c in codes:
                hit = _BRIEF_CACHE.get('%s|%s' % (c, day))
                if not hit:
                    continue
                if backfill or time.time() - hit[0] < _BRIEF_TTL:
                    out[c] = dict(hit[1], cached=True)
            return jsonify({'code': 0, 'data': out, 'day': day}), 200

        body = request.get_json(silent=True) or {}
        code = (body.get('code') or request.args.get('code') or '').strip()
        if not code:
            return jsonify({'code': 1, 'msg': '缺少 code 参数'}), 400
        name = (body.get('name') or '').strip()
        data = _brief_one(code, name, force=bool(body.get('force')))
        return jsonify({'code': 0 if data.get('ok') else 1,
                        'msg': data.get('msg') or '', 'data': data}), 200

    @em_bp.route('/api/em/stock/brief/batch', methods=['POST'])
    def api_em_stock_brief_batch():
        body = request.get_json(silent=True) or {}
        items = body.get('items') or []
        force = bool(body.get('force'))
        items = [{'code': str(i.get('code') or '').strip(), 'name': i.get('name') or ''}
                 for i in items if isinstance(i, dict) and i.get('code')]
        if not items:
            return jsonify({'code': 1, 'msg': '缺少 items'}), 400
        items = items[:12]                       # 兜底：别让一次请求把网关卡死

        results, errors = {}, {}
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=_BRIEF_WORKERS) as pool:
            futs = {pool.submit(_brief_one, it['code'], it['name'], force): it['code']
                    for it in items}
            for fu in futs:
                c = futs[fu]
                try:
                    r = fu.result()
                except Exception as e:
                    r = {'code': c, 'ok': False, 'msg': _friendly_llm_err(e)}
                if r.get('ok'):
                    results[c] = r
                else:
                    errors[c] = r.get('msg') or '生成失败'
        return jsonify({'code': 0, 'data': {'ok': results, 'errors': errors,
                                            'total': len(items)}}), 200

    # ── 红利 / 蓝筹股：东财选股器筛选 + 本地评分 + 动量 + 组合判断 ──────────
    #   GET  /api/em/dividend            秒出表格（选股器一次查询 ~0.5s）
    #   GET  /api/em/dividend/momentum   补动量（K 线要一只只拉，慢 → 单独一波）
    #   GET  /api/em/dividend/ai         只读缓存
    #   POST /api/em/dividend/ai         让模型判断「有没有适合买的」
    # 拆三个接口而不是一次回全：选股器 0.5s、K 线 12 只 ~4s、模型 20~40s，
    # 合成一个接口用户要盯着空白等 40 秒，前面就踩过（持仓 AI 观点那轮）。
    _DIV_CACHE = {}
    _DIV_TTL = 4 * 3600.0
    _DIV_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'em_dividend')

    def _div_args():
        def _f(name, default, lo, hi):
            try:
                v = float(request.args.get(name) or default)
            except (TypeError, ValueError):
                v = default
            return max(lo, min(hi, v))
        return {
            'min_yield': _f('min_yield', 3.0, 0.0, 20.0),
            'min_cap_yi': _f('min_cap', 300.0, 0.0, 100000.0),
            'min_roe': _f('min_roe', 8.0, -100.0, 200.0),
            'max_pe': _f('max_pe', 25.0, 1.0, 200.0),
            'limit': int(_f('limit', 40, 10, 100)),
        }

    def _div_sig(p):
        return '%.2f|%.0f|%.1f|%.1f|%d' % (p['min_yield'], p['min_cap_yi'],
                                           p['min_roe'], p['max_pe'], p['limit'])

    @em_bp.route('/api/em/dividend')
    def api_em_dividend():
        from core import dividend
        p = _div_args()
        r = dividend.fetch(min_yield=p['min_yield'], min_cap_yi=p['min_cap_yi'],
                           min_roe=p['min_roe'], max_pe=p['max_pe'],
                           limit=p['limit'])
        if not r.get('ok'):
            return jsonify({'code': 1, 'msg': r.get('msg') or '筛选失败',
                            'data': {'rows': []}}), 200
        rows = r['rows']
        # 把「A 股行情表一整行」并进来：红利选股器只给它自己那几个字段
        # （股息率/PE/ROE/市值/评分），今开/最高/最低/成交量/振幅/换手/量比/市净率
        # 都没有。补上之后前端可以直接复用 A 股那份列定义，两页字段才真的一致。
        try:
            from core.data_service import fetch_quote_rows
            qmap = fetch_quote_rows([x.get('code') for x in rows if x.get('code')])
            for x in rows:
                code = x.get('code')
                q = qmap.get(code) or {}
                for k, v in q.items():
                    if k in ('symbol', 'name', 'price', 'pe'):
                        continue          # 选股器口径优先（PE 是筛选条件本身）
                    x[k] = v
                # 统一成行情行的形状：A 股列定义按 symbol / change_pct / turnover_rate 取
                x['symbol'] = code
                x['change_pct'] = x.get('chg')
                x['board'] = x.get('board') or q.get('board')
                try:
                    x['turnover_rate'] = float(x.get('turnover'))   # 选股器给的换手率更全
                except (TypeError, ValueError):
                    pass                                            # 保持行情源那份
        except Exception as e:
            print(f"[dividend] quote merge failed: {e}")
        # 只给「北向不为空」的统计：按档位分布，前端做顶部小卡
        bands = {
            'ge5': sum(1 for x in rows if (x.get('yield') or 0) >= 5),
            'ge4': sum(1 for x in rows if (x.get('yield') or 0) >= 4),
            'pref': sum(1 for x in rows if x.get('tag') == '优选'),
            'watch': sum(1 for x in rows if x.get('tag') == '可关注'),
        }
        return jsonify({'code': 0, 'data': {
            'rows': rows, 'count': r.get('count'), 'bands': bands,
            'params': r.get('params'), 'ts': r.get('ts'),
            'cached': bool(r.get('cached')),
        }}), 200

    @em_bp.route('/api/em/dividend/momentum')
    def api_em_dividend_momentum():
        from core import dividend
        codes = [c.strip() for c in (request.args.get('codes') or '').split(',') if c.strip()]
        if not codes:
            return jsonify({'code': 1, 'msg': '缺少 codes'}), 400
        codes = codes[:24]                       # 兜底：K 线源扛不住一次拉几百只
        moments = dividend.momentum_many(codes)
        stub = [{'code': c} for c in codes]
        dividend.annotate(stub, moments)          # 复用同一套风险标记规则
        out = {s['code']: {'chg20': s.get('chg20'), 'pos60': s.get('pos60'),
                           'dd_from_high': s.get('dd_from_high'),
                           'flags': s.get('flags') or []} for s in stub}
        return jsonify({'code': 0, 'data': out}), 200

    def _div_path(day):
        return os.path.join(_DIV_DIR, '%s.json' % day)

    def _div_read(day):
        try:
            with open(_div_path(day), 'r', encoding='utf-8') as f:
                rows = json.load(f)
        except (OSError, ValueError):
            return None
        return rows if isinstance(rows, dict) else None

    def _div_load(day):
        if any(k.endswith('#' + day) for k in _DIV_CACHE):
            return
        # 跨零点兜底：0:00 之后当天文件还没写，先借昨天的结论。4 小时 TTL 之内本来就
        # 算"新鲜"，没必要让用户为了一个日期键再等 20 秒重算一次。
        yday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        for src in (day, yday):
            rows = _div_read(src)
            if not rows:
                continue
            for sig, data in rows.items():
                if not (isinstance(data, dict) and data.get('text')):
                    continue
                ckey = '%s#%s' % (sig, day)
                if ckey in _DIV_CACHE:
                    continue
                item = dict(data)
                if src != day:
                    item['carried_from'] = src
                _DIV_CACHE[ckey] = (time.time(), item)   # ts 用 now：借用也算刚取到
            if _DIV_CACHE:
                return

    def _div_dump(day):
        rows = {}
        for ckey, (_ts, data) in list(_DIV_CACHE.items()):
            sig, _, d = ckey.partition('#')
            if d == day:
                rows[sig] = data
        try:
            os.makedirs(_DIV_DIR, exist_ok=True)
            tmp = _div_path(day) + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(rows, f, ensure_ascii=False)
            os.replace(tmp, _div_path(day))
        except Exception as e:
            print('[dividend] 落盘失败: %s' % e)

    @em_bp.route('/api/em/dividend/ai', methods=['GET', 'POST'])
    def api_em_dividend_ai():
        from core import dividend
        p = _div_args()
        sig = _div_sig(p)
        day = time.strftime('%Y-%m-%d')
        ckey = '%s#%s' % (sig, day)
        _div_load(day)
        hit = _DIV_CACHE.get(ckey)
        body = request.get_json(silent=True) or {}
        force = bool(body.get('force'))
        if hit and not force and time.time() - hit[0] < _DIV_TTL:
            return jsonify({'code': 0, 'data': dict(hit[1], cached=True)}), 200
        if request.method == 'GET':
            return jsonify({'code': 1, 'msg': '尚未生成，请点击「AI 判断」',
                            'data': None}), 200

        r = dividend.fetch(min_yield=p['min_yield'], min_cap_yi=p['min_cap_yi'],
                           min_roe=p['min_roe'], max_pe=p['max_pe'],
                           limit=p['limit'])
        if not r.get('ok') or not r['rows']:
            return jsonify({'code': 1, 'msg': r.get('msg') or '筛选结果为空',
                            'data': None}), 200
        top = r['rows'][:12]
        # 先补动量再喂模型：不然「跌出来的高股息」这条最重要的事实它看不到
        moments = dividend.momentum_many([x['code'] for x in top])
        dividend.annotate(top, moments)
        try:
            from core import llm_helper
            text, used = llm_helper.analyze_dividend(top, params=r.get('params'), day=day)
        except Exception as e:
            msg = _friendly_llm_err(e)
            if hit:
                return jsonify({'code': 0, 'data': dict(hit[1], cached=True,
                                                        warn='刷新失败，显示上次结果：%s' % msg)}), 200
            return jsonify({'code': 1, 'msg': msg, 'data': None}), 200

        data = {'text': text, 'llm_provider': used, 'sig': sig, 'day': day,
                'params': r.get('params'), 'generated_at': time.time(),
                'sample': [{'code': x['code'], 'name': x['name'],
                            'yield': x.get('yield'), 'score': x.get('score')}
                           for x in top]}
        _DIV_CACHE[ckey] = (time.time(), data)
        _div_dump(day)
        return jsonify({'code': 0, 'data': data}), 200

    return em_bp
