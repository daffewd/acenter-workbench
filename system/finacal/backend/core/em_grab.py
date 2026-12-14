# -*- coding: utf-8 -*-
"""东财客户端仿真人抓取真实持仓（读屏 OCR）。

原理：客户端持仓不走本地库/HTTP（已验证：无监听端口、web 会话不可重放、
掘金只绑了模拟盘），唯一可行路径是模仿真人操作 GUI 并读屏：

  1. 确认 mainfree.exe 在跑（不在则拉起并等主窗口，最长 45s）
  2. 清理弹窗：广告小窗 WM_CLOSE；TradeIpoDuiDlg（新股申购弹窗）只点「取消」，
     绝不碰任何申购/一键按钮
  3. 登录对话框（~837x578，记住密码已存）→ OCR 找「登录」点击；失败回落到
     实测比例坐标 (0.491, 0.782)
  4. 打开交易面板：OCR 顶栏找「交易」菜单点击 → 在弹出的下拉窗（独立顶层
     无标题窗口）里 OCR 找「东方财富证券」点击；若此后又弹登录框则再登一次
  5. 底部交易面板里 OCR 找「资金持仓」tab 点击（已在则无害）
  6. 整窗截图 → OCR → 以表头「持仓数量/可用数量/成本价/最新价/盈亏比例/持仓盈亏」
     的 x 坐标为列锚点，按「最近列归属」解析数据行（首个 token 匹配 \\d{5,6} 才算
     持仓行，天然过滤「合计」等汇总行）
  7. 结果缓存 90s（抓一次成本高）；模块级锁防并发抢鼠标

坐标全部来自「OCR 所见即所点」，不依赖绝对分辨率；仅在 OCR 失败时回落到
实测窗口（2566x1532 最大化）的比例坐标。抓取期间会移动真实鼠标，前端已提示。
"""

import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import re
import struct
import subprocess
import threading
import time
from calendar import monthrange as _cal_monthrange
from datetime import date as _dt_date

EM_ROOT = os.environ.get('EM_CLIENT_ROOT', r'D:\program\dongfangcaifu')
CLIENT_EXE = 'mainfree.exe'

CACHE_TTL = 300.0       # 抓取结果缓存秒数（抓一次要抢鼠标，用户确认可缓存）
DEADLINE = 240.0        # 单次抓取硬超时（秒；冷启动+自愈重拉+登录全链路实测 ~200s）
PROFIT_DEADLINE = 360.0 # 收益分析更重（冷启动+5 周期逐个 OCR 实测 ~305s，300 会饿死最后周期）
PROFIT_CACHE_TTL = 86400.0  # 收益数据变化慢、抓取抢鼠标 2-5 分钟 → 缓存 1 天（手动抓取可强制刷新）
ROW_GAP = 16            # OCR 行聚类 y 间距阈值（像素）

_LOCK = threading.Lock()
_CACHE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'data', 'em_grab_cache.json')


def _stage(t0, name):
    """分段计时打点（写 stderr：cli 的 stdout 只许输出一行 JSON）。"""
    import sys as _s
    _s.stderr.write('[em_grab] %6.1fs  %s\n' % (time.monotonic() - t0, name))
    _s.stderr.flush()

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
g32 = ctypes.windll.gdi32
try:
    u32.SetProcessDPIAware()
except Exception:
    pass

PW_RENDERFULLCONTENT = 2
KEYEVENTF_KEYUP = 2
WM_CLOSE = 0x0010
SW_RESTORE = 9


class EmGrabError(Exception):
    """抓取失败（带人类可读原因）。"""


class GrabBusy(EmGrabError):
    """已有一次抓取在进行中。"""


_DEBUG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'data', 'em_grab_debug')


def _dbg_save(tag, img=None, words=None):
    """失败现场留存（同名覆盖，只留最近一次）：截图 PNG + OCR 词 JSON。"""
    try:
        os.makedirs(_DEBUG_DIR, exist_ok=True)
        if img is not None:
            img.save(os.path.join(_DEBUG_DIR, tag + '.png'))
        if words is not None:
            with open(os.path.join(_DEBUG_DIR, tag + '.json'), 'w', encoding='utf-8') as f:
                json.dump([{k: (round(v, 1) if isinstance(v, float) else v) for k, v in w.items()}
                           for w in words], f, ensure_ascii=False)
    except Exception:
        pass


# ─────────────────────────────────────────────
# Win32 基础：进程/窗口枚举、截图、输入
# ─────────────────────────────────────────────

def _pids(name=CLIENT_EXE):
    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_char * 260)]

    snap = k32.CreateToolhelp32Snapshot(2, 0)
    pe = PE()
    pe.dwSize = ctypes.sizeof(PE)
    out = []
    ok = k32.Process32First(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.decode(errors='ignore').lower() == name.lower():
            out.append(pe.th32ProcessID)
        ok = k32.Process32Next(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return out


def _wins(pids):
    """mainfree 进程的可见顶层窗口，按面积降序。"""
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    wins = []

    def cb(h, _):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and u32.IsWindowVisible(h):
            n = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(h, n, 256)
            c = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, c, 256)
            r = wt.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            w, hh = r.right - r.left, r.bottom - r.top
            if w > 100 and hh > 80:
                wins.append({'hwnd': h, 'title': n.value, 'cls': c.value,
                             'l': r.left, 't': r.top, 'w': w, 'h': hh,
                             'area': w * hh, 'iconic': bool(u32.IsIconic(h))})
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    wins.sort(key=lambda x: -x['area'])
    return wins


def _shot(hwnd):
    """PrintWindow(PW_RENDERFULLCONTENT) → PIL RGB Image。失败返回 None。"""
    r = wt.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None

    class BMI(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    hdc = u32.GetWindowDC(hwnd)
    mem = g32.CreateCompatibleDC(hdc)
    bmi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    bmp = g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if not bmp:
        u32.ReleaseDC(hwnd, hdc)
        g32.DeleteDC(mem)
        return None
    old = g32.SelectObject(mem, bmp)
    ok = u32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
    row = w * 4
    data = ctypes.string_at(bits, row * h) if ok else b''
    g32.SelectObject(mem, old)
    g32.DeleteObject(bmp)
    g32.DeleteDC(mem)
    u32.ReleaseDC(hwnd, hdc)
    if not ok or not data:
        return None
    # 空图检测（全同色 → 最小化/未渲染）
    sample = data[:row:97 * 4] + data[len(data) // 2::97 * 4]
    if sample and len(set(sample[i:i + 4] for i in range(0, len(sample) - 3, 4))) <= 1:
        return None
    from PIL import Image
    img = Image.frombuffer('RGBA', (w, h), data, 'raw', 'BGRA', 0, 1)
    return img.convert('RGB')


def _foreground(hwnd):
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.6)
    u32.keybd_event(0x12, 0, 0, 0)          # Alt 轻敲解锁 SetForegroundWindow 限制
    u32.SetForegroundWindow(hwnd)
    u32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.35)


def _root_hwnd(hwnd):
    return u32.GetAncestor(hwnd, 2) or hwnd   # GA_ROOT


def _click_at(ax, ay, expect_root=None):
    """屏幕坐标点击。expect_root 给定时校验点击点顶层窗口一致，不一致先拉前台重试一次。"""
    ax, ay = int(ax), int(ay)   # OCR 中心/比例坐标都是 float，ctypes c_long 必须取整

    class PT(ctypes.Structure):
        _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]

    def top_at(x, y):
        pt = PT(x, y)
        return _root_hwnd(u32.WindowFromPoint(pt))

    if expect_root and top_at(ax, ay) != expect_root:
        _foreground(expect_root)
        time.sleep(0.4)
    u32.SetCursorPos(ax, ay)
    time.sleep(0.08)
    u32.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.05)
    u32.mouse_event(4, 0, 0, 0, 0)


def _click_win(win, x, y):
    """窗口(根窗口)相对坐标 → 屏幕坐标点击，带顶层窗口校验。"""
    _click_at(win['l'] + x, win['t'] + y, expect_root=win['hwnd'])


def _send_esc(hwnd):
    u32.PostMessageW(hwnd, 0x0100, 0x1B, 0)   # WM_KEYDOWN ESC
    u32.PostMessageW(hwnd, 0x0101, 0x1B, 0)   # WM_KEYUP


def _close_win(hwnd):
    u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


# ─────────────────────────────────────────────
# OCR（懒加载，不拖慢服务启动）
# ─────────────────────────────────────────────

_OCR = None
_OCR_INIT_LOCK = threading.Lock()


def _get_ocr():
    global _OCR
    if _OCR is None:
        with _OCR_INIT_LOCK:          # 预热线程与抓取线程并发初始化防护
            if _OCR is None:
                from rapidocr_onnxruntime import RapidOCR
                _OCR = RapidOCR()
    return _OCR


def warm_ocr():
    """启动时后台预热 OCR（首次模型初始化在 flask 进程里实测 ~60-90s，
    不预热的话第一次抓取必超时）。失败静默——真抓时会再试。"""
    def _job():
        try:
            import numpy as np
            from PIL import Image
            img = Image.new('RGB', (160, 48), 'white')
            _get_ocr()(np.asarray(img))
        except Exception:
            pass
    threading.Thread(target=_job, daemon=True, name='em-ocr-warm').start()


MAX_OCR_ASPECT = 3.0    # 裁剪长宽比上限：超过则白底补齐（见 _pad_for_ocr）


def _pad_for_ocr(img, aspect=MAX_OCR_ASPECT):
    """把过扁/过窄的裁剪用白底补齐到 aspect 以内。

    实测（RapidOCR 1.2.3，det_limit_type='min'/736）：det 会把短边放大到 736，
    2566x69 的顶栏条 → 放大 10.7 倍 → 27352x736，检测直接返回 0 词；而
    966x60 偶尔能出词、1155x385（补齐后）稳定出词。所以 OCR 前必须限长宽比。
    补齐只向下/右扩，粘贴在 (0,0)，调用方坐标无需修正。
    """
    w, h = img.size
    if w <= 0 or h <= 0:
        return img
    if w / h > aspect:
        from PIL import Image as _I
        canvas = _I.new('RGB', (w, int(w / aspect)), (255, 255, 255))
        canvas.paste(img, (0, 0))
        return canvas
    if h / w > aspect:
        from PIL import Image as _I
        canvas = _I.new('RGB', (int(h / aspect), h), (255, 255, 255))
        canvas.paste(img, (0, 0))
        return canvas
    return img


def _ocr(img):
    """PIL Image → [{'text','x0','x1','y0','y1','cx','cy'}, ...]（原始 box 粒度）。

    按钮菜单等用原始 box（「登 录」整体匹配）；表格数字列用 _ocr_tokens 拆分版。
    """
    import numpy as np
    img = _pad_for_ocr(img)
    res, _ = _get_ocr()(np.asarray(img))
    out = []
    for item in (res or []):
        box, text = item[0], item[1]
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        out.append({'text': str(text), 'x0': x0, 'x1': x1, 'y0': y0, 'y1': y1,
                    'cx': (x0 + x1) / 2, 'cy': (y0 + y1) / 2})
    return out


def _ocr_tokens(img, box=None):
    """_ocr 的空白拆分版：一个 box 多个 token（表格里数字+名称常挤一行）。

    box=(l,t,r,b) 相对比例，给定则只 OCR 该区域（提速 + 减少页面杂词），
    坐标平移回整窗坐标系。
    """
    dx = dy = 0
    src = img
    if box is not None:
        w, h = img.size
        l, t = int(box[0] * w), int(box[1] * h)
        r, b = int(box[2] * w), int(box[3] * h)
        if r - l > 60 and b - t > 60:
            src = img.crop((l, t, r, b))
            dx, dy = l, t
    out = []
    for w in _ocr(src):
        parts = [p for p in w['text'].split() if p]
        if len(parts) <= 1:
            toks = [w]
        else:
            total = sum(len(p) for p in parts)
            toks = []
            pos = w['x0']
            for p in parts:
                w_seg = (len(p) / total) * (w['x1'] - w['x0'])
                toks.append({'text': p, 'x0': pos, 'x1': pos + w_seg,
                             'y0': w['y0'], 'y1': w['y1'],
                             'cx': pos + w_seg / 2, 'cy': w['cy']})
                pos += w_seg
        for t in toks:
            if dx or dy:
                t['x0'] += dx; t['x1'] += dx; t['cx'] += dx
                t['y0'] += dy; t['y1'] += dy; t['cy'] += dy
            out.append(t)
    return out


def _find(words, pattern, band=None):
    """返回第一个 text 匹配 regex（去空格后）的词；band=(y_min_ratio,y_max_ratio) 可选。"""
    rx = re.compile(pattern)
    h = max((w['y1'] for w in words), default=1)
    for w in words:
        if band and not (band[0] * h <= w['cy'] <= band[1] * h):
            continue
        if rx.search(w['text'].replace(' ', '')):
            return w
    return None


# ─────────────────────────────────────────────
# 持仓表解析（列锚点 = OCR 表头 x 坐标）
# ─────────────────────────────────────────────

_NUM_RE = re.compile(r'^-?[\d,]+(\.\d+)?%?$')
_CODE_RE = re.compile(r'^\d{5,6}$')


def _num(tok):
    """token → float；'--'/'-'/None 等无效返回 None。"""
    if tok is None:
        return None
    t = tok.strip().rstrip('%').replace(',', '')
    t = t.replace('−', '-')
    if t in ('', '-', '--', '—'):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _col_key(text):
    """表头文本 → 列键（对应前端字段）。"""
    t = text.replace(' ', '')
    if '当日' in t or '占比' in t or '参考' in t:
        return None      # 当日盈亏/当日盈亏比例/持仓占比/当日参考盈亏 → 不采集（易与盈亏比例混淆）
    if '代码' in t:
        return 'code'
    if '名称' in t:
        return 'name'
    if '持仓数量' in t or t == '持仓数' or '股数' in t:
        return 'qty'
    if '可用' in t:
        return 'avail'
    if '成本' in t:
        return 'cost'
    if '最新' in t or t == '现价':
        return 'price'
    if '比例' in t or '比率' in t or ('盈亏' in t and '%' in t):
        return 'pct'
    if '盈亏' in t:
        return 'pnl'
    return None      # 市值/其它 → 不采集


def _parse_positions(words):
    """OCR 词 → 持仓行列表。找不到表头抛 EmGrabError。

    表头判定：对全部键控词做 ±14px 水平带聚类，取「不同列键数最多」的带。
    （不能对每个键只取首个命中词——页面其它区域的「代码/名称/最新」散词
    会抢注键位，把真表头挤掉，实测导致 0 行。）
    """
    keyed = []
    for w in words:
        k = _col_key(w['text'])
        if k:
            keyed.append((w, k))
    best_keys = {}
    for w0, _ in keyed:
        band = {}
        for w, k in keyed:
            if abs(w['cy'] - w0['cy']) <= 14 and k not in band:
                band[k] = w
        if len(band) > len(best_keys):
            best_keys = band
    need = ('code', 'qty', 'cost', 'price')
    if not all(k in best_keys for k in need):
        got = ','.join(sorted(best_keys)) or '无'
        raise EmGrabError('未识别到持仓表头（认出列：%s），请确认客户端已停在「资金持仓」页' % got)
    header_cy = sum(w['cy'] for w in best_keys.values()) / len(best_keys)
    cols = best_keys

    col_x = {k: w['cx'] for k, w in cols.items()}
    xs = sorted(col_x.values())
    gaps = [b - a for a, b in zip(xs, xs[1:]) if b - a > 5]
    tol = max(24.0, (sorted(gaps)[len(gaps) // 2] * 0.45) if gaps else 55.0)

    data = [w for w in words if w['cy'] > header_cy + 10]
    data.sort(key=lambda w: (w['cy'], w['cx']))
    rows, cur, last_y = [], [], None
    for w in data:
        if last_y is not None and w['cy'] - last_y > ROW_GAP:
            rows.append(cur)
            cur = []
        cur.append(w)
        last_y = w['cy']
    if cur:
        rows.append(cur)

    out = []
    for row in rows:
        assign = {}
        for w in row:
            best_k, best_d = None, 1e9
            for k, x in col_x.items():
                d = abs(w['cx'] - x)
                if d < best_d:
                    best_k, best_d = k, d
            if best_k and best_d <= tol:
                if best_k not in assign or best_d < assign[best_k][1]:
                    assign[best_k] = (w, best_d)
        code_w = assign.get('code')
        if not code_w or not _CODE_RE.match(code_w[0]['text']):
            continue      # 合计/其它行
        name_w = assign.get('name')
        rec = {
            'code': code_w[0]['text'],
            'name': name_w[0]['text'] if name_w else '',
            'qty': None, 'avail': None, 'cost': None, 'price': None,
            'pct': None, 'pnl': None,
        }
        for k in ('qty', 'avail', 'cost', 'price', 'pnl'):
            if k in assign:
                rec[k] = _num(assign[k][0]['text'])
        if 'pct' in assign:
            rec['pct'] = _num(assign['pct'][0]['text'])
        if rec['avail'] is None and 'avail' not in col_x:
            # 只在「表头里根本没有可用数量列」时才回填持仓数量。
            # 表头有该列但没读到数字 ≠ 全部可卖：OCR 极常漏掉孤立的「0」
            # （实测 4 条持仓实际可用全 0，回填成 qty 会谎报可卖数量）。
            rec['avail'] = rec['qty']
        # 数量整数化（OCR 出来是 float）
        for k in ('qty', 'avail'):
            if isinstance(rec[k], float) and rec[k].is_integer():
                rec[k] = int(rec[k])
        # 交叉校正：OCR 常丢负号（如 -43.553% 认成 43.553%），用 成本/现价/数量 重算比对
        if rec['cost'] and rec['price'] and rec['qty']:
            calc_pnl = (rec['price'] - rec['cost']) * rec['qty']
            calc_pct = (rec['price'] / rec['cost'] - 1.0) * 100.0
            if rec['pct'] is not None:
                if abs(abs(calc_pct) - abs(rec['pct'])) < 2.0 and (calc_pct > 0) != (rec['pct'] > 0):
                    rec['pct'] = round(calc_pct, 3)
            else:
                rec['pct'] = round(calc_pct, 3)
            if rec['pnl'] is not None:
                if abs(abs(calc_pnl) - abs(rec['pnl'])) < max(5.0, abs(calc_pnl) * 0.01) \
                        and (calc_pnl > 0) != (rec['pnl'] > 0):
                    rec['pnl'] = round(calc_pnl, 2)
            else:
                rec['pnl'] = round(calc_pnl, 2)
        # 名称里混入数字的（黄金9999）保留原样；纯数字名兜底置空
        if rec['name'] and not re.search(r'[\u4e00-\u9fffA-Za-z]', rec['name']):
            rec['name'] = ''
        out.append(rec)
    return out


# ─────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────

def _kill(pids):
    """残留进程清理（主窗丢失/卡托盘时自愈用）。"""
    for pid in pids or []:
        h = k32.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
        if h:
            k32.TerminateProcess(h, 1)
            k32.CloseHandle(h)


def _launch():
    exe = os.path.join(EM_ROOT, CLIENT_EXE)
    if not os.path.exists(exe):
        # 回落：读终端启动器配置
        try:
            cfg_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 'data', 'terminal_launchers.json')
            with open(cfg_p, 'r', encoding='utf-8') as f:
                cfgs = json.load(f)
            for c in cfgs if isinstance(cfgs, list) else []:
                if c.get('id') == 'em_client' and c.get('path'):
                    exe = c['path']
                    break
        except Exception:
            pass
    if not os.path.exists(exe):
        raise EmGrabError('未找到东财客户端 %s' % exe)
    # BREAKAWAY：脱离当前 Job 对象，否则抓取子进程退出时客户端会被连带杀掉
    # （实测三次：抓取结束 ~2 分钟后 mainfree 消失）。Job 禁止 breakaway 时回落。
    try:
        subprocess.Popen([exe], cwd=os.path.dirname(exe),
                         creationflags=0x00000008 | 0x00000200 | 0x01000000,
                         close_fds=True)     # DETACHED | NEW_GROUP | BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen([exe], cwd=os.path.dirname(exe),
                         creationflags=0x00000008 | 0x00000200, close_fds=True)


def _real_main(wins):
    """真主窗：够大（>0.7M px，排除 ≤800×600 级别的闪屏/加载窗），且非最小化。"""
    for w in wins:
        if w['area'] > 700_000 and not w['iconic']:
            return w
    return None


def _ensure_client(deadline):
    """确保客户端在跑且真主窗可用（稳定两拍）。

    自愈：进程在但主窗丢失（关进托盘/启动残废）超过 20s → 杀掉重拉。
    """
    last_good = None
    no_win_since = None
    while time.monotonic() < deadline:
        pids = _pids()
        if pids:
            wins = _wins(pids)
            m = _real_main(wins)
            if m:
                if last_good and last_good['hwnd'] == m['hwnd']:
                    return pids, wins        # 同一主窗连续两拍 → 稳定
                last_good = m
                no_win_since = None
                time.sleep(1.5)
                continue
            if no_win_since is None:
                no_win_since = time.monotonic()
            elif time.monotonic() - no_win_since > 20:
                _kill(pids)                  # 残废进程：清掉重来
                time.sleep(2.0)
                no_win_since = None
                last_good = None
        else:
            _launch()
            no_win_since = None
            last_good = None
        time.sleep(1.5)
    raise EmGrabError('东财客户端主窗口等待超时（%ds）' % int(DEADLINE))


def _sweep_popups(pids, main, deadline):
    """弹窗清扫：IPO 申购窗只点「取消」；广告窗（标题含按Esc/广告特征的中型窗
    + 小窗）直接关。绝不碰任何申购/一键按钮。"""
    for _ in range(2):
        for w in _wins(pids):
            if w['hwnd'] == main['hwnd'] or w['area'] > main['area'] * 0.6:
                continue
            cls = w['cls'] or ''
            title = w['title'] or ''
            if 'TradeIpo' in cls or 'Ipo' in cls:
                img = _shot(w['hwnd'])
                cancel = _find(_ocr(img), r'^取消$') if img else None
                if cancel:
                    _click_win(w, cancel['cx'], cancel['cy'])
                else:
                    _send_esc(w['hwnd'])
                time.sleep(1.0)
            elif '按Esc' in title or '广告' in title:
                _send_esc(w['hwnd'])        # 标题自己说按 Esc 关
                _close_win(w['hwnd'])
                time.sleep(0.5)
            elif w['w'] < 500 and w['h'] < 420 and 'Main' not in cls:
                _close_win(w['hwnd'])
                time.sleep(0.3)
            elif 500 <= w['w'] <= 1700 and w['h'] >= 400:
                # 中型窗可能是广告（如两融推广 1233x998）：OCR 认广告特征再关
                img = _shot(w['hwnd'])
                words = _ocr(img) if img else []
                if _find(words, r'不再显示|开通两融|广告'):
                    _send_esc(w['hwnd'])
                    _close_win(w['hwnd'])
                    time.sleep(0.5)
        if time.monotonic() > deadline:
            return
        time.sleep(0.5)


def _handle_login(pids, deadline):
    """登录对话框在 → OCR 确认「登录」字样后点击（绝不盲点未知窗口）。"""
    clicked = False
    while time.monotonic() < deadline:
        wins = _wins(pids)
        if not wins:
            return clicked
        dlg = next((w for w in wins
                    if 700 <= w['w'] <= 980 and 470 <= w['h'] <= 680
                    and w['hwnd'] != wins[0]['hwnd']), None)
        if not dlg:
            return clicked
        img = _shot(dlg['hwnd'])
        btn = _find(_ocr(img), r'^登\s*录$') if img else None
        if not btn:
            _dbg_save('login_no_btn', img=img)
            time.sleep(1.0)      # 尺寸像但没有登录字样：不是登录框，等它自己走开
            continue
        _dbg_save('login_before_click', img=img)
        _click_win(dlg, btn['cx'], btn['cy'])
        clicked = True
        time.sleep(2.5)
    return clicked


# 主窗持仓表候选裁剪区（比例 l,t,r,b）。按命中率排序，命中后记住下次优先。
# P1：快速交易面板默认停靠在中上部（表头实测在窗高 y≈0.33 处，见 2026-11-02 现场）
# P2：面板停靠在底部（旧布局，表头 y≈0.55+）
POS_BOXES_MAIN = (
    (0.40, 0.18, 1.0, 0.62),
    (0.40, 0.52, 1.0, 1.0),
)
_POS_BOX_HINT = [None]


def _try_parse_w(win):
    """单窗口截图并尝试解析持仓表。主窗按候选区逐个试，小窗全图。返回 (positions|None, img)。"""
    img = _shot(win['hwnd'])
    if img is None:
        return None, None
    if win['area'] <= 1_500_000:
        boxes = (None,)
    else:
        hint = _POS_BOX_HINT[0]
        boxes = ([hint] if hint else []) + [b for b in POS_BOXES_MAIN if b != hint]
    last_err = None
    for box in boxes:
        b0 = time.monotonic()
        try:
            pos = _parse_positions(_ocr_tokens(img, box=box))
        except EmGrabError as e:
            last_err = e
            _stage(b0, 'parse box=%s 未命中(%s)' % (box, e))
            continue
        if win['area'] > 1_500_000:
            _POS_BOX_HINT[0] = box      # 记住可用区，后续抓取只试这一个
        _stage(b0, 'parse box=%s 命中 %d 行' % (box, len(pos)))
        return pos, img
    if win['area'] > 1_500_000:
        _dbg_save('parse_fail_main', img=img,
                  words=_ocr_tokens(img, box=(0.0, 0.18, 1.0, 0.62)))
    _ = last_err
    return None, img


def _try_parse(main):
    """兼容入口：只解析主窗。"""
    return _try_parse_w(main)


def _click_tab_if_found(main):
    """在主窗找「资金持仓」tab 并点击（面板开着但停在别的 tab 时用）。

    只扫每个候选面板区的顶部窄条（tab 行），比整窗下半 OCR 快一个数量级：
    全宽扁条会被 det 放大、又慢又易漏（见 _pad_for_ocr 注释）。
    """
    img = _shot(main['hwnd'])
    if not img:
        return False
    hint = _POS_BOX_HINT[0]
    regions = ([hint] if hint else []) + [b for b in POS_BOXES_MAIN if b != hint]
    for r in regions:
        l, t, rr, b = r
        strip = (l, t, rr, min(1.0, t + (b - t) * 0.28))     # 面板区顶部 28% = tab 行
        tab = _find(_ocr_tokens(img, box=strip), r'资金持仓')
        if tab:
            _click_win(main, tab['cx'], tab['cy'])
            time.sleep(1.5)
            return True
    return False


def _find_dropdown(pids, main):
    """菜单点开后出现的独立小顶层窗口（下拉）。"""
    for w in _wins(pids):
        if w['hwnd'] != main['hwnd'] and w['w'] < 600 and w['h'] > 150:
            return w
    return None


def _click_quick_trade_btn(main):
    """点顶栏「快速交易 F12」按钮 → True。

    比发 F12 热键可靠：焦点在内嵌浏览器/行情控件时热键常被吞掉（实测点完
    什么都没发生，客户端仍停在个股分时页）。按钮文字稳定可 OCR。
    """
    img = _shot(main['hwnd'])
    if not img:
        return False
    for box in ((0.55, 0.0, 1.0, 0.05), (0.48, 0.0, 1.0, 0.06), (0.0, 0.0, 1.0, 0.05)):
        btn = _find(_ocr_tokens(img, box=box), r'快速交易')
        if btn:
            _click_win(main, btn['cx'], btn['cy'])
            time.sleep(2.5)
            return True
    _dbg_save('quick_trade_btn_miss', img=img,
              words=_ocr_tokens(img, box=(0.0, 0.0, 1.0, 0.05)))
    return False


def _open_trade_via_f12(pids, main, deadline):
    """打开快速交易面板：优先点顶栏「快速交易」按钮，失败再发 F12 热键。"""
    _foreground(main['hwnd'])
    if not _click_quick_trade_btn(main):
        u32.keybd_event(0x70, 0, 0, 0)          # F12
        time.sleep(0.05)
        u32.keybd_event(0x70, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(2.5)
    _handle_login(pids, deadline)
    _sweep_popups(pids, main, deadline)
    time.sleep(1.0)


def _open_trade_via_menu(pids, main, deadline):
    """点顶栏「交易」菜单 → 下拉点「东方财富证券」。

    陷阱（实测）：顶栏「交易(E)」与「帮助(H)」相邻，OCR 词中心受 (E)/(H) 后缀
    影响易点错到帮助菜单。对策：点词左缘 +10；点开后校验下拉内容，若为帮助类
    （帮助说明书/留言反馈/客服热线/关于）→ Esc 关掉，再往左偏移重试。
    """
    img = _shot(main['hwnd'])
    menu = _find(_ocr_tokens(img, box=(0.0, 0.0, 1.0, 0.07)), r'交易') if img else None
    if menu:
        base_x, base_y = menu['x0'] + 10, menu['cy']
    else:
        base_x, base_y = main['w'] * 0.348, main['h'] * 0.015   # 实测比例回落

    for shift in (0, -45, -90):
        if time.monotonic() > deadline:
            break
        _click_win(main, base_x + shift, base_y)
        time.sleep(1.2)
        dd = _find_dropdown(pids, main)
        if not dd:
            _send_esc(main['hwnd'])     # 无下拉：可能有模态窗吞了点击，Esc 清一下再试
            time.sleep(0.8)
            continue
        img3 = _shot(dd['hwnd'])
        w3 = _ocr(img3) if img3 else []
        _dbg_save('menu_dropdown_shift%d' % shift, img=img3, words=w3)
        if _find(w3, r'帮助说明书|留言反馈|客服热线|关于东方财富'):
            _send_esc(dd['hwnd'])       # 点到帮助菜单了，关掉左移重试
            time.sleep(0.8)
            continue
        item = _find(w3, r'东方财富证券')
        if item:
            _click_win(dd, item['cx'], item['cy'])
            time.sleep(2.5)
            _dbg_save('after_item_click', img=_shot(main['hwnd']))
            return
        _send_esc(dd['hwnd'])
        time.sleep(0.5)
    img_fail = _shot(main['hwnd'])
    _dbg_save('menu_fail_main', img=img_fail,
              words=_ocr_tokens(img_fail, box=(0.0, 0.0, 1.0, 0.1)) if img_fail else None)
    raise EmGrabError('未能通过「交易」菜单打开证券交易面板')


def _ensure_positions_visible(pids, main, deadline):
    """确保持仓表格可见并解析返回。任何一步成功即返回持仓列表。"""
    # 快路径 1：交易面板常驻主窗底部（登录过就一直在），直接解析
    pos = _parse_with_empty_retry(pids, main)
    if pos is not None and pos != []:
        return pos
    if pos == []:
        return pos                   # 表头在但确认无持仓行（已原地重试过）
    # 面板开着但停在当日委托/成交等 tab → 点「资金持仓」
    if _click_tab_if_found(main):
        pos = _parse_with_empty_retry(pids, main)
        if pos is not None and pos != []:
            return pos
        if pos == []:
            return pos
    # 首选：F12 快捷交易（顶栏明示，最可靠）
    _open_trade_via_f12(pids, main, deadline)
    pos = _parse_with_empty_retry(pids, main)
    if pos is not None and pos != []:
        return pos
    if pos == []:
        return pos
    if _click_tab_if_found(main):
        pos = _parse_with_empty_retry(pids, main)
        if pos is not None:
            return pos
    # 兜底：交易菜单 → 东方财富证券
    _open_trade_via_menu(pids, main, deadline)
    _handle_login(pids, deadline)
    _sweep_popups(pids, main, deadline)
    time.sleep(2.0)
    pos = _parse_with_empty_retry(pids, main)
    if pos is not None and pos != []:
        return pos
    if pos == []:
        return pos
    if _click_tab_if_found(main):
        pos = _parse_with_empty_retry(pids, main)
        if pos is not None:
            return pos
    _dbg_save('final_fail_wins', img=_shot(main['hwnd']))
    raise EmGrabError('交易面板已打开但未识别到持仓表头（可能停在非持仓 tab 或表格为空）')


def _parse_with_empty_retry(pids, main, retries=2, gap=3.0):
    """遍历 mainfree 所有窗口解析持仓；表头在但 0 行时重试（行异步渲染需几秒）。

    - 主窗（>1.5M px）裁剪右下区解析，小窗（独立浮动交易面板等）全图。
    - 标题含「按Esc/广告」的窗口直接跳过（内容是开通两融广告，解析无意义）。
    - 返回：非空列表=成功；[]=表头在但确认无持仓行；None=所有窗口都没有表头。
    """
    for i in range(retries + 1):
        saw_header = False
        for w in _wins(pids):
            if w['area'] < 60_000 or w['iconic']:
                continue                     # 太小/最小化：截图无意义
            if '按Esc' in w['title'] or '广告' in w['title']:
                continue                     # 广告窗：内容是 开通两融/不再显示
            pos, _ = _try_parse_w(w)
            if pos:                          # 非空 → 成功
                return pos
            if pos == []:                    # 表头在但 0 行：可能还没渲染完
                saw_header = True
        if not saw_header:                   # 所有窗口都无表头 → 交给外层流程
            return None
        if i < retries:
            time.sleep(gap)
    _dbg_save('zero_rows', img=_shot(main['hwnd']) if main else None)
    return []


# ═════════════════════════════════════════════
# 收益分析抓取（交易面板 → 左菜单「收益分析」页，OCR 收益表现卡片）
# ═════════════════════════════════════════════

PROFIT_PERIODS = ('本周', '本月', '今年', '近一年', '至今')
_NUM_RX = r'^[+\-−]?[\d,]+(?:\.\d+)?%?$'


def _near_right(words, label):
    """label 同一行（±14px）右侧最近的数值 token。

    判据用「token 中心在标签中心右侧」而非 x0≥x1：实测 OCR 的标签框
    （本月收益率 x1=913）常与数值框（-1.47% x0=896）横向重叠。
    """
    best = None
    for w in words:
        if w is label or abs(w['cy'] - label['cy']) > 14:
            continue
        if w['cx'] <= label['cx'] or w['x0'] < label['x0']:
            continue
        if re.search(_NUM_RX, w['text'].strip()) and (best is None or w['cx'] < best['cx']):
            best = w
    return best


def _near_below(words, label, y_win=70, x_win=160):
    """label 正下方最近的数值 token（卡片「标签在上、数值在下」布局）。"""
    best = None
    for w in words:
        if w is label or not (0 < w['cy'] - label['cy'] <= y_win):
            continue
        cx_l, cx_w = (label['x0'] + label['x1']) / 2, (w['x0'] + w['x1']) / 2
        if abs(cx_w - cx_l) <= x_win and re.search(_NUM_RX, w['text'].strip()):
            if best is None or w['cy'] < best['cy']:
                best = w
    return best


_MERGED_VAL_RX = r'([+\-−]?[\d,]+(?:\.\d+)?%?)'


def _parse_profit_summary(words):
    """从内容区 OCR words 解析收益表现卡。识别不到任何标签返回 None。

    布局随周期 tab 变化（实测）：
    - 本月式：本月收益率@530 + 值同行；跑赢上证/战胜投资者@654 + 值下方@708；
      本月总收益(元)@884 + 值下方@923
    - 近一年式：近一年总收益(元)①-28978.41 合并成一个 token@528；
      近一年收益率@636 + 值下方@676；跑赢/战胜投资者标签消失（只剩图例）
    陷阱：卡片右上「收益率/盈亏金额」切换按钮@498 也叫「收益率」；
    图例「收益率战胜投资者」@850 含「战胜投资者」——都必须排除。
    """
    def _rate_label():
        for w in words:
            t = w['text'].replace(' ', '')
            if t != '收益率' and (t.endswith('收益率')                     # 排除切换按钮
                                  or re.search(r'收益率[:：]?\s*[+\-−]?[\d,]', t)):
                return w
        return None

    def _beat_label():
        for w in words:
            t = w['text'].replace(' ', '')
            if t == '战胜投资者' or re.match(r'战胜投资者[:：]?[+\-−]?[\d,]', t):
                return w                                    # 精确匹配，排除图例
        return None

    def _merged_or_near(w_label, key_rx):
        """标签 token 自带数值（合并分词）优先；否则同行右侧 → 正下方。"""
        if w_label is not None:
            m = re.search(key_rx + r'[:：]?\s*' + _MERGED_VAL_RX,
                          w_label['text'].replace(' ', ''))
            if m:
                return m.group(1)
            t = _near_right(words, w_label)
            if t is not None:
                return t['text']
            t = _near_below(words, w_label)
            if t is not None:
                return t['text']
        return None

    w_rate = _rate_label()
    w_vs = _find(words, r'跑赢')
    w_beat = _beat_label()
    w_total = _find(words, r'总收益')
    w_closed = _find(words, r'清仓次数')
    w_win = _find(words, r'交易胜率')
    if not any((w_rate, w_total, w_win, w_vs)):
        return None

    rate = _num(_merged_or_near(w_rate, r'收益率')) if w_rate else None
    vs_sh = _num(_merged_or_near(w_vs, r'跑赢[^0-9]*')) if w_vs else None
    beat = _num(_merged_or_near(w_beat, r'战胜投资者')) if w_beat else None
    total = _num(_merged_or_near(w_total, r'总收益\(?元\)?[①②③]?')) if w_total else None
    closed = _num(_merged_or_near(w_closed, r'清仓次数')) if w_closed else None
    win = _num(_merged_or_near(w_win, r'交易胜率')) if w_win else None
    return {
        'rate': rate,                 # 收益率 %
        'vs_sh': vs_sh,               # 跑赢上证指数 %
        'beat_investors': beat,       # 战胜投资者 %
        'total': total,               # 总收益(元)
        'closed': closed,             # 清仓次数
        'win_rate': win,              # 交易胜率 %
    }


def _trade_panel_open(main):
    """交易面板是否开着：左菜单（卖出/撤单，y≈472-520）可见即认为开着。

    实测左菜单 买入@~424 / 卖出@472 / 撤单@520（2566x1532 最大化），
    裁剪必须从 y≈383(0.25) 起。
    """
    img = _shot(main['hwnd'])
    if not img:
        return False
    words = _ocr_tokens(img, box=(0.0, 0.25, 0.18, 1.0))
    return bool(_find(words, r'^卖出$|^撤单$|^买入$'))


def _click_profit_menu(pids, main, deadline):
    """左侧菜单点「收益分析」（实测 @y1144）；账户分析组折叠时先展开。

    冷启动实测：账户分析默认折叠（子项 收益分析/持仓分析/操作分析 隐藏），
    需点账户分析展开。展开后立刻复验，没展开就再点一次（防止一次点击被吞）。
    """
    for k in range(4):
        if time.monotonic() > deadline:
            return False
        img = _shot(main['hwnd'])
        words = _ocr_tokens(img, box=(0.0, 0.25, 0.18, 1.0)) if img else []
        item = _find(words, r'收益分析')
        if item:
            _click_win(main, item['cx'], item['cy'])
            return True
        grp = _find(words, r'账户分析')
        if grp:
            _dbg_save('profit_menu_state%d' % k, img=img, words=words)
            _click_win(main, grp['cx'], grp['cy'])
            time.sleep(2.0)             # 等菜单展开动画
            # 复验：展开了没？没展开（点击被吞/坐标偏）就用 x1+15 的箭头区再点一次
            img2 = _shot(main['hwnd'])
            words2 = _ocr_tokens(img2, box=(0.0, 0.25, 0.18, 1.0)) if img2 else []
            if not _find(words2, r'收益分析'):
                grp2 = _find(words2, r'账户分析')
                if grp2:
                    _click_win(main, min(grp2['x1'] + 15, main['w'] - 5), grp2['cy'])
                    time.sleep(2.0)
            continue
        _dbg_save('profit_menu_bare%d' % k, img=img, words=words)
        return False                    # 菜单条里连账户分析都没有 → 面板多半没开
    return False


def _open_profit_page(pids, main, deadline):
    """打开收益分析页。返回验证用的内容区 OCR words。

    内容裁剪从 y≈398(0.26) 起：收益表现卡标题@428、收益率行@530、
    周期 tab 行@560、跑赢/战胜行@654、总收益行@884；再往上就是行情页内容。
    开面板链路（F12/菜单）允许整轮重试：冷启动后偶发弹窗/首点吞掉，扫一轮再试常能过。
    """
    words = []
    for attempt in range(3):
        if time.monotonic() > deadline:
            break
        if _click_profit_menu(pids, main, deadline):
            # 收益分析是内嵌网页，冷启动后 CEF 首次加载可达 10-30s → 轮询验证
            verified = False
            for _ in range(4):
                time.sleep(3.0)
                img = _shot(main['hwnd'])
                words = _ocr_tokens(img, box=(0.25, 0.26, 1.0, 1.0)) if img else []
                if _find(words, r'收益表现|收益排名|收益率'):
                    verified = True
                    break
            if verified:
                return words
            continue
        # 左菜单找不到收益分析 → 交易面板没开，走开面板链路（整轮可重试）
        try:
            if not _trade_panel_open(main):
                _open_trade_via_f12(pids, main, deadline)
                if not _trade_panel_open(main):
                    _open_trade_via_menu(pids, main, deadline)
                    _handle_login(pids, deadline)
                    _sweep_popups(pids, main, deadline)
                    time.sleep(1.0)
        except EmGrabError as e:
            _dbg_save('profit_panel_retry%d' % attempt, img=_shot(main['hwnd']))
            _send_esc(main['hwnd'])
            _sweep_popups(pids, main, deadline)
            _handle_login(pids, deadline)
            if attempt == 2:
                raise
            time.sleep(1.0)
            continue
        time.sleep(0.8)
    _dbg_save('profit_open_fail', img=_shot(main['hwnd']))
    raise EmGrabError('未能打开「收益分析」页（左菜单未找到或页面未加载）')


# 收益分析页实测几何（2566×1532）：周期 tab 行 @y≈560，x1483-2071；
# 收益表现卡汇总标签/数值 @x720-1364，y428-936。收窄裁剪提速 OCR 且天然排除
# 收益排名卡（y1128+）的同名 tab 与图表轴标签（x1458+，x 窗口外）。
_TAB_CROP = (0.55, 0.30, 0.88, 0.42)
_PARSE_CROP = (0.25, 0.26, 0.63, 0.68)


def _click_period_tab(main, period):
    """内容区点收益表现卡的周期 tab（裁剪内只有收益表现的 tab，排名卡 tab 在裁剪外）。"""
    img = _shot(main['hwnd'])
    if not img:
        return False
    words = _ocr_tokens(img, box=_TAB_CROP)
    cands = [w for w in words if w['text'].replace(' ', '') == period]
    if not cands:
        cands = [w for w in words if re.search(r'^' + period + r'[周月年至今]*$', w['text'].replace(' ', ''))]
    if not cands:
        return False
    cands.sort(key=lambda w: w['cy'])
    if cands[0]['cy'] > 700:            # 不在 tab 行高度 → 不是收益表现的 tab
        return False
    w = cands[0]
    _click_win(main, w['cx'], w['cy'])
    return True


def _grab_profit_periods(pids, main, deadline):
    """逐周期切 tab 并解析收益表现卡。返回 {period: {...}|None}。

    点击后校验卡片真的切到了该周期：内容区汇总标签带周期前缀
    （须含「收益」或数字——排除 tab 行被 OCR 粘连出的假 token）。
    未确认切换时，与上一周期 total 相同 → 判为残留页拒绝入库（宁可空缺不给错数），
    total 不同 → 大概率已切但标签 OCR 损坏，放行。
    """
    out = {}
    for i, period in enumerate(PROFIT_PERIODS):
        if time.monotonic() > deadline:
            out[period] = None
            continue
        prev = out.get(PROFIT_PERIODS[i - 1]) if i > 0 else None
        prev_total = prev.get('total') if isinstance(prev, dict) else None
        got = None
        for _try in range(2):
            if not _click_period_tab(main, period):
                break
            time.sleep(1.8 if _try == 0 else 2.5)  # 等卡片数字刷新（重试多等一会）
            img = _shot(main['hwnd'])
            words = _ocr_tokens(img, box=_PARSE_CROP) if img else []
            got = _parse_profit_summary(words)
            toks = [w['text'].replace(' ', '') for w in words]
            switched = any(t.startswith(period) and len(t) > len(period)
                           and ('收益' in t or re.search(r'\d', t))
                           for t in toks)
            if got and switched:
                break                       # 汇总标签确认切到了该周期
            if got and _try == 1:           # 末次尝试：能排除残留才收
                if prev_total is not None and got.get('total') is not None \
                        and abs(got['total'] - prev_total) < 1e-9:
                    got = None              # 与上一周期完全同数 → 残留页，弃
                break
            got = None                      # 未确认切换/解析失败 → 重点一次
            time.sleep(1.0)
        out[period] = got
    return out


def _read_cache():
    """文件缓存（跨进程可见：flask GET 与抓取子进程共享）。

    只要文件在就返回，并带 age_sec / stale 标记——持仓是「多久以前的快照」
    而不是「过期作废」：抓一次要抢鼠标 ~30s，页面不该因为超过 5 分钟就显示空。
    是否重新抓由调用方按 stale 决定（grab_positions 只在 fresh 时跳过）。
    """
    try:
        with open(_CACHE_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
        age = time.time() - d.get('grabbed_at', 0)
        d = dict(d)
        d['age_sec'] = int(age)
        d['stale'] = age >= CACHE_TTL
        d['cached'] = True
        return d
    except Exception:
        return None


def _write_cache(data):
    try:
        with open(_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def cached_positions():
    """给前端进页面时预热：有未过期缓存就返回，否则 None（绝不触发真抓）。"""
    return _read_cache()


def grab_positions(force=False):
    """对外入口：抓持仓（带文件缓存/锁/超时）。返回 dict，失败抛 EmGrabError。

    既支持 flask 进程内直调，也支持 `python core/em_grab.py` 子进程方式
    （见 __main__；flask 路由用子进程方式——同进程内 onnx OCR 实测慢 8 倍）。
    """
    if not force:
        c = _read_cache()
        if c and not c.get('stale'):
            return c

    if not _LOCK.acquire(blocking=False):
        raise GrabBusy('已有一次抓取在进行中，请稍候')
    t0 = time.monotonic()
    try:
        deadline = t0 + DEADLINE
        pids, wins = _ensure_client(deadline)
        main = wins[0]
        _stage(t0, 'ensure_client')
        if main['iconic'] or main['area'] < 400 * 300:
            _foreground(main['hwnd'])
        _sweep_popups(pids, main, deadline)
        _stage(t0, 'sweep_popups')
        _handle_login(pids, deadline)
        _stage(t0, 'handle_login')
        positions = _ensure_positions_visible(pids, main, deadline)
        _stage(t0, 'ensure_positions_visible')

        data = {
            'positions': positions,
            'grabbed_at': time.time(),
            'elapsed_ms': int((time.monotonic() - t0) * 1000),
            'note': '客户端读屏 OCR · %d 行' % len(positions),
            'window': [main['l'], main['t'], main['w'], main['h']],
        }
        _write_cache(data)
        return dict(data)
    finally:
        _LOCK.release()


_CACHE_PROFIT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  'data', 'em_profit_cache.json')


def _read_profit_cache():
    """收益分析文件缓存（TTL 1 天：数据变化慢、抓取要抢鼠标 2-5 分钟）。"""
    try:
        with open(_CACHE_PROFIT_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if time.time() - d.get('grabbed_at', 0) < PROFIT_CACHE_TTL:
            d = dict(d)
            d['cached'] = True
            return d
    except Exception:
        pass
    return None


def _write_profit_cache(data):
    try:
        with open(_CACHE_PROFIT_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def cached_profit():
    """给前端进页面时预热：有未过期缓存就返回，否则 None（绝不触发真抓）。"""
    return _read_profit_cache()


def cached_profit_any():
    """最近一次收益分析缓存，**过期也返回**（账号页要显示「抓取于 X」而不是空白）。

    与 cached_profit 的区别只在于不吃 TTL：收益数据一天只抓一次、抓一次要抢
    鼠标 2-5 分钟，账号页把最后一次结果连同 grabbed_at/stale 一起摆出来，
    比直接显示「暂无数据」有用。stale=True 表示已超出 TTL，需手动刷新。
    """
    try:
        with open(_CACHE_PROFIT_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not isinstance(d, dict) or not d.get('grabbed_at'):
            return None
        d = dict(d)
        d['cached'] = True
        d['stale'] = (time.time() - float(d.get('grabbed_at') or 0)) >= PROFIT_CACHE_TTL
        return d
    except Exception:
        return None


def _row_text(words, anchor, band=10):
    """把 anchor 同一行（±band px）的 token 按 x 拼接成整句（OCR 常把气泡拆成多个 token）。"""
    row = [w for w in words if abs(w['cy'] - anchor['cy']) <= band]
    row.sort(key=lambda w: w['x0'])
    return ''.join(w['text'].replace(' ', '') for w in row)


def _parse_rank_bubble(words):
    """收益排名卡「战胜了 XX% 的股友」气泡 → 百分数（尽力而为，渲染与否随客户端）。"""
    for w in words:
        if re.search(r'战胜了?', w['text']):
            m = re.search(r'战胜了?\s*([\d.]+)\s*%', _row_text(words, w))
            if m:
                return {'beat_friends': float(m.group(1))}
    return None


def _scroll_content(main, ticks=3, up=False, xr=0.52, yr=0.55):
    """在收益分析内容区模拟鼠标滚轮滚动，暴露视口下方（收益排名卡等）内容。

    收益分析是内嵌网页（CEF），下方还有收益排名卡等数据不在首屏，不滚动时
    _PARSE_CROP/首屏 OCR 读不到。把光标移进内容区后发 WM_MOUSEWHEEL：
    - 负 delta = 向下滚（看下方）→ 默认
    - 正 delta = 向上滚（回顶部，保证周期 tab 行与收益表现卡重新入屏）
    """
    if not main:
        return
    u32.SetCursorPos(int(main['l'] + main['w'] * xr),
                     int(main['t'] + main['h'] * yr))
    time.sleep(0.12)
    step = 120 if up else -120
    for _ in range(max(1, int(ticks))):
        u32.mouse_event(0x0800, 0, 0, step, 0)   # MOUSEEVENTF_WHEEL
        time.sleep(0.15)
    time.sleep(0.6)                              # 等页面重排/数据渲染


def _grab_rank_with_scroll(pids, main, deadline):
    """滚动暴露收益排名卡并复读百分比（尽力补齐『战胜了 XX% 的股友』）。

    无论读没读到，最后必滚回页面顶部（finally），保证后续周期 tab 行与
    收益表现卡重新回到视口，避免影响周期切换。
    """
    rank = None
    try:
        _scroll_content(main, ticks=4)               # 向下滚 4 格，露出排名卡
        img = _shot(main['hwnd'])
        if img:
            words = _ocr_tokens(img, box=(0.25, 0.40, 1.0, 1.0))
            rank = _parse_rank_bubble(words)
    finally:
        _scroll_content(main, ticks=9, up=True)      # 钉回顶部（向上多滚靠吸附上限归零）
    return rank


_LOWER_CARD_TITLES = ('收益日历', '收益贡献', '总资产变动')

_WEEKDAY_RX = re.compile(r'^周[一二三四五六日]$')
_DATE_RX = re.compile(r'^(\d{1,2})$')
_VAL_RX = re.compile(r'^[+\-−][\d,]+(?:\.\d+)?$|^[\d,]+\.\d+$')   # 带符号金额或纯小数（排除纯日期整数）
_MONTH_RX = re.compile(r'(\d{4})年(\d{1,2})月')
_TICKER_RX = re.compile(r'沪股通|深股通|沪深300|创业板指|科创综指|24小时直播|\[全部\]|^CN$')


def _ticker_ycut(words):
    """底部行情滚动栏的 y 截断线：其下 token 一律不进卡片解析（防数字污染）。"""
    ys = [w['cy'] for w in words if _TICKER_RX.search(w['text'].replace(' ', ''))]
    return (min(ys) - 12) if ys else None


def _parse_calendar(words, anchor):
    """收益日历：按列配对 + 月份推算完整网格。

    客户端每格：日期在上（大号）、收益额在下（小号），垂直间距 23~53px 不等，
    日期与数值常被 OCR 漏读（选中日绿底、跨月灰字）——逐列把日期 token 与其
    正下方 8~70px 内的数值 token 配对；无日期的孤儿数值按 y 归簇。再由月份
    （2026年09月）推算出整月 5×5 网格，把 OCR 结果映射回标准格位，漏读日期
    自动补全。另抓月总收益（2026年09月总收益：-2239.80）。
    """
    ycut = _ticker_ycut(words)
    below = [w for w in words
             if w['cy'] > anchor['cy'] and (ycut is None or w['cy'] < ycut)]
    month = None
    for w in below[:40]:
        m = _MONTH_RX.search(w['text'].replace(' ', ''))
        if m:
            month = '%s-%02d' % (m.group(1), int(m.group(2)))
            break
    cols = sorted((w for w in below if _WEEKDAY_RX.match(w['text'].strip())),
                  key=lambda w: w['cx'])
    if len(cols) < 5:
        return None
    cols = cols[:5]
    col_centers = [c['cx'] for c in cols]
    header_cy = sum(c['cy'] for c in cols) / 5
    grid = [w for w in below
            if w['cy'] > header_cy + 10
            and w['x0'] >= cols[0]['x0'] - 40
            and w['x1'] <= cols[-1]['x1'] + 40]

    # 逐列：日期↔正下方数值配对；孤儿数值（日期漏读）单独成 cell
    cells = []
    for ci in range(5):
        col_toks = [w for w in grid
                    if min(range(5), key=lambda i: abs(w['cx'] - col_centers[i])) == ci]
        dates = [w for w in col_toks if _DATE_RX.match(w['text'].strip())]
        vals = [w for w in col_toks
                if _VAL_RX.match(w['text'].strip().replace('−', '-').replace(',', ''))]
        for d in dates:
            val = None
            for v in sorted(vals, key=lambda v: v['cy']):
                if 8 <= v['cy'] - d['cy'] <= 70:
                    val = _num(v['text'])
                    break
            cells.append({'ci': ci, 'date': int(d['text'].strip()), 'val': val, 'y': d['cy']})
        for v in vals:
            if not any(8 <= v['cy'] - d['cy'] <= 70 for d in dates):
                cells.append({'ci': ci, 'date': None, 'val': _num(v['text']), 'y': v['cy']})
    if not cells:
        return None

    # 聚簇成周（相邻 y 差 > 60 开新簇；日期行与紧随的数值行自然同簇）
    cells.sort(key=lambda c: (c['y'], c['ci']))
    clusters, cur, last_y = [], [], None
    for c in cells:
        if last_y is not None and c['y'] - last_y > 60:
            clusters.append(cur)
            cur = []
        cur.append(c)
        last_y = c['y']
    if cur:
        clusters.append(cur)

    # 月总收益
    month_total = None
    for w in below:
        if '总收益' in w['text'] and w['cy'] > header_cy:
            nums = re.findall(r'-?\d[\d,]*\.\d+', w['text'])
            if nums:
                month_total = _num(nums[-1])
            break

    # 月份推算整月网格：offset=1号是周几(0=周一)；格(r,c) 日期 = r*7+c-offset+1
    out_weeks = None
    if month:
        yy, mm = int(month[:4]), int(month[5:7])
        offset = _dt_date(yy, mm, 1).weekday()
        days = _cal_monthrange(yy, mm)[1]
        n_rows = -(-(offset + days) // 7)
        grid_cells = [[None] * 5 for _ in range(n_rows)]
        row_ys = {}
        for cl in clusters:
            votes = {}
            for c in cl:
                if c['date'] and 1 <= c['date'] <= days:
                    r = (c['date'] - 1 + offset - c['ci']) / 7.0
                    if r == int(r) and 0 <= r < n_rows:
                        votes[int(r)] = votes.get(int(r), 0) + 1
            row = None
            if votes:
                row = max(votes, key=votes.get)
            else:
                ds = [c['date'] for c in cl if c['date']]
                if ds:
                    if max(ds) >= 25:          # 全为上月末尾日期 → 首行
                        row = 0
                    elif min(ds) <= 7:         # 全为下月开头日期 → 末行
                        row = n_rows - 1
            if row is None:                    # 纯孤儿数值簇：按 y 就近归行
                for r in sorted(row_ys):
                    if abs(cl[0]['y'] - row_ys[r]) <= 110:
                        row = r
                        break
            if row is None:
                continue
            row_ys.setdefault(row, cl[0]['y'])
            for c in cl:
                d = row * 7 + c['ci'] - offset + 1
                if not (1 <= d <= days):
                    continue                   # 跨月格不放值
                if grid_cells[row][c['ci']] is None:
                    grid_cells[row][c['ci']] = {'date': d, 'val': c['val']}
                elif c['val'] is not None and grid_cells[row][c['ci']]['val'] is None:
                    grid_cells[row][c['ci']]['val'] = c['val']
        for r in range(n_rows):
            for c in range(5):
                if grid_cells[r][c] is None:
                    d = r * 7 + c - offset + 1
                    grid_cells[r][c] = {'date': d if 1 <= d <= days else None, 'val': None}
        out_weeks = grid_cells
    else:
        # 无月份：退回按簇出周（日期可能缺）
        out_weeks = []
        for cl in clusters:
            row = [None] * 5
            for c in cl:
                if row[c['ci']] is None:
                    row[c['ci']] = {'date': c['date'], 'val': c['val']}
                elif c['val'] is not None and row[c['ci']]['val'] is None:
                    row[c['ci']]['val'] = c['val']
            out_weeks.append(row)

    if sum(1 for r in out_weeks if any(x and x['date'] for x in r)) < 2:
        return None
    return {'weeks': out_weeks, 'month': month, 'month_total': month_total,
            'col_names': ['周一', '周二', '周三', '周四', '周五']}


_CONTRIB_COLS = ('证券名称', '证券代码', '证券市场', '所属行业', '日收益率', '日收益额')


def _parse_contrib(words, anchor):
    """收益贡献：表头锚点列定位 + 行重建。

    客户端表：序号|证券名称|证券代码|证券市场|所属行业|日收益率|日收益额，
    表头「日收益额-」带排序符号需前缀匹配；行内「+ 45.00」会被 OCR 拆成
    两个相邻 token 需拼接；底部行情栏数字用 y 截断挡掉。序号列 OCR 常误读
    （选中行绿底），前端按行号自动生成，此处不采集。
    """
    ycut = _ticker_ycut(words)
    below = [w for w in words
             if w['cy'] > anchor['cy'] and (ycut is None or w['cy'] < ycut)]
    heads = {}
    for w in below:
        t = w['text'].replace(' ', '')
        for c in _CONTRIB_COLS:
            if t.startswith(c) and c not in heads:
                heads[c] = w
    if len(heads) < 5:
        return None
    hy = min(h['cy'] for h in heads.values())
    x_lo = min(h['x0'] for h in heads.values()) - 30
    x_hi = max(h['x1'] for h in heads.values()) + 40
    data = [w for w in below
            if hy + 10 < w['cy'] <= hy + 340
            and x_lo <= w['x0'] and w['x1'] <= x_hi]
    data.sort(key=lambda w: w['cy'])

    # 先按 y 分行（行内 y 有 ±3px 抖动），行内按 x 排序后再拼接相邻 token
    rows_raw, cur, last_y = [], [], None
    for w in data:
        if last_y is not None and w['cy'] - last_y > ROW_GAP:
            rows_raw.append(cur)
            cur = []
        cur.append(w)
        last_y = w['cy']
    if cur:
        rows_raw.append(cur)

    anchors = [(c, heads[c]['cx']) for c in _CONTRIB_COLS if c in heads]
    out = []
    for row in rows_raw:
        row.sort(key=lambda w: w['x0'])
        merged = []                       # 「+」「45.00」→「+45.00」
        for w in row:
            if merged and -2 <= w['x0'] - merged[-1]['x1'] < 20:
                m = merged[-1]
                m['text'] += w['text']
                m['x1'] = w['x1']
                m['cx'] = (m['x0'] + m['x1']) / 2
            else:
                m = dict(w)
                merged.append(m)
        rec = {c: None for c, _ in anchors}
        used = set()
        for w in merged:
            cands = sorted(anchors, key=lambda a: abs(w['cx'] - a[1]))
            name, ax = cands[0]
            nxt = cands[1][1] if len(cands) > 1 else ax + 200
            if abs(w['cx'] - ax) > max(60, abs(nxt - ax) / 2) or name in used:
                continue
            rec[name] = w['text'].strip()
            used.add(name)
        if rec.get('证券名称') and (rec.get('证券代码') or rec.get('日收益额')):
            out.append(rec)
    if not out:
        return None
    # 标题日期 (2026-09-11)：与标题同行、紧随其右
    date = None
    for w in words:
        if abs(w['cy'] - anchor['cy']) <= 8 and w['x0'] > anchor['x0'] - 5:
            m = re.search(r'\d{4}-\d{2}-\d{2}', w['text'].replace(' ', ''))
            if m:
                date = m.group(0)
                break
    other = None
    for w in below:
        t = w['text'].replace(' ', '')
        if t.startswith('其他收益'):
            rest = t.replace('其他收益', '')
            if rest:
                other = _num(rest)
            else:
                for w2 in below:
                    if abs(w2['cy'] - w['cy']) <= 8 and w2['x0'] > w['x0']:
                        other = _num(w2['text'])
                        break
            break
    return {'date': date, 'other': other, 'rows': out}


def _parse_asset_change(words, anchor):
    """总资产变动树状图：标签-数值配对。

    左列：银证转入/银证转出/其他流入；右列：期初总资产/净流入/账户盈亏/期末总资产。
    每项标签在上、数值紧贴其下（同 x 中心，间距 48~53px）。数值拒绝带 % 的
    token（上方持仓表收益率列污染）；标题与标签间有周期 tab，窗口放宽到 600。
    ≥4 项有效才接受。
    """
    below = [w for w in words if 0 < w['cy'] - anchor['cy'] <= 600]
    labels = {}
    for w in below:
        t = w['text'].replace(' ', '')
        for key in ('银证转入', '银证转出', '其他流入', '净流入',
                     '期初总资产', '账户盈亏', '期末总资产'):
            if t == key and key not in labels:
                labels[key] = w
                break
    out = {}
    for key, lw in labels.items():
        for w in sorted(below, key=lambda w: w['cy']):
            if w is lw or '%' in w['text']:
                continue
            if abs(w['cx'] - lw['cx']) > 70:
                continue
            if 8 <= w['cy'] - lw['cy'] <= 55:
                v = _num(w['text'])
                if v is not None:
                    out[key] = v
                    break
    if sum(1 for v in out.values() if v is not None) < 4:
        return None
    return out


def _merge_calendar(old, new):
    """跨滚动档合并日历：填空不覆盖（各档可见的周不同，合起来才完整）。"""
    if not old:
        return new
    if not new:
        return old
    out = dict(old)
    if old.get('month_total') is None and new.get('month_total') is not None:
        out['month_total'] = new['month_total']
    if old.get('month') is None and new.get('month') is not None:
        out['month'] = new['month']
    ow, nw = old.get('weeks') or [], new.get('weeks') or []
    weeks = []
    for r in range(max(len(ow), len(nw))):
        row = []
        for c in range(5):
            a = ow[r][c] if r < len(ow) and c < len(ow[r]) else None
            b = nw[r][c] if r < len(nw) and c < len(nw[r]) else None
            if a and b:
                row.append({'date': a['date'] or b['date'],
                            'val': a['val'] if a['val'] is not None else b['val']})
            else:
                row.append(a or b)
        weeks.append(row)
    out['weeks'] = weeks
    return out


def _grab_lower_cards(pids, main, deadline):
    """滚动收益分析页到下方，抓「收益日历 / 收益贡献 / 总资产变动」卡片内容。

    逐档滚动（8 格到底，再逐格下探 5 档）：日历跨档合并（各档可见周不同），
    贡献/资产首档成功即定格。
    """
    cards = {}
    _scroll_content(main, ticks=8)
    for stop in range(5):
        if time.monotonic() > deadline:
            break
        img = _shot(main['hwnd'])
        if img is None:
            break
        _dbg_save('profit_lower_%d' % stop, img=img)
        words = _ocr_tokens(img, box=(0.10, 0.28, 1.0, 1.0))
        for title in _LOWER_CARD_TITLES:
            if title != '收益日历' and title in cards:
                continue
            h = _find(words, r'^%s$' % title) or _find(words, title)
            if not h:
                continue
            parsed = None
            if title == '收益日历':
                parsed = _parse_calendar(words, h)
                if parsed:
                    cards[title] = _merge_calendar(cards.get(title), parsed)
            elif title == '收益贡献':
                parsed = _parse_contrib(words, h)
                if parsed:
                    cards[title] = parsed
            elif title == '总资产变动':
                parsed = _parse_asset_change(words, h)
                if parsed:
                    cards[title] = parsed
        # 日历标题滚出视口后，「2026年09月总收益：-2239.80」行仍可见 → 直接补抓
        cal = cards.get('收益日历')
        if cal and (cal.get('month_total') is None or cal.get('month') is None):
            ycut = _ticker_ycut(words)
            for w in words:
                if ycut is not None and w['cy'] >= ycut:
                    continue
                t = w['text']
                if cal.get('month_total') is None and '总收益' in t and '年' in t:
                    nums = re.findall(r'-?\d[\d,]*\.\d+', t)
                    if nums:
                        cal['month_total'] = _num(nums[-1])
                if cal.get('month') is None:
                    m = _MONTH_RX.search(t.replace(' ', ''))
                    if m:
                        cal['month'] = '%s-%02d' % (m.group(1), int(m.group(2)))
        _scroll_content(main)
    return cards


def grab_profit(force=False):
    """对外入口：抓收益分析（交易面板左菜单「收益分析」页，5 周期逐个 OCR）。"""
    if not force:
        c = _read_profit_cache()
        if c:
            return c

    if not _LOCK.acquire(blocking=False):
        raise GrabBusy('已有一次抓取在进行中，请稍候')
    t0 = time.monotonic()
    try:
        deadline = t0 + PROFIT_DEADLINE
        pids, wins = _ensure_client(deadline)
        main = wins[0]
        if main['iconic'] or main['area'] < 400 * 300:
            _foreground(main['hwnd'])
        _sweep_popups(pids, main, deadline)
        _handle_login(pids, deadline)

        content = _open_profit_page(pids, main, deadline)
        # 收益排名卡的「战胜了 XX% 的股友」气泡（尽力而为：渲染与否随客户端；
        # OCR 常拆成 战胜了/55.08%/的股友 多 token → 按行拼接后正则）
        rank = _parse_rank_bubble(content)
        if not rank:
            rank = _grab_rank_with_scroll(pids, main, deadline)  # 内部必滚回顶部
        # 钉回页面顶部：任何先前滚动都不得影响下方周期 tab 行与收益表现卡的抓取
        _scroll_content(main, ticks=9, up=True)
        time.sleep(0.8)
        periods = _grab_profit_periods(pids, main, deadline)
        ok = [p for p, v in periods.items() if v]
        if not ok:
            img = _shot(main['hwnd'])
            _dbg_save('profit_parse_fail', img=img,
                      words=_ocr_tokens(img, box=(0.25, 0.26, 1.0, 1.0)) if img else None)
            # 单独留档周期 tab 行区域，诊断切周期失败的具体情况
            img_status = _shot(main['hwnd'])
            if img_status:
                _dbg_save('period_tab_fail', img=img_status,
                          words=_ocr_tokens(img_status, box=(0.55, 0.30, 0.88, 0.42)))
            raise EmGrabError('收益分析页已打开但未解析到任何周期数据')

        # 滚动到页面下部，抓「收益日历 / 收益贡献 / 总资产变动」卡（尽力而为，不阻断）
        lower = {}
        try:
            lower = _grab_lower_cards(pids, main, deadline)
        except Exception:
            lower = {}

        data = {
            'periods': periods,
            'rank': rank,
            'lower': lower,
            'grabbed_at': time.time(),
            'elapsed_ms': int((time.monotonic() - t0) * 1000),
            'note': '客户端读屏 OCR · %d 个周期%s%s' % (
                len(ok), ' · 含排名' if rank else '',
                ' · 含下部卡' if lower else ''),
            'window': [main['l'], main['t'], main['w'], main['h']],
        }
        _write_profit_cache(data)
        return dict(data)
    finally:
        _LOCK.release()


def wake_session(verify=True):
    """只把客户端切到「收益分析」页，续上 jywgmix.18.cn 的**服务端**会话（不做 OCR）。

    为什么需要：`.18.cn` 的会话是服务端过期 —— 客户端只是启动（停在行情/自选页）不会
    续期，Cookie 库里 `jyweb_session` 还在、甚至没过期（exp 2027-12），接口却回
    「您的登录已超时，为保证您的账户安全，请重新登录」。真打开一次收益分析页，服务端
    把会话续上，之后 em_web 直连立刻能取数。全程约 20~60s，会短暂接管鼠标键盘。

    Args:
        verify: True 时打开后用 em_web.available() 打一发真实接口确认会话已续上。
    """
    import sys as _sys
    t0 = time.monotonic()
    deadline = t0 + 240
    if not _LOCK.acquire(blocking=False):
        raise GrabBusy('已有一次抓取在进行中，请稍候')
    try:
        pids, wins = _ensure_client(deadline)
        main = wins[0]
        if main['iconic'] or main['area'] < 400 * 300:
            _foreground(main['hwnd'])
        _sweep_popups(pids, main, deadline)
        _handle_login(pids, deadline)

        content = _open_profit_page(pids, main, deadline)
        time.sleep(6)      # CEF 页面渲染完才会发请求续会话
        out = {
            'opened': bool(content),
            'words': len(content or []),
            'elapsed_ms': int((time.monotonic() - t0) * 1000),
        }
        if verify:
            backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if backend not in _sys.path:
                _sys.path.insert(0, backend)
            try:
                from core import em_web
                ok, msg = em_web.available()
            except Exception as e:                       # noqa: BLE001
                ok, msg = False, '%s: %s' % (type(e).__name__, e)
            out['available'] = {'ok': bool(ok), 'msg': msg}
        return out
    finally:
        _LOCK.release()


if __name__ == '__main__':
    # 子进程 CLI：stdout 只输出一行 JSON 结果（flask 路由解析用）；--profit 抓收益分析
    import sys
    try:
        if '--profit' in sys.argv[1:]:
            _d = grab_profit(force=True)
        elif '--wake' in sys.argv[1:]:
            _d = wake_session()
        else:
            _d = grab_positions(force=True)
        print(json.dumps({'code': 0, 'data': _d}, ensure_ascii=False))
    except Exception as _e:
        print(json.dumps({'code': 1, 'msg': '%s: %s' % (type(_e).__name__, _e)},
                         ensure_ascii=False))
