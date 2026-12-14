# -*- coding: utf-8 -*-
"""
密码生成器 · 后端业务逻辑（移植自 D:/code/<project>\\passwordgenrate.py，加密行为逐字节一致）

- 算法：AES-256-GCM，nonce = b"12345678" 左侧补零到 12 字节，密钥 = UTF-8 后右侧补零/截断到 32 字节
- 输出：base64(密文 || 16 字节 tag)，与原脚本完全一致，历史密文可互通
- 依赖：纯标准库 + 同目录 aes_gcm_pure.py（不依赖 cryptography / flask，任何 Python 3 均可运行）
- 数据：gongzuotai/data/password/password.db（仅保存历史记录，密钥永不下盘）

本模块只提供纯函数，HTTP 层见 server.py。
"""
import os
import re
import sys
import json
import time
import random
import hmac
import sqlite3
import base64
import secrets
import threading
import collections

from aes_gcm_pure import AESGCM

# ------------------------------------------------------------------ 常量
IV = b"12345678"                              # 初始化向量（8 字节，与原脚本一致）
NONCE = IV.ljust(12, b"\x00")[:12]            # GCM 推荐 nonce 长度 12 字节

PLAIN_MAX = 4096                              # 明文长度上限
KEY_MAX = 512                                 # 密钥输入长度上限
CIPHER_MAX = 8192                             # 密文长度上限
DIGITS_MIN, DIGITS_MAX = 4, 12                # 随机码位数范围
COUNT_MAX = 50                                # 单次批量生成上限
HISTORY_LIMIT = 200                           # 历史保留条数

# 密码本：4/6 位数字密码加密留存，查看时必须用手机端显示的二次验证码换取
VAULT_SCENE_MAX = 60                          # 使用场景长度上限
VAULT_TTL = 120                               # 查看验证码有效期（秒）
VAULT_MAX_TRY = 5                             # 单条验证码最多试错次数

# 查看原值前置关卡：公考助手的行测真题，30 分钟内全部答对才放行
EXAM_DURATION = 30 * 60                       # 答题时限（秒）
EXAM_DA_GROUPS = 4                            # 资料分析抽 4 组
EXAM_DA_PER_GROUP = 5                         # 每组 5 题 → 20 题
EXAM_NUM_COUNT = 15                           # 数量关系 15 题
EXAM_GRANT_TTL = 10 * 60                      # 通过后重新取码的有效期（秒）
EXAM_SESSION_MAX = 20                         # 内存里同时保留的考试会话上限

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(BASE_DIR, "data", "password", "password.db")
VAULT_KEY_PATH = os.path.join(BASE_DIR, "data", "password", "vault.key")
GONKAO_BANK_PATH = os.path.join(BASE_DIR, "data", "gongkao", "study", "questions.jsonl")
GONKAO_IMGS_PATH = os.path.join(BASE_DIR, "data", "gongkao", "study", "bank_images.json")

CRYPTO_BACKEND = "pure-python (aes_gcm_pure)"


# ------------------------------------------------------------------ 加解密（与原脚本一致）
def process_key(key_input: str) -> bytes:
    """将用户输入的密钥处理成 32 字节（不足补 \\x00，超出截断）。"""
    return key_input.encode("utf-8").ljust(32, b"\x00")[:32]


def encrypt(plain_text: str, key: bytes) -> str:
    return base64.b64encode(AESGCM(key).encrypt(NONCE, plain_text.encode(), None)).decode()


def decrypt(cipher_text: str, key: bytes) -> str:
    return AESGCM(key).decrypt(NONCE, base64.b64decode(cipher_text), None).decode()


def random_code(digits: int) -> str:
    """生成指定位数的随机数字码（首位非零），用 secrets 保证不可预测。"""
    lo = 10 ** (digits - 1)
    return str(lo + secrets.randbelow(10 ** digits - lo))


# ------------------------------------------------------------------ 密码本密钥
# 与「固定密钥」不同：密码本的 PIN 要在用户不输入主密钥的情况下也能解密查看，
# 所以密钥由后台首次使用时生成并落盘（vault.key，权限 0600），只用于本库加密。
# 每条记录使用独立随机 nonce —— 旧接口的固定 NONCE 复用在这里是不安全的。
_vault_key_cache = None
_vault_key_lock = threading.Lock()


def _vault_key() -> bytes:
    global _vault_key_cache
    with _vault_key_lock:
        if _vault_key_cache:
            return _vault_key_cache
        os.makedirs(os.path.dirname(VAULT_KEY_PATH), exist_ok=True)
        if os.path.exists(VAULT_KEY_PATH):
            with open(VAULT_KEY_PATH, "rb") as f:
                key = f.read()
            if len(key) != 32:
                raise RuntimeError("vault.key 损坏（应为 32 字节）")
        else:
            key = secrets.token_bytes(32)
            fd = os.open(VAULT_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
        _vault_key_cache = key
        return key


def vault_encrypt(plain: str) -> str:
    nonce = secrets.token_bytes(12)
    box = AESGCM(_vault_key()).encrypt(nonce, plain.encode(), None)
    return base64.b64encode(nonce + box).decode()


def vault_decrypt(blob: str) -> str:
    raw = base64.b64decode(blob)
    if len(raw) < 12 + 16:
        raise ValueError("密文过短")
    return AESGCM(_vault_key()).decrypt(raw[:12], raw[12:], None).decode()


# ------------------------------------------------------------------ 数据库
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=4000")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS records (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                kind       TEXT NOT NULL DEFAULT 'encrypt',
                label      TEXT NOT NULL DEFAULT '',
                plain      TEXT NOT NULL DEFAULT '',
                cipher     TEXT NOT NULL DEFAULT '',
                digits     INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_records_id ON records(id DESC)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vault (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                scene      TEXT NOT NULL DEFAULT '',
                digits     INTEGER NOT NULL DEFAULT 4,
                cipher     TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.commit()


init_db()


def add_record(kind, label, plain, cipher, digits=0):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO records (kind, label, plain, cipher, digits) VALUES (?,?,?,?,?)",
            (kind, label[:60], plain, cipher, digits))
        rid = cur.lastrowid
        conn.execute("DELETE FROM records WHERE id <= (SELECT MAX(id) FROM records) - ?",
                     (HISTORY_LIMIT,))
        conn.commit()
    return rid


def list_records(limit=50):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM records ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    return [_row_to_item(r) for r in rows], total


def delete_record(rid):
    with get_db() as conn:
        conn.execute("DELETE FROM records WHERE id = ?", (rid,))
        conn.commit()


def clear_records():
    with get_db() as conn:
        conn.execute("DELETE FROM records")
        conn.commit()


def _row_to_item(r):
    d = dict(r)
    ts = d.get("created_at") or ""
    d["time_label"] = ts[5:16] if len(ts) >= 16 else ts   # MM-DD HH:MM
    d["has_plain"] = bool(d.get("plain"))
    return d


# ------------------------------------------------------------------ 密码本存储
def add_vault(scene, digits, cipher):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO vault (scene, digits, cipher) VALUES (?,?,?)",
            (scene[:VAULT_SCENE_MAX], digits, cipher))
        vid = cur.lastrowid
        conn.commit()
    return vid


def get_vault(vid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM vault WHERE id = ?", (vid,)).fetchone()
    return dict(row) if row else None


def list_vault(limit=200):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM vault ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM vault").fetchone()[0]
    return [_vault_item(r) for r in rows], total


def delete_vault(vid):
    with get_db() as conn:
        conn.execute("DELETE FROM vault WHERE id = ?", (vid,))
        conn.commit()
    with _reveal_lock:
        for rid, r in list(_reveals.items()):
            if r["vault_id"] == vid:
                _reveals.pop(rid, None)


def _vault_item(row):
    d = dict(row)
    d.pop("cipher", None)                    # 密文不出接口
    ts = d.get("created_at") or ""
    d["time_label"] = ts[5:16] if len(ts) >= 16 else ts
    d["masked"] = "*" * int(d.get("digits") or 0)
    return d


# 查看授权队列：只放内存，进程重启即作废（验证码本来就不该长期有效）
_reveals = {}
_reveal_lock = threading.Lock()


def _clean_reveals(now=None):
    now = now or time.time()
    with _reveal_lock:
        for rid, r in list(_reveals.items()):
            if r["expires"] < now or r["tries"] >= VAULT_MAX_TRY:
                _reveals.pop(rid, None)


def _pending_items():
    _clean_reveals()
    now = time.time()
    with _reveal_lock:
        items = [{
            "rid": r["rid"], "vault_id": r["vault_id"], "scene": r["scene"],
            "digits": r["digits"], "masked": r["masked"], "code": r["code"],
            "ttl": max(0, int(r["expires"] - now)),
        } for r in _reveals.values()]
    items.sort(key=lambda x: x["vault_id"], reverse=True)
    return items


# ------------------------------------------------------------------ 行测验证题库
# 直接读公考助手的真题库（data/gongkao/study/questions.jsonl），按 mtime 缓存：
# 题库同步后无需重启本服务，下一次抽题自动生效。
_bank_cache = {"mtime": None, "rows": [], "img_mtime": None, "imgs": {}}
_bank_lock = threading.Lock()


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _fill_stem_images(q, imgs):
    """把题干里光秃秃的 [图片] 换成题库抓取时留下的真实图片地址。"""
    stem = q.get("stem") or ""
    if "[图片]" not in stem:
        return stem
    if q.get("source") == "粉笔真题":
        return stem                               # 粉笔题图片已内联为远程地址，不再套用旧映射
    urls = imgs.get(q.get("id")) or imgs.get(q.get("qid")) or []
    parts = re.split(r"(?<!!)\[图片\]", stem)
    if len(parts) == 1 or not urls:
        return stem
    out = [parts[0]]
    for i, part in enumerate(parts[1:]):
        out.append("![图片](%s)" % urls[i] if i < len(urls) else "[图片]")
        out.append(part)
    return "".join(out)


def _load_bank():
    """加载资料分析 / 数量关系可用真题（带缓存）。"""
    bank_mt = _mtime(GONKAO_BANK_PATH)
    img_mt = _mtime(GONKAO_IMGS_PATH)
    with _bank_lock:
        if (_bank_cache["mtime"] == bank_mt and bank_mt is not None
                and _bank_cache["img_mtime"] == img_mt and _bank_cache["rows"]):
            return _bank_cache["rows"], _bank_cache["imgs"]

        rows = []
        if bank_mt is not None:
            try:
                with open(GONKAO_BANK_PATH, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            q = json.loads(line)
                        except ValueError:
                            continue
                        if not q.get("usable", True):
                            continue
                        if q.get("module") not in ("资料分析", "数量关系"):
                            continue
                        if not q.get("id") or not q.get("answer") or not q.get("options"):
                            continue
                        rows.append(q)
            except OSError:
                rows = []

        imgs = {}
        if img_mt is not None:
            try:
                with open(GONKAO_IMGS_PATH, encoding="utf-8") as f:
                    imgs = json.load(f) or {}
            except (OSError, ValueError):
                imgs = {}

        _bank_cache.update({"mtime": bank_mt, "rows": rows,
                            "img_mtime": img_mt, "imgs": imgs})
        return rows, imgs


def _public_q(q, imgs):
    """发给前端的题目：不带答案与解析，避免直接抓包抄答案。"""
    return {"id": q["id"], "stem": _fill_stem_images(q, imgs),
            "options": q.get("options") or []}


def _da_key(q):
    return (q.get("paper") or "",
            q.get("material_group") or (q.get("material") or "").strip())


def _pick_da_groups(rows, imgs):
    """资料分析：按「同一份材料」分组，抽 4 组、每组 5 题。"""
    grouped = {}
    for q in rows:
        if q.get("module") != "资料分析":
            continue
        material = (q.get("material") or "").strip()
        if not material:
            continue
        grouped.setdefault(_da_key(q), []).append(q)

    pool = [g for g in grouped.values() if len(g) == EXAM_DA_PER_GROUP]
    if len(pool) < EXAM_DA_GROUPS:
        pool = [g for g in grouped.values() if len(g) >= EXAM_DA_PER_GROUP]
    if len(pool) < EXAM_DA_GROUPS:
        return [], "资料分析真题组不足（需要 4 组，每组 5 题）"

    # 最近 50 场用过的材料组不再出现，避免刚做过的题马上又撞上
    with _exam_lock:
        recent = set(_recent_da)
    fresh = [g for g in pool if _da_key(g[0]) not in recent]
    if len(fresh) >= EXAM_DA_GROUPS:
        pool = fresh

    random.shuffle(pool)
    chosen = []
    papers = set()
    materials = set()
    for g in pool:                              # 优先不同试卷 + 不同材料，避免卷面撞题
        paper = _da_key(g[0])[0]
        key = _da_key(g[0])
        if paper in papers or key in materials:
            continue
        chosen.append(g[:EXAM_DA_PER_GROUP])
        papers.add(paper)
        materials.add(key)
        if len(chosen) == EXAM_DA_GROUPS:
            break
    if len(chosen) < EXAM_DA_GROUPS:
        for g in pool:
            key = _da_key(g[0])
            if g in chosen or key in materials:
                continue
            chosen.append(g[:EXAM_DA_PER_GROUP])
            materials.add(key)
            if len(chosen) == EXAM_DA_GROUPS:
                break

    with _exam_lock:
        _recent_da.extend(key for key in (_da_key(g[0]) for g in chosen))

    groups = []
    for idx, g in enumerate(chosen, 1):
        groups.append({
            "id": "da-%d" % idx,
            "paper": g[0].get("paper") or "",
            "region": g[0].get("region") or "",
            "material": g[0].get("material") or "",
            "questions": [_public_q(q, imgs) for q in g],
        })
    return groups, ""

    groups = []
    for idx, g in enumerate(chosen, 1):
        groups.append({
            "id": "da-%d" % idx,
            "paper": g[0].get("paper") or "",
            "region": g[0].get("region") or "",
            "material": g[0].get("material") or "",
            "questions": [_public_q(q, imgs) for q in g],
        })
    return groups, ""


def _build_exam():
    """组一份 30 分钟验证卷：返回 (sections, 答案表 qid->原题, 错误信息)。"""
    rows, imgs = _load_bank()
    if not rows:
        return None, None, "题库为空，请先在公考助手同步行测真题"

    da_groups, err = _pick_da_groups(rows, imgs)
    if err:
        return None, None, err

    num_rows = [q for q in rows if q.get("module") == "数量关系"]
    if len(num_rows) < EXAM_NUM_COUNT:
        return None, None, "数量关系真题不足 15 题"
    random.shuffle(num_rows)
    with _exam_lock:
        recent_num = set(_recent_num)
    fresh_num = [q for q in num_rows
                 if re.sub(r"\s+", "", q.get("stem") or "") not in recent_num]
    if len(fresh_num) >= EXAM_NUM_COUNT:
        num_rows = fresh_num
    num_picked = []
    seen_stems = set()
    for q in num_rows:                          # 同一道题可能被多份网友回忆版重复收录，卷面去重
        stem = re.sub(r"\s+", "", q.get("stem") or "")
        if not stem or stem in seen_stems:
            continue
        seen_stems.add(stem)
        num_picked.append(q)
        if len(num_picked) == EXAM_NUM_COUNT:
            break
    if len(num_picked) < EXAM_NUM_COUNT:
        for q in num_rows:
            if q not in num_picked:
                num_picked.append(q)
            if len(num_picked) == EXAM_NUM_COUNT:
                break
    with _exam_lock:
        _recent_num.extend(re.sub(r"\s+", "", q.get("stem") or "") for q in num_picked)

    # 卷面顺序：4 组资料分析在前、数量关系在后；qmap 以题号顺序保存原题
    ordered = [q["id"] for g in da_groups for q in g["questions"]]
    ordered += [q["id"] for q in num_picked]
    by_id = {q["id"]: q for q in rows}
    qmap = {qid: by_id[qid] for qid in ordered}

    sections = [
        {"title": "资料分析 · 4 组真题（20 题）", "groups": da_groups},
        {"title": "数量关系 · 真题（15 题）", "groups": [{
            "id": "num-1", "paper": "", "region": "",
            "material": "", "questions": [_public_q(q, imgs) for q in num_picked],
        }]},
    ]
    return sections, qmap, ""


# 考试会话与放行凭证都只放内存：服务重启即作废，不落盘
_exams = {}
_grants = {}
_exam_lock = threading.Lock()
# 最近抽过的题目指纹：资料分析按材料组、数量关系按题干，跨卷避免重复
_recent_da = collections.deque(maxlen=200)
_recent_num = collections.deque(maxlen=450)


def _clean_exams(now=None):
    now = now or time.time()
    with _exam_lock:
        for eid, ex in list(_exams.items()):
            if ex["deadline"] < now - 60:
                _exams.pop(eid, None)
        for vid, exp in list(_grants.items()):
            if exp < now:
                _grants.pop(vid, None)


def _create_reveal(vid):
    """为某条密码生成 6 位验证码（同一记录只保留最新一次）。"""
    row = get_vault(vid)
    if not row:
        return None, "该密码记录不存在"
    _clean_reveals()
    now = time.time()
    rid = secrets.token_hex(8)
    code = "%06d" % secrets.randbelow(1000000)
    with _reveal_lock:
        for k, r in list(_reveals.items()):
            if r["vault_id"] == vid:
                _reveals.pop(k, None)
        _reveals[rid] = {
            "rid": rid, "vault_id": vid, "scene": row["scene"],
            "digits": int(row["digits"] or 0), "masked": "*" * int(row["digits"] or 0),
            "code": code, "created": now, "expires": now + VAULT_TTL, "tries": 0,
        }
    return {"rid": rid, "ttl": VAULT_TTL}, None


# ------------------------------------------------------------------ 业务动作
def _fail(msg, status=400):
    return {"ok": False, "error": msg}, status


def _read_key(data):
    key_input = (data.get("key") or "").strip()
    if not key_input:
        return None, "密钥不能为空"
    if len(key_input) > KEY_MAX:
        return None, "密钥过长（最多 %d 字符）" % KEY_MAX
    return key_input, None


def _as_int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def do_info(_data=None):
    return {
        "ok": True,
        "algo": "AES-256-GCM",
        "nonce": base64.b64encode(NONCE).decode(),
        "backend": CRYPTO_BACKEND,
        "limits": {
            "plain_max": PLAIN_MAX,
            "digits": [DIGITS_MIN, DIGITS_MAX],
            "count_max": COUNT_MAX,
            "history_limit": HISTORY_LIMIT,
            "vault_digits": [4, 6],
            "vault_ttl": VAULT_TTL,
        },
    }, 200


def do_generate(data):
    """自动生成随机数字码并用密钥加密（原脚本「选项 1」）。"""
    key_input, e = _read_key(data or {})
    if e:
        return _fail(e)
    digits = _as_int(data.get("digits"), 4, DIGITS_MIN, DIGITS_MAX)
    count = _as_int(data.get("count"), 1, 1, COUNT_MAX)
    label = ((data.get("label") or "").strip())[:60]
    save_plain = bool(data.get("save_plain", True))

    key = process_key(key_input)
    items = []
    try:
        for _ in range(count):
            pin = random_code(digits)
            cipher = encrypt(pin, key)
            add_record("encrypt", label, pin if save_plain else "", cipher, digits)
            items.append({"plain": pin, "cipher": cipher})
    except Exception as ex:
        return _fail("加密失败：%s" % ex, 500)
    return {"ok": True, "items": items, "count": len(items)}, 200


def do_encrypt(data):
    """对自定义明文加密。"""
    data = data or {}
    key_input, e = _read_key(data)
    if e:
        return _fail(e)
    plain = data.get("plain") or ""
    if not plain:
        return _fail("请输入要加密的内容")
    if len(plain) > PLAIN_MAX:
        return _fail("内容过长（最多 %d 字符）" % PLAIN_MAX)

    label = ((data.get("label") or "").strip())[:60]
    save_plain = bool(data.get("save_plain", True))
    try:
        cipher = encrypt(plain, process_key(key_input))
    except Exception as ex:
        return _fail("加密失败：%s" % ex, 500)
    add_record("encrypt", label, plain if save_plain else "", cipher)
    return {"ok": True, "cipher": cipher}, 200


def do_decrypt(data):
    """用密钥解密密文（原脚本「选项 2」）。"""
    data = data or {}
    key_input, e = _read_key(data)
    if e:
        return _fail(e)
    cipher = (data.get("cipher") or "").strip()
    if not cipher:
        return _fail("请输入加密字符串")
    cipher = re.sub(r"\s+", "", cipher)            # 去掉粘贴混入的空白/换行
    if len(cipher) > CIPHER_MAX:
        return _fail("加密字符串过长")

    label = ((data.get("label") or "").strip())[:60]
    try:
        plain = decrypt(cipher, process_key(key_input))
    except Exception:
        # 密钥不一致 / 密文被篡改 / 非本工具产出，统一按失败处理，不泄露细节
        return _fail("解密失败：密钥不一致，或密文已损坏/被篡改", 400)
    add_record("decrypt", label, plain, cipher)
    return {"ok": True, "plain": plain}, 200


def do_history(params=None):
    params = params or {}
    limit = _as_int(params.get("limit"), 50, 1, HISTORY_LIMIT)
    items, total = list_records(limit)
    return {"ok": True, "items": items, "total": total}, 200


# ------------------------------------------------------------------ 密码本动作
def _read_pin(data):
    pin = str((data or {}).get("pin") or "").strip()
    if not pin:
        return None, "请输入数字密码"
    if not re.fullmatch(r"\d{4}|\d{6}", pin):
        return None, "密码只能是 4 位或 6 位数字"
    return pin, None


def do_vault_list(_params=None):
    items, total = list_vault()
    return {"ok": True, "items": items, "total": total}, 200


def do_vault_add(data):
    """录入一条 4/6 位数字密码：用后台密钥加密后落库，只回掩码。"""
    data = data or {}
    scene = (data.get("scene") or "").strip()[:VAULT_SCENE_MAX]
    if not scene:
        return _fail("请填写使用场景")
    pin, e = _read_pin(data)
    if e:
        return _fail(e)
    try:
        cipher = vault_encrypt(pin)
    except Exception as ex:
        return _fail("加密失败：%s" % ex, 500)
    vid = add_vault(scene, len(pin), cipher)
    return {"ok": True, "item": _vault_item(get_vault(vid))}, 200


def do_vault_delete(data):
    data = data or {}
    try:
        vid = int(data.get("id"))
    except (TypeError, ValueError):
        return _fail("无效的记录 ID")
    delete_vault(vid)
    return {"ok": True}, 200


def do_vault_reveal_request(data):
    """通过行测验证后申请查看某条密码：生成 6 位验证码，等手机端展示。"""
    data = data or {}
    try:
        vid = int(data.get("id"))
    except (TypeError, ValueError):
        return _fail("无效的记录 ID")
    _clean_exams()
    now = time.time()
    with _exam_lock:
        exp = _grants.get(vid) or 0
        if exp < now:
            _grants.pop(vid, None)
            return _fail("查看原值需先完成行测验证（20 道资料分析 + 15 道数量关系全部答对）", 403)
    reveal, err = _create_reveal(vid)
    if err:
        return _fail(err, 404)
    return {"ok": True, "rid": reveal["rid"], "ttl": reveal["ttl"]}, 200


def do_vault_pending(_params=None):
    """手机端读取待授权列表（含验证码）。"""
    return {"ok": True, "items": _pending_items()}, 200


def do_vault_reveal(data):
    """校验手机端验证码并解密，验证码一次性使用。"""
    data = data or {}
    rid = (data.get("rid") or "").strip()
    code = (data.get("code") or "").strip()
    if not rid or not re.fullmatch(r"\d{6}", code):
        return _fail("请输入手机上的 6 位验证码")
    _clean_reveals()
    with _reveal_lock:
        r = _reveals.get(rid)
        if not r:
            return _fail("验证码已失效，请重新获取", 410)
        r["tries"] += 1
        if r["tries"] > VAULT_MAX_TRY:
            _reveals.pop(rid, None)
            return _fail("尝试次数过多，请重新获取", 429)
        if not hmac.compare_digest(r["code"], code):
            return _fail("验证码不正确")
        _reveals.pop(rid, None)                  # 一次性：校验通过即作废
    row = get_vault(r["vault_id"])
    if not row:
        return _fail("该密码记录已被删除", 404)
    try:
        plain = vault_decrypt(row["cipher"])
    except Exception:
        return _fail("解密失败，请检查 vault.key 是否被替换", 500)
    with _exam_lock:
        _grants.pop(row["id"], None)             # 验证码已用掉，放行凭证同时作废
    return {"ok": True, "plain": plain, "scene": row["scene"]}, 200


# ------------------------------------------------------------------ 行测验证动作
def do_vault_exam_start(data):
    """开始一份 30 分钟验证卷：4 组资料分析（20 题）+ 15 道数量关系真题。"""
    data = data or {}
    try:
        vid = int(data.get("id"))
    except (TypeError, ValueError):
        return _fail("无效的记录 ID")
    if not get_vault(vid):
        return _fail("该密码记录不存在", 404)

    sections, qmap, err = _build_exam()
    if err:
        return _fail(err, 409)

    now = time.time()
    exam_id = secrets.token_hex(12)
    _clean_exams(now)
    with _exam_lock:
        while len(_exams) >= EXAM_SESSION_MAX:   # 内存兜底，丢掉最早的一份
            _exams.pop(next(iter(_exams)), None)
        _exams[exam_id] = {
            "vault_id": vid, "deadline": now + EXAM_DURATION, "qmap": qmap,
        }
    return {
        "ok": True, "exam_id": exam_id, "duration": EXAM_DURATION,
        "total": len(qmap), "sections": sections,
    }, 200


def _record_exam_answers(qmap, answers):
    """把本次验证卷的作答写进公考助手的答题记录 / 错题本（未作答的题不记）。

    复用 study_engine.submit_answers，判分口径与公考助手刷题完全一致；
    记录失败不影响判卷本身，所以这里吞掉异常只打日志。
    """
    try:
        gongkao_dir = os.path.join(BASE_DIR, "system", "gongkao")
        if gongkao_dir not in sys.path:
            sys.path.insert(0, gongkao_dir)
        import study_engine
        items = [{"id": qid, "choice": answers.get(qid)} for qid in qmap]
        return study_engine.submit_answers(items)
    except Exception as e:
        print("[vault] 验证卷作答写入错题本失败:", e, flush=True)
        return {"ok": False, "recorded": 0, "wrong": 0}


def do_vault_exam_submit(data):
    """判卷：全部答对才发放查看凭证，并直接生成手机端验证码。"""
    data = data or {}
    exam_id = (data.get("exam_id") or "").strip()
    answers = data.get("answers") or {}
    now = time.time()

    with _exam_lock:
        ex = _exams.pop(exam_id, None)
        if ex and ex["deadline"] + 2 < now:      # 允许 2 秒网络抖动
            ex = None
    if not ex:
        return _fail("考试已结束或超时，请重新抽题", 410)

    qmap = ex["qmap"]
    correct = 0
    wrong = []
    for idx, (qid, q) in enumerate(qmap.items(), 1):
        your = str(answers.get(qid) or "").strip().upper()[:1]
        answer = (q.get("answer") or "").upper()[:1]
        if your and your == answer:
            correct += 1
            continue
        wrong.append({
            "qid": qid, "index": idx, "module": q.get("module"),
            "answer": answer, "your": your,
            "stem": _fill_stem_images(q, _bank_cache.get("imgs") or {}),
            "explanation": q.get("explanation") or "",
        })

    total = len(qmap)
    book = _record_exam_answers(qmap, answers)   # 作答落进公考助手错题本
    recorded = book.get("recorded", 0)
    recorded_wrong = book.get("wrong", 0)
    if correct < total:
        return {
            "ok": True, "passed": False, "correct": correct, "total": total,
            "wrong": wrong, "recorded": recorded, "recorded_wrong": recorded_wrong,
            "detail": "答对 %d / %d 题，必须全部答对才能获取验证码" % (correct, total),
        }, 200

    vid = ex["vault_id"]
    with _exam_lock:
        _grants[vid] = time.time() + EXAM_GRANT_TTL
    reveal, err = _create_reveal(vid)
    if err:
        return _fail(err, 404)
    return {
        "ok": True, "passed": True, "correct": correct, "total": total,
        "reveal": reveal, "grant_ttl": EXAM_GRANT_TTL,
        "recorded": recorded, "recorded_wrong": recorded_wrong,
    }, 200
