# -*- coding: utf-8 -*-
"""收藏夹整理 · 工作台子应用后端

纯标准库 http.server，零第三方依赖（系统 Python 直接跑）。

路由
----
GET  /                       → app/bookmarks/index.html
GET  /<静态文件>              → app/bookmarks/ 下的资源
GET  /api/health             → 健康检查
GET  /api/state              → 轻量状态（给桌面卡片 / 首屏用，不含全量数据）
POST /api/scan               → 扫描 Chrome Bookmarks → 写 scan_cache.json
GET  /api/plan               → 读上次分析结果
POST /api/analyze            → 跑归位规则（自动 scan 或复用缓存）→ 写 plan.json
POST /api/override           → 手动调整一条书签的归位（写 overrides.json）
POST /api/reset-overrides    → 清空手动调整
POST /api/apply              → 写回 Chrome（强制备份 + 要求 Chrome 已退出）
GET  /api/export             → 导出计划 JSON（不含原树，只有 guid→路径）
GET  /api/backups            → 列出备份文件
"""

import json
import os
import sys
import traceback
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BASE, '..', '..'))
APP_FRONTEND = os.path.join(ROOT, 'app', 'bookmarks')
# 数据统一放仓库根的 data/<appid>/（与其它子应用一致），不要放在 system/ 下 ——
# 主进程的桌面卡片按 DATA_DIR/bookmarks 读，两边必须指向同一处。
DATA = os.path.join(ROOT, 'data', 'bookmarks')
BACKUP_DIR = os.path.join(DATA, 'backups')

SCAN_CACHE = os.path.join(DATA, 'scan_cache.json')
PLAN_FILE = os.path.join(DATA, 'plan.json')
OVERRIDE_FILE = os.path.join(DATA, 'overrides.json')
CONFIG_FILE = os.path.join(DATA, 'config.json')

PORT = 58016

sys.path.insert(0, BASE)
import chrome as chrome_mod      # noqa: E402
import rules as rules_mod        # noqa: E402


# ------------------------------------------------------------------
# 小工具
# ------------------------------------------------------------------
def ensure_dirs():
    for d in (DATA, BACKUP_DIR):
        os.makedirs(d, exist_ok=True)


def read_json(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    ensure_dirs()
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def load_config():
    cfg = read_json(CONFIG_FILE, {}) or {}
    return cfg


# ------------------------------------------------------------------
# 核心流程
# ------------------------------------------------------------------
def do_scan(profile=None):
    """扫描 Chrome Bookmarks，落盘缓存。"""
    cfg = load_config()
    path = cfg.get('bookmarks_path') or None
    res = chrome_mod.scan(profile=profile or cfg.get('profile'), path=path)
    if not res.get('ok'):
        return res
    write_json(SCAN_CACHE, res)
    return res


def load_scan():
    return read_json(SCAN_CACHE)


def _build_plan_tree(items, plan_items_by_guid):
    """由 plan_path 重建右栏树。

    空文件夹：冻结文件夹下的空壳要保留（用户明确要求这些原样不动），
    做法是把原树里在冻结顶层下的所有文件夹路径都塞进 paths 集合。
    """
    paths = set()
    for it in plan_items_by_guid.values():
        p = it['plan_path']
        parts = p.split('/')
        for i in range(1, len(parts) + 1):
            paths.add('/'.join(parts[:i]))

    # 补回冻结文件夹下的空壳
    scan = load_scan() or {}
    tree = scan.get('tree') or []
    for node in chrome_mod.iter_folders(tree):
        p = (node.get('path') or '').lstrip('/')
        if not p:
            continue
        parts = p.split('/')
        # 去掉 root 名（书签栏/其他书签）
        if parts and parts[0] in ('书签栏', '其他书签', '移动设备书签'):
            parts = parts[1:]
        if not parts:
            continue
        if parts[0] in rules_mod.FROZEN:
            paths.add('/'.join(parts))

    # 建节点表
    nodes = {}
    for p in paths:
        parts = p.split('/')
        node = {'type': 'folder', 'name': parts[-1], 'path': p,
                'children': [], 'count': 0}
        nodes[p] = node

    roots = []
    for p in sorted(nodes, key=lambda x: (x.count('/'), rules_mod.folder_sort_key(x))):
        if '/' in p:
            parent = p.rsplit('/', 1)[0]
            if parent in nodes:
                nodes[parent]['children'].append(nodes[p])
            else:
                roots.append(nodes[p])
        else:
            roots.append(nodes[p])

    # 挂书签
    for it in plan_items_by_guid.values():
        p = it['plan_path']
        if p not in nodes:
            continue
        nodes[p]['children'].append({
            'type': 'url', 'name': it['name'], 'url': it['url'],
            'guid': it['guid'], 'year': it.get('year'),
            'origin': it.get('origin'), 'rule': it.get('rule'),
        })

    # 排序：文件夹在前、书签在后；各自按名称
    def sort_tree(n):
        kids = n.get('children') or []
        folders = sorted([c for c in kids if c['type'] == 'folder'],
                         key=lambda c: rules_mod.folder_sort_key(c['path']))
        urls = sorted([c for c in kids if c['type'] == 'url'],
                      key=lambda c: (c.get('name') or '').lower())
        n['children'] = folders + urls
        for c in folders:
            sort_tree(c)
        n['count'] = sum(1 for c in n['children'] if c['type'] == 'url') + \
            sum(c.get('count', 0) for c in folders)
        return n

    roots.sort(key=lambda n: rules_mod.folder_sort_key(n['path']))
    return [sort_tree(r) for r in roots]


def do_analyze(rescan=False, profile=None):
    """跑归位规则，产出左右两栏需要的完整数据包。"""
    scan = load_scan() if not rescan else None
    if not scan or rescan:
        scan = do_scan(profile=profile)
        if not scan.get('ok'):
            return scan

    items = scan.get('items') or []
    overrides = read_json(OVERRIDE_FILE, {}) or {}

    plan_items = []
    for src in items:
        it = dict(src)
        rules_mod.plan_one(it)
        # 手动调整优先于规则
        g = it.get('guid')
        if g and g in overrides:
            it['plan_path'] = overrides[g]
            it['origin'] = 'override'
        plan_items.append(it)

    by_guid = {it['guid']: it for it in plan_items if it.get('guid')}

    # 回填到原树（左栏悬浮时要立刻知道「这条会去哪儿」）
    tree = scan.get('tree') or []

    def backfill(nodes):
        for n in nodes:
            if n.get('type') == 'url':
                p = by_guid.get(n.get('guid'))
                if p:
                    n['plan_path'] = p['plan_path']
                    n['origin'] = p['origin']
            else:
                backfill(n.get('children') or [])

    backfill(tree)

    plan_tree = _build_plan_tree(plan_items, by_guid)
    summary = rules_mod.summarize(plan_items)

    out = {
        'ok': True,
        'source': scan.get('source'),
        'scanned_at': scan.get('scanned_at'),
        'tree': tree,
        'stats': scan.get('stats'),
        'plan_tree': plan_tree,
        'plan_items': plan_items,
        'summary': summary,
        'override_count': len(overrides),
        'frozen': rules_mod.FROZEN,
        'analyzed_at': __import__('time').strftime('%Y-%m-%d %H:%M:%S'),
    }
    write_json(PLAN_FILE, out)
    return out


def state_brief():
    """轻量状态：桌面卡片和首屏用，不返回全量数据。"""
    scan = load_scan() or {}
    plan = read_json(PLAN_FILE, {}) or {}
    files = chrome_mod.find_bookmarks_files()
    cur = chrome_mod.pick_bookmarks_file()
    summary = plan.get('summary') or {}
    running = chrome_mod.chrome_running()
    # Chrome 运行时 Bookmarks 会被频繁写（切换标签都可能触发），
    # 这时 mtime 变化不代表用户新增了书签，不提示「建议重扫」。
    stale = False
    if scan and cur and not running:
        stale = scan.get('source', {}).get('mtime') != cur['mtime']
    return {
        'ok': True,
        'chrome_path': cur['path'] if cur else None,
        'chrome_mtime': cur['mtime'] if cur else None,
        'chrome_size': cur['size'] if cur else None,
        'profile': cur['profile'] if cur else None,
        'profiles': files,
        'scanned_at': scan.get('scanned_at'),
        'analyzed_at': plan.get('analyzed_at'),
        'total': (scan.get('stats') or {}).get('total', 0),
        'tops': summary.get('tops', []),
        'origin': summary.get('origin', {}),
        'override_count': plan.get('override_count', 0),
        'chrome_running': running,
        'stale': stale,
    }


# ------------------------------------------------------------------
# HTTP
# ------------------------------------------------------------------
ROUTES = {}


def route(path):
    def deco(fn):
        ROUTES[path] = fn
        return fn
    return deco


@route('/api/health')
def api_health(h, q):
    return {'ok': True, 'app': 'bookmarks', 'port': PORT}


@route('/api/state')
def api_state(h, q):
    return state_brief()


@route('/api/scan')
def api_scan(h, q):
    body = h.read_body()
    profile = body.get('profile') or q.get('profile', [None])[0]
    res = do_scan(profile=profile)
    if not res.get('ok'):
        return res
    # 扫描完顺手分析一次，用户点一下就能看到结果
    return do_analyze(rescan=False)


@route('/api/analyze')
def api_analyze(h, q):
    body = h.read_body()
    return do_analyze(rescan=bool(body.get('rescan')),
                      profile=body.get('profile'))


@route('/api/plan')
def api_plan(h, q):
    plan = read_json(PLAN_FILE)
    if not plan:
        return {'ok': False, 'error': '还没有分析结果，先点「扫描并整理」'}
    return plan


@route('/api/override')
def api_override(h, q):
    body = h.read_body()
    guid = (body.get('guid') or '').strip()
    path = (body.get('path') or '').strip().strip('/')
    if not guid:
        return {'ok': False, 'error': '缺少 guid'}
    ov = read_json(OVERRIDE_FILE, {}) or {}
    if path:
        ov[guid] = path
    else:
        ov.pop(guid, None)
    write_json(OVERRIDE_FILE, ov)
    return {'ok': True, 'guid': guid, 'path': path, 'count': len(ov)}


@route('/api/reset-overrides')
def api_reset_overrides(h, q):
    write_json(OVERRIDE_FILE, {})
    return {'ok': True, 'count': 0}


@route('/api/apply')
def api_apply(h, q):
    body = h.read_body()
    if not body.get('confirm'):
        return {'ok': False, 'error': '缺少确认标记'}
    plan = read_json(PLAN_FILE)
    if not plan:
        return {'ok': False, 'error': '还没有分析结果'}
    src = (plan.get('source') or {}).get('path')
    if not src or not os.path.isfile(src):
        return {'ok': False, 'error': '找不到源 Bookmarks 文件'}
    items = [{'guid': it['guid'], 'plan_path': it['plan_path'],
              'name': it['name']} for it in plan.get('plan_items') or []]
    res = chrome_mod.apply_plan(items, src, BACKUP_DIR)
    return res


def _norm_rel(p):
    """old_path 形如 /书签栏/01 日常常用/搜索与门户 —— 去掉 root 名和首尾斜杠，
    才能跟 plan_path（无 root 前缀）比较。"""
    p = (p or '').strip('/')
    for root in ('书签栏/', '其他书签/', '移动设备书签/'):
        if p.startswith(root):
            return p[len(root):]
    return p


@route('/api/apply-one')
def api_apply_one(h, q):
    """把选中那一条的归位结果**单独**写回 Chrome，其余条目一律不动。

    安全性与整体写回一致：Chrome 必须已退出、写前自动备份、写后删 checksum。
    写完立刻重扫 + 重算，前端拿到的 old_path 已更新，该行自然不再显示「待上线」。
    """
    body = h.read_body()
    guid = (body.get('guid') or '').strip()
    if not guid:
        return {'ok': False, 'error': '缺少 guid'}
    plan = read_json(PLAN_FILE)
    if not plan:
        return {'ok': False, 'error': '还没有分析结果'}
    src = (plan.get('source') or {}).get('path')
    if not src or not os.path.isfile(src):
        return {'ok': False, 'error': '找不到源 Bookmarks 文件'}
    it = next((x for x in plan.get('plan_items') or [] if x.get('guid') == guid), None)
    if not it:
        return {'ok': False, 'error': '方案里没有这条书签，请重新扫描整理'}

    dst = (it.get('plan_path') or '').strip('/')
    if _norm_rel(it.get('old_path')) == dst:
        return {'ok': False, 'in_place': True, 'error': '这条已经在目标位置，不用上线'}

    res = chrome_mod.apply_plan(
        [{'guid': guid, 'plan_path': dst, 'name': it.get('name')}], src, BACKUP_DIR)
    if not res.get('ok'):
        return res
    if not res.get('moved'):
        # apply_plan 判定「原地不动」：多半是文件刚被 Chrome 自己动过
        return {'ok': False, 'in_place': True, 'error': '没有发生移动（可能已在目标位置）'}

    res['plan'] = do_analyze(rescan=True)
    return res


@route('/api/export')
def api_export(h, q):
    plan = read_json(PLAN_FILE)
    if not plan:
        return {'ok': False, 'error': '还没有分析结果'}
    return {
        'version': 1,
        'exportedAt': plan.get('analyzed_at'),
        'source': plan.get('source'),
        'items': [{'guid': it['guid'], 'name': it['name'], 'url': it['url'],
                   'folder': it['plan_path'], 'origin': it.get('origin')}
                  for it in plan.get('plan_items') or []],
    }


@route('/api/backups')
def api_backups(h, q):
    ensure_dirs()
    rows = []
    for name in sorted(os.listdir(BACKUP_DIR), reverse=True):
        f = os.path.join(BACKUP_DIR, name)
        if os.path.isfile(f):
            st = os.stat(f)
            rows.append({'name': name, 'size': st.st_size,
                         'mtime': __import__('time').strftime(
                             '%Y-%m-%d %H:%M:%S', __import__('time').localtime(st.st_mtime))})
    return {'ok': True, 'backups': rows[:50]}


class Handler(SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'WorkBenchBookmarks/1.0'

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=APP_FRONTEND, **kw)

    # ---- 基础设施 ----
    def log_message(self, fmt, *args):
        sys.stderr.write("[bookmarks] %s - %s\n" % (self.address_string(), fmt % args))

    def read_body(self):
        """返回本次请求已解析的 JSON body（由 _dispatch 统一读好）。"""
        return getattr(self, '_body', {})

    def _read_raw_body(self):
        """把请求体一次性读干净。

        HTTP/1.1 是 keep-alive：请求体不读完，残留字节会被当成下一个请求的
        请求行（实测表现为下一请求变成 "{}POST /api/analyze" 并返回 501）。
        所以无论接口用不用 body，都必须在这里吃掉。
        """
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode('utf-8'))
        except Exception:
            return {}

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        q = parse_qs(parsed.query)

        # 先吃掉请求体，理由见 _read_raw_body 的注释
        self._body = self._read_raw_body()

        if path.startswith('/api/'):
            fn = ROUTES.get(path)
            if not fn:
                return self._send({'ok': False, 'error': '未知接口 %s' % path}, 404)
            try:
                res = fn(self, q)
            except Exception as e:
                tb = traceback.format_exc()
                sys.stderr.write(tb)
                return self._send({'ok': False, 'error': str(e), 'trace': tb}, 500)
            return self._send(res)

        # 静态文件
        if path == '/':
            path = '/index.html'
        # 防止路径穿越
        target = os.path.abspath(os.path.join(APP_FRONTEND, path.lstrip('/')))
        if not target.startswith(APP_FRONTEND):
            return self._send({'ok': False, 'error': 'forbidden'}, 403)
        if not os.path.isfile(target):
            return self._send({'ok': False, 'error': 'not found'}, 404)

        ctype = {
            '.html': 'text/html; charset=utf-8',
            '.js': 'application/javascript; charset=utf-8',
            '.css': 'text/css; charset=utf-8',
            '.json': 'application/json; charset=utf-8',
            '.svg': 'image/svg+xml',
            '.png': 'image/png',
            '.ico': 'image/x-icon',
        }.get(os.path.splitext(target)[1].lower(), 'application/octet-stream')

        with open(target, 'rb') as f:
            data = f.read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()


def main():
    ensure_dirs()
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    sys.stderr.write('[bookmarks] serving %s on http://127.0.0.1:%d\n'
                     % (APP_FRONTEND, PORT))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
