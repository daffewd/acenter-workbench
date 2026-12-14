# -*- coding: utf-8 -*-
"""东财登录态守卫：每天 18:00 校验一次，失效就自动拉起客户端把会话续上。

## 为什么需要它

`.18.cn`（东财证券交易/收益分析）的会话是**服务端**过期 —— Cookie 库里
`jyweb_session` 还在，exp 甚至是 2027-12，接口却回「您的登录已超时，为保证您的
账户安全，请重新登录」。客户端只是启动、停在行情/自选页**不会**续期，唯一有效的
办法是真打开一次「收益分析」页（= `em_grab.wake_session()`，内部会拉起客户端、
点掉登录框、开页面、再打一发接口验证）。

失效是**静默**的：收益分析退旧快照、自选拉不到，都不报错。早上看盘时才发现数据是
三天前的，已经晚了。所以要有主动校验。

## 策略（老大 2026-11-24 定的口径）

- **每天 18:00 校验一次**（收盘后、结算前）。进程当时没在跑 → 启动后补跑，不漏。
- 校验用 `em_web.probe(live=True)`：不信 cookie 是否存在，直接打真实接口。
- 失效 → 子进程跑 `core/em_grab.py --wake`（必须走子进程：Flask 进程内直调 OCR 慢 8 倍）。
- 拉起会**抢鼠标键盘 20~60s**，所以手动/页面触发的拉起有节流：
  两次至少隔 `MIN_GAP_SEC`，每天最多 `MAX_WAKES_PER_DAY` 次。定时任务同样受节流约束 ——
  它一天只跑一次，正常情况下永远能过。

状态落 `data/finacal/em_session_guard.json`，`status()` 给前端/接口查。
"""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(BACKEND, 'data', 'em_session_guard.json')

DAILY_HOUR = 18
DAILY_MINUTE = 0
MIN_GAP_SEC = 6 * 3600          # 两次自动拉起至少隔 6 小时
MAX_WAKES_PER_DAY = 2           # 每天最多自动拉起 2 次（每次都要抢鼠标）
WAKE_TIMEOUT = 420

_LOCK = threading.Lock()        # 保护 check()：同一时刻只允许一次校验/拉起
_thread = None


# ── 状态读写 ────────────────────────────────────────────────────────────
def _load():
    try:
        with open(STATE_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(st):
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except Exception as e:                      # noqa: BLE001
        print('[em-guard] 状态写入失败: %s' % e, flush=True)


def _hms(ts):
    if not ts:
        return ''
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))


def _next_run_at(now=None, last_daily_date=''):
    """下一次自动校验的时间戳。

    过了今天的 18:00 但今天还没跑过 → 返回「现在」（说明是补跑，不是等明天）。
    """
    now = now or datetime.now()
    today = now.replace(hour=DAILY_HOUR, minute=DAILY_MINUTE, second=0, microsecond=0)
    if now >= today:
        if last_daily_date != now.strftime('%Y-%m-%d'):
            return now.timestamp()               # 今天错过了 → 启动后补跑
        today = today + timedelta(days=1)
    return today.timestamp()


# ── 校验 / 拉起 ─────────────────────────────────────────────────────────
def _probe_live():
    """打真实接口验一次登录态。返回 (ok, msg, detail)。

    只看 `.18.cn`（收益分析/账户）那一条 —— `.eastmoney.com` 门户账号掉了只影响自选，
    拉起客户端也修不了（要人输账号密码），不该混进「该不该自动拉起」的判断里。
    """
    try:
        from core import em_web
    except Exception as e:                      # noqa: BLE001
        return False, 'em_web 不可用：%s' % e, {}
    try:
        d = em_web.probe(live=True)
    except Exception as e:                      # noqa: BLE001
        return False, '探针异常：%s: %s' % (type(e).__name__, e), {}
    items = d.get('items') or []
    trade = next((i for i in items if i.get('need') == 'jyweb_session'), None)
    if trade is None:
        return bool(d.get('ok')), ('ok' if d.get('ok') else '未知'), d
    ok = bool(trade.get('ok'))
    if ok:
        msg = 'ok'
    elif not trade.get('has_need'):
        msg = trade.get('err') or 'cookie 里没有 jyweb_session（客户端没登录过）'
    else:
        msg = trade.get('err') or 'cookie 在但接口拒绝'
    return ok, msg, d


def _can_wake(st, now):
    """节流判断：返回 (allowed, reason)。"""
    wakes = [t for t in (st.get('wakes') or []) if isinstance(t, (int, float)) and now - t < 86400]
    st['wakes'] = wakes                          # 顺手清掉 24h 之前的
    if len(wakes) >= MAX_WAKES_PER_DAY:
        return False, '今天已自动拉起 %d 次，不再重复（每次都要抢鼠标），需要时手动点「唤醒登录」' % len(wakes)
    if wakes and now - max(wakes) < MIN_GAP_SEC:
        gap_min = int((MIN_GAP_SEC - (now - max(wakes))) / 60) + 1
        return False, '距上次自动拉起不到 %d 小时（还要 %d 分钟），先不重复拉起' % (MIN_GAP_SEC // 3600, gap_min)
    return True, ''


def _run_wake():
    """子进程跑 em_grab.py --wake（拉起客户端 + 处理登录框 + 开收益分析页 + 验证）。"""
    py = sys.executable or 'python'
    try:
        r = subprocess.run(
            [py, os.path.join('core', 'em_grab.py'), '--wake'],
            cwd=BACKEND, capture_output=True, text=True, timeout=WAKE_TIMEOUT,
            encoding='utf-8', errors='replace',
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    except subprocess.TimeoutExpired:
        return {'code': 1, 'msg': '拉起超时（%ds），客户端可能弹了异常窗口' % WAKE_TIMEOUT}
    for line in reversed((r.stdout or '').splitlines()):
        line = line.strip()
        if line.startswith('{'):
            try:
                return json.loads(line)
            except Exception:
                continue
    tail = ((r.stderr or '') + ' ' + (r.stdout or '')).strip()[-300:]
    return {'code': 1, 'msg': '拉起子进程无有效输出：%s' % tail}


def check(trigger='manual', allow_wake=True):
    """校验一次登录态；失效且允许时自动拉起客户端续会话。

    返回 dict（前端直接展示）：
        ok / msg          校验结果（.18.cn 可用性）
        woke / wake       有没有真去拉起、拉起结果
        ok_after          拉起后再探一次的结果（只在 woke=True 时有意义）
        skipped           没拉起的原因（节流/被禁用）
    """
    now = time.time()
    with _LOCK:
        st = _load()
        ok, msg, _detail = _probe_live()
        out = {
            'trigger': trigger,
            'checked_at': now,
            'checked_at_hms': _hms(now),
            'ok': bool(ok),
            'msg': msg,
            'woke': False,
            'skipped': '',
            'wake': None,
            'ok_after': None,
        }
        st['last_check_at'] = now
        st['last_ok'] = bool(ok)
        st['last_msg'] = msg
        st['last_trigger'] = trigger
        if not ok and allow_wake:
            allowed, why = _can_wake(st, now)
            if not allowed:
                out['skipped'] = why
            else:
                print('[em-guard] 登录态失效(%s)，自动拉起客户端…' % msg, flush=True)
                w = _run_wake()
                wd = (w.get('data') or {})
                av = (wd.get('available') or {})
                st.setdefault('wakes', []).append(now)
                st['last_wake_at'] = now
                st['last_wake_ok'] = bool(w.get('code') == 0 and av.get('ok'))
                st['last_wake_msg'] = (av.get('msg') or w.get('msg') or '')
                out['woke'] = True
                out['wake'] = {'code': w.get('code'), 'msg': w.get('msg') or '',
                               'available': av, 'elapsed_ms': wd.get('elapsed_ms')}
                # 再探一次：拉起成功与否要给前端一个确定结论，别让人猜
                ok2, msg2, _d2 = _probe_live()
                out['ok_after'] = bool(ok2)
                out['msg_after'] = msg2
                if ok2:
                    st['last_ok'] = True
                    st['last_msg'] = 'ok（自动拉起后）'
        elif not ok:
            out['skipped'] = 'allow_wake=false，只校验不拉起'
        if trigger == 'daily':
            st['last_daily_date'] = datetime.now().strftime('%Y-%m-%d')
        _save(st)
    # 会话刚续上 / 本来就通 → 顺手把掉线那几天缺的收益补回来（内部自带缺口判断 + 半小时冷却）
    if (out.get('ok') or out.get('ok_after')) and not out.get('skipped'):
        threading.Thread(target=_backfill_after_ok, daemon=True,
                         name='em-backfill-once').start()
    return out


def _backfill_after_ok():
    """登录态可用时补录：东财 P1Y 一次给整年日频，重拉即可补齐缺的交易日。"""
    try:
        from core import em_store
        r = em_store.backfill()
        if r.get('rebuilt') or r.get('missing'):
            print('[em-guard] 补录: %s' % (r.get('msg') or r.get('skipped') or ''), flush=True)
    except Exception as e:                      # noqa: BLE001
        print('[em-guard] 补录失败: %s' % e, flush=True)


def status():
    """给前端的完整状态（含下一次自动校验时间、节流余量）。"""
    st = _load()
    now = time.time()
    wakes = [t for t in (st.get('wakes') or []) if isinstance(t, (int, float)) and now - t < 86400]
    allowed, why = _can_wake(dict(st, wakes=list(wakes)), now)
    nxt = _next_run_at(last_daily_date=st.get('last_daily_date') or '')
    return {
        'daily_hour': DAILY_HOUR,
        'daily_time': '%02d:%02d' % (DAILY_HOUR, DAILY_MINUTE),
        'next_run_at': nxt,
        'next_run_hms': _hms(nxt),
        'next_run_catch_up': nxt <= now + 1,
        'last_check_at': st.get('last_check_at'),
        'last_check_hms': _hms(st.get('last_check_at')),
        'last_ok': st.get('last_ok'),
        'last_msg': st.get('last_msg') or '',
        'last_trigger': st.get('last_trigger') or '',
        'last_daily_date': st.get('last_daily_date') or '',
        'last_wake_hms': _hms(st.get('last_wake_at')),
        'last_wake_ok': st.get('last_wake_ok'),
        'last_wake_msg': st.get('last_wake_msg') or '',
        'wakes_today': len(wakes),
        'can_wake': allowed,
        'can_wake_why': why,
        'min_gap_hours': MIN_GAP_SEC // 3600,
        'max_wakes_per_day': MAX_WAKES_PER_DAY,
    }


# ── 每日 18:00 定时 ─────────────────────────────────────────────────────
def _daily_loop():
    """每分钟醒一次：到点且今天没跑过就跑。进程启动晚了（已过 18:00）会立即补跑。"""
    time.sleep(120)                              # 启动宽限：别和 init_db / OCR 预热抢资源
    while True:
        try:
            now = datetime.now()
            st = _load()
            due = (now.hour, now.minute) >= (DAILY_HOUR, DAILY_MINUTE)
            if due and st.get('last_daily_date') != now.strftime('%Y-%m-%d'):
                print('[em-guard] 每日 %02d:%02d 校验开始' % (DAILY_HOUR, DAILY_MINUTE), flush=True)
                r = check(trigger='daily', allow_wake=True)
                print('[em-guard] 校验结束 校验时=%s 拉起后=%s woke=%s %s'
                      % (r.get('ok'), r.get('ok_after'), r.get('woke'), r.get('skipped') or ''),
                      flush=True)
        except Exception as e:                   # noqa: BLE001
            print('[em-guard] 定时校验异常: %s: %s' % (type(e).__name__, e), flush=True)
        time.sleep(60)


def start():
    """启动守护线程（幂等）。由 server.py 在启动序列里调一次。"""
    global _thread
    if _thread and _thread.is_alive():
        return False
    _thread = threading.Thread(target=_daily_loop, name='em-session-guard', daemon=True)
    _thread.start()
    return True
