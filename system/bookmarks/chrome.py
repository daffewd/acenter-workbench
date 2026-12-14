# -*- coding: utf-8 -*-
"""Chrome Bookmarks 文件读写。

职责边界
--------
- 只碰 **Chrome 的 Bookmarks JSON 文件**，不碰 SQLite（History/Bookmarks 是两个东西）。
- 读：多 Profile 扫描 → 原样树 + 扁平条目（带 guid）
- 写：按 guid 精确搬迁节点，写前强制备份，写完删掉 checksum 让 Chrome 自己重算

为什么要删 checksum
------------------
Chrome 的 checksum 是对书签树做 MD5 得到的指纹，算法未公开文档化且随版本变动。
手改文件后 checksum 必然对不上，Chrome 会判定「书签文件损坏」并从 Bookmarks.bak 恢复，
等于白改。**删掉 checksum 字段**时 Chrome 视为「没有指纹可校验」，会重算一份，
这是社区通行的做法。另外必须把 date_modified 更新，否则 Chrome 的内存版本可能覆盖回去。

铁律
----
写入前必须确认 Chrome 进程已退出。否则 Chrome 退出时用内存数据整份覆盖文件，改动丢失。
本模块只负责「检查 + 提示」，真正要不要写由调用方（用户）决定。
"""

import json
import os
import shutil
import subprocess
import time

# Chrome 时间戳基准：1601-01-01 到 1970-01-01 的微秒数
_CHROME_EPOCH_OFFSET = 11644473600

ROOT_KEYS = ['bookmark_bar', 'other', 'synced']
ROOT_LABELS = {
    'bookmark_bar': '书签栏',
    'other': '其他书签',
    'synced': '移动设备书签',
}


# ------------------------------------------------------------------
# 定位
# ------------------------------------------------------------------
def chrome_user_data_dir():
    """Chrome User Data 根目录。可用环境变量 CHROME_USER_DATA 覆盖（方便测试）。"""
    env = os.environ.get('CHROME_USER_DATA')
    if env:
        return env
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        local = os.path.expanduser(r'~\AppData\Local')
    return os.path.join(local, 'Google', 'Chrome', 'User Data')


def find_bookmarks_files():
    """扫描所有 Profile 下的 Bookmarks，返回 [{'profile','path','size','mtime'}]。

    Chrome 的 Profile 目录是 'Default' / 'Profile 1' / 'Profile 2' ……
    每个目录下各有一份 Bookmarks。
    """
    base = chrome_user_data_dir()
    out = []
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        if name != 'Default' and not name.startswith('Profile'):
            continue
        f = os.path.join(base, name, 'Bookmarks')
        if os.path.isfile(f):
            st = os.stat(f)
            out.append({
                'profile': name,
                'path': f,
                'size': st.st_size,
                'mtime': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime)),
            })
    return out


def pick_bookmarks_file(profile=None):
    """选一份要操作的 Bookmarks。默认取条目最多的那个 Profile。"""
    files = find_bookmarks_files()
    if not files:
        return None
    if profile:
        for f in files:
            if f['profile'] == profile:
                return f
        return None
    return max(files, key=lambda f: f['size'])


# ------------------------------------------------------------------
# 读
# ------------------------------------------------------------------
def chrome_time_to_year(us):
    """Chrome 微秒时间戳 → 年份。解析不了返回 None。"""
    if not us:
        return None
    try:
        sec = int(us) / 1000000 - _CHROME_EPOCH_OFFSET
        if sec < 0:
            return None
        return time.gmtime(sec).tm_year
    except Exception:
        return None


def _build(node, ancestors, items, empty_out, depth):
    """递归建原树节点，顺带收集扁平条目与空文件夹。

    ancestors 是**不含当前节点**的祖先名称列表，[0] 恒为 root 名（书签栏/其他书签）。
    """
    name = node.get('name') or ''
    ntype = node.get('type')

    if ntype == 'folder':
        path = '/'.join(ancestors + [name])
        tn = {'type': 'folder', 'name': name, 'id': node.get('id'),
              'path': path, 'children': [], 'count': 0}
        kids = node.get('children') or []
        if not kids and depth > 0:
            empty_out.append({'path': path, 'name': name})
        for c in kids:
            tn['children'].append(
                _build(c, ancestors + [name], items, empty_out, depth + 1))
        tn['count'] = (sum(1 for c in tn['children'] if c['type'] == 'url')
                       + sum(c.get('count', 0) for c in tn['children']
                             if c['type'] == 'folder'))
        return tn

    it = {
        'name': name,
        'url': node.get('url') or '',
        'guid': node.get('guid') or '',
        'id': node.get('id'),
        'old_path': '/' + '/'.join(ancestors),
        'year': chrome_time_to_year(node.get('date_added')),
        'date_added': node.get('date_added') or '',
    }
    items.append(it)
    return {'type': 'url', 'name': name, 'url': it['url'],
            'guid': it['guid'], 'year': it['year'], 'old_path': it['old_path']}


def parse(data):
    """解析 Bookmarks JSON → (树, 扁平条目, 诊断)。

    树保留原始层级，供前端「左栏：原来在哪」使用。
    扁平条目每条带 guid + old_path，是后续一切操作的主键。
    """
    roots = data.get('roots') or {}
    tree = []
    items = []
    empty_folders = []

    for key in ROOT_KEYS:
        r = roots.get(key)
        if not r:
            continue
        label = r.get('name') or ROOT_LABELS.get(key, key)

        node = {'type': 'folder', 'name': label, 'path': '/' + label,
                'id': r.get('id'), 'root': key, 'children': [], 'count': 0}
        for c in r.get('children') or []:
            node['children'].append(
                _build(c, [label], items, empty_folders, 1))
        node['count'] = (sum(1 for c in node['children'] if c['type'] == 'url')
                         + sum(c.get('count', 0) for c in node['children']
                               if c['type'] == 'folder'))
        tree.append(node)

    # 重复 URL（完全相同的 url 字符串）
    seen = {}
    dups = []
    for it in items:
        u = it['url']
        if not u:
            continue
        if u in seen:
            dups.append({'url': u, 'guids': [seen[u]['guid'], it['guid']],
                         'names': [seen[u]['name'], it['name']]})
        else:
            seen[u] = it

    # 年份分布
    years = {}
    for it in items:
        y = it['year'] or '未知'
        years[y] = years.get(y, 0) + 1

    stats = {
        'total': len(items),
        'folders': sum(1 for _ in iter_folders(tree)),
        'empty_folders': empty_folders,
        'duplicates': dups,
        'years': dict(sorted(years.items(), key=lambda kv: str(kv[0]))),
    }
    return tree, items, stats


def iter_folders(tree):
    for node in tree:
        yield node
        yield from _iter_folders_in(node)


def _iter_folders_in(node):
    for ch in node.get('children') or []:
        if ch['type'] == 'folder':
            yield ch
            yield from _iter_folders_in(ch)


def scan(profile=None, path=None):
    """完整扫描一次，返回可直接给前端的结果包。"""
    if path:
        info = {'profile': 'custom', 'path': path}
    else:
        info = pick_bookmarks_file(profile)
    if not info:
        return {'ok': False, 'error': '找不到 Chrome Bookmarks 文件',
                'searched': chrome_user_data_dir(),
                'profiles': find_bookmarks_files()}

    try:
        with open(info['path'], 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        return {'ok': False, 'error': '读取失败：%s' % e, 'path': info['path']}

    tree, items, stats = parse(data)
    st = os.stat(info['path'])

    return {
        'ok': True,
        'source': {
            'profile': info['profile'],
            'path': info['path'],
            'size': st.st_size,
            'mtime': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime)),
        },
        'profiles': find_bookmarks_files(),
        'version': data.get('version'),
        'tree': tree,
        'items': items,
        'stats': stats,
        'scanned_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


# ------------------------------------------------------------------
# 写
# ------------------------------------------------------------------
def chrome_running():
    """Chrome 是否在运行。用 tasklist 查，避免引入 psutil。"""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq chrome.exe', '/NH'],
                             capture_output=True, text=True, timeout=10,
                             startupinfo=si, encoding='utf-8', errors='ignore')
        return 'chrome.exe' in (out.stdout or '').lower()
    except Exception:
        return None   # 查不出来，交给调用方决定


def backup(src_path, backup_dir):
    """备份到 backup_dir，返回备份路径。文件名带时间戳，永不覆盖。"""
    os.makedirs(backup_dir, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    dst = os.path.join(backup_dir, 'Bookmarks.%s.json' % stamp)
    shutil.copy2(src_path, dst)
    return dst


def _ensure_folder(parent, name, path_cache, path):
    """在 parent 下确保 name 子文件夹存在，返回该文件夹节点。"""
    for c in parent.get('children') or []:
        if c.get('type') == 'folder' and c.get('name') == name:
            return c
    node = {'children': [], 'date_added': _now_us(), 'date_modified': _now_us(),
            'guid': _new_guid(), 'id': _new_id(), 'name': name, 'type': 'folder'}
    parent.setdefault('children', []).append(node)
    return node


def _now_us():
    return str(int((time.time() + _CHROME_EPOCH_OFFSET) * 1000000))


_guid_counter = [0]


def _new_guid():
    """生成形如 '00000000-0000-4000-8000-000000000001' 的 GUID。

    Chrome 只要求格式合法且唯一，不校验具体内容。
    """
    import random
    _guid_counter[0] += 1
    tail = '%012x' % random.getrandbits(48)
    return '00000000-0000-4000-8000-%s' % tail


def _new_id():
    return str(int(time.time() * 1000))


def apply_plan(items, src_path, backup_dir):
    """把计划写回 Bookmarks 文件。

    items 每条需要：guid + plan_path（形如 '职业规划/新归入'）
    返回 {'ok', 'moved', 'backup', 'skipped': [...]}
    """
    if chrome_running():
        return {'ok': False, 'error': 'Chrome 正在运行，请完全退出后再写入',
                'chrome_running': True}

    try:
        with open(src_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        return {'ok': False, 'error': '读取失败：%s' % e}

    roots = data.get('roots') or {}
    bar = roots.get('bookmark_bar')
    if not bar:
        return {'ok': False, 'error': 'Bookmarks 里没有 bookmark_bar'}

    # guid → (node, 所属 children 列表) 索引
    index = {}
    for key in ROOT_KEYS:
        r = roots.get(key)
        if not r:
            continue
        _index(r, index)

    moved = 0
    skipped = []
    created = []

    for it in items:
        guid = it.get('guid')
        target = (it.get('plan_path') or '').strip('/')
        if not guid:
            skipped.append({'guid': '', 'name': it.get('name'), 'reason': '无 guid'})
            continue
        if guid not in index:
            skipped.append({'guid': guid, 'name': it.get('name'),
                            'reason': '文件里找不到该 guid（可能已删除）'})
            continue

        node, holder = index[guid]
        parts = [p for p in target.split('/') if p]

        # 目标路径为空 → 直接挂到书签栏根
        parent = bar
        for name in parts:
            parent = _ensure_folder(parent, name, None, target)
        dest_children = parent.setdefault('children', [])

        # 已经在目标位置 → 跳过（避免无谓重排 + 减少写风险）
        if holder is dest_children:
            continue
        # 防「把文件夹拖进自己子孙」
        if node.get('type') == 'folder' and _is_ancestor(node, parent):
            skipped.append({'guid': guid, 'name': it.get('name'),
                            'reason': '目标是自己子孙'})
            continue

        try:
            holder.remove(node)
        except ValueError:
            skipped.append({'guid': guid, 'name': it.get('name'),
                            'reason': '从原位置移除失败'})
            continue
        dest_children.append(node)
        moved += 1

    if not moved:
        return {'ok': True, 'moved': 0, 'backup': None,
                'note': '没有需要移动的条目', 'skipped': skipped}

    # 更新根节点的修改时间；删掉 checksum 让 Chrome 重算
    data['date_modified'] = _now_us()
    data.pop('checksum', None)
    bar['date_modified'] = _now_us()

    bak = backup(src_path, backup_dir)

    tmp = src_path + '.wb-tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, src_path)
    except Exception as e:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        return {'ok': False, 'error': '写入失败：%s' % e, 'backup': bak}

    return {'ok': True, 'moved': moved, 'backup': bak, 'skipped': skipped}


def _index(node, out):
    """递归建立 guid → (node, holder) 索引。holder 是 node 所在的那个 children 列表。"""
    kids = node.get('children') or []
    for c in kids:
        g = c.get('guid')
        if g:
            out[g] = (c, kids)
        if c.get('type') == 'folder':
            _index(c, out)


def _is_ancestor(maybe_ancestor, node):
    """maybe_ancestor 是否是 node 的祖先（含自身）。"""
    if maybe_ancestor is node:
        return True
    for c in maybe_ancestor.get('children') or []:
        if c.get('type') == 'folder' and _is_ancestor(c, node):
            return True
    return False
