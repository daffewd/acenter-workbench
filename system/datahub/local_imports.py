# -*- coding: utf-8 -*-
"""本地 CSV 多源接入（健康 / 银行流水）。

用户把导出的 CSV 丢进固定目录，这里只读文件、归一化并聚合，**不回写任何业务库**：

- 健康：`data/imports/health/**/*.csv`
  支持 Apple 健康导出（`HKQuantityTypeIdentifier` 表头）、华为/小米/通用中文
  宽表（日期 + 体重/步数/睡眠/心率…）与长表（日期 + 类型 + 数值）；
- 银行：`data/imports/bank/**/*.csv`
  支持支付宝、微信支付、常见银行（交易时间/金额/收支/对方/摘要/余额）与
  英文通用账单；带 `收/支` 或借贷标志或独立收入/支出列时按方向判定。

隐私与边界：
- 只保留金额、日期、分类、脱敏后的对方/摘要，不保存卡号账号；
- 单文件上限 200MB、单次最多解析 20 万行，超出截断并在 `skipped` 说明；
- 解析结果按（路径, mtime, 大小）缓存在内存，文件不变不重复解析。
"""
import csv
import io
import os
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
MAX_FILES = 24
MAX_ROWS = 200000
MAX_FILE_MB = 200
CACHE_LIMIT = 48
LOCK = threading.Lock()
GRID_CACHE = {}


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def _norm(s):
    """表头/类型名归一化：小写、去空白、全角括号转半角。"""
    s = str(s or "").strip().lower()
    s = s.replace("（", "(").replace("）", ")").replace("：", ":")
    return re.sub(r"\s+", "", s)


def _base(s):
    """去掉末尾单位括号：'体重(kg)' → '体重'。"""
    return re.sub(r"\([^()]*\)$", "", str(s or ""))


def _num(v):
    s = str(v or "").strip()
    if not s or s in ("-", "—", "/", "nan"):
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-")
    s = re.sub(r"[^\d.]", "", s)
    if not s:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x


def _date_only(v):
    s = str(v or "").strip()
    if not s:
        return None
    s = s.replace("年", "-").replace("月", "-").replace("日", "")
    m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{4})(\d{2})(\d{2})", s)
    if m:
        return "%s-%s-%s" % (m.group(1), m.group(2), m.group(3))
    try:
        return datetime.fromisoformat(s.replace("/", "-")[:19]).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _find_files(root, sub):
    base = os.path.join(root or "", "data", "imports", sub)
    out = []
    if not os.path.isdir(base):
        return out
    for dirpath, dirnames, filenames in os.walk(base):
        depth = dirpath[len(base):].count(os.sep)
        if depth >= 2:
            dirnames[:] = []
        for name in filenames:
            low = name.lower()
            if not low.endswith((".csv", ".txt")) or low.startswith(("~$", "_")):
                continue
            path = os.path.join(dirpath, name)
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                out.append(path)
    return sorted(out)[:MAX_FILES]


def _load_grid(path):
    """读 CSV 成二维表：自动编码（UTF-8 / GB18030）与分隔符，前置说明行原样保留。"""
    size = os.path.getsize(path)
    if size > MAX_FILE_MB * 1048576:
        raise ValueError("文件超过 %d MB，已跳过" % MAX_FILE_MB)
    with open(path, "rb") as f:
        raw = f.read()
    text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", "ignore")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    first = next((ln for ln in text.split("\n")[:5] if ln.strip()), "")
    delim = ","
    if first:
        for d in (",", "\t", ";"):
            if first.count(d) > first.count(delim):
                delim = d
    rows = []
    truncated = False
    for row in csv.reader(io.StringIO(text), delimiter=delim):
        if not row or not any(c.strip() for c in row):
            continue
        rows.append([c.strip() for c in row])
        if len(rows) >= MAX_ROWS:
            truncated = True
            break
    return {"rows": rows, "truncated": truncated}


def _grid(path):
    """带缓存的读取：文件 mtime/大小不变就直接复用上次解析结果。"""
    try:
        st = os.stat(path)
    except OSError as exc:
        return {"rows": [], "truncated": False, "error": str(exc)[:120]}
    sig = (st.st_mtime_ns, st.st_size)
    with LOCK:
        hit = GRID_CACHE.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        data = _load_grid(path)
    except Exception as exc:                                   # noqa: BLE001
        data = {"rows": [], "truncated": False, "error": str(exc)[:160]}
    with LOCK:
        if len(GRID_CACHE) >= CACHE_LIMIT:
            GRID_CACHE.clear()
        GRID_CACHE[path] = (sig, data)
    return data


# ──────────────────────────────────────────────────────────────────────────
# 健康
# ──────────────────────────────────────────────────────────────────────────
HEALTH_META = {
    "weight": {"label": "体重", "unit": "kg"},
    "steps": {"label": "步数", "unit": "步"},
    "sleep": {"label": "睡眠", "unit": "小时"},
    "heart": {"label": "心率", "unit": "bpm"},
    "bp_sys": {"label": "收缩压", "unit": "mmHg"},
    "bp_dia": {"label": "舒张压", "unit": "mmHg"},
    "water": {"label": "饮水", "unit": "ml"},
    "exercise": {"label": "运动", "unit": "分钟"},
    "calories": {"label": "饮食热量", "unit": "kcal"},
    "mood": {"label": "心情", "unit": "分"},
}
HEALTH_AGG = {"steps": "sum", "sleep": "sum", "water": "sum", "exercise": "sum",
              "calories": "sum", "heart": "avg", "bp_sys": "avg", "bp_dia": "avg",
              "mood": "avg", "weight": "last"}
HEALTH_DAILY = ("weight", "steps", "sleep", "heart")

_HEALTH_ALIAS = {}
for _canon, _names in {
    "weight": ["体重", "weight", "体重(kg)", "体重(斤)", "bodyweight", "bodymass"],
    "steps": ["步数", "steps", "步数(步)", "stepcount", "走路", "步行"],
    "sleep": ["睡眠", "睡眠时长", "睡眠时间", "sleep", "sleepduration"],
    "heart": ["心率", "静息心率", "heart", "heartrate", "restingheartrate", "脉搏"],
    "bp_sys": ["高压", "收缩压", "血压高压", "sbp", "systolic", "systolicpressure"],
    "bp_dia": ["低压", "舒张压", "血压低压", "dbp", "diastolic", "diastolicpressure"],
    "water": ["饮水", "喝水量", "water", "饮水量"],
    "exercise": ["运动", "运动时长", "锻炼", "锻炼时长", "exercise", "exerciseminutes"],
    "calories": ["饮食", "热量", "摄入热量", "calories", "dietaryenergy"],
    "mood": ["心情", "情绪", "mood"],
}.items():
    for _name in _names:
        _HEALTH_ALIAS[_norm(_name)] = ("metric", _canon)
for _name in ("日期", "时间", "记录日期", "记录时间", "测量日期", "测量时间",
              "date", "day", "日期时间", "发生时间"):
    _HEALTH_ALIAS[_norm(_name)] = ("date", None)
for _name in ("类型", "指标", "项目", "type", "metric", "指标类型"):
    _HEALTH_ALIAS[_norm(_name)] = ("type", None)
for _name in ("数值", "值", "value", "data", "结果"):
    _HEALTH_ALIAS[_norm(_name)] = ("value", None)
for _name in ("单位", "unit", "units"):
    _HEALTH_ALIAS[_norm(_name)] = ("unit", None)
for _name in ("备注", "说明", "note", "remark", "memo"):
    _HEALTH_ALIAS[_norm(_name)] = ("note", None)

_APPLE_TYPES = {
    "hkquantitytypeidentifierbodymass": "weight",
    "hkquantitytypeidentifierstepcount": "steps",
    "hkquantitytypeidentifierheartrate": "heart",
    "hkquantitytypeidentifierrestingheartrate": "heart",
    "hkquantitytypeidentifierwalkingheartrateaverage": "heart",
    "hkquantitytypeidentifierbloodpressuresystolic": "bp_sys",
    "hkquantitytypeidentifierbloodpressurediastolic": "bp_dia",
    "hkquantitytypeidentifierdietarywater": "water",
    "hkquantitytypeidentifierappleexercisetime": "exercise",
    "hkcategorytypeidentifierappleexer": "exercise",
    "hkcategorytypeidentifiersleepanalysis": "sleep",
}


def _health_field(cell):
    n = _norm(cell)
    hit = _HEALTH_ALIAS.get(n)
    if hit:
        return hit
    hit = _HEALTH_ALIAS.get(_norm(_base(cell)))
    return hit


def _scale_value(canon, header_text, value, unit_text=""):
    """把不同单位的数据统一到 canonical 单位（kg / 步 / 小时 / bpm / ml / 分钟）。"""
    if value is None:
        return None
    u = (_norm(header_text) + "|" + _norm(unit_text)) if header_text else _norm(unit_text)
    if canon == "weight":
        if "斤" in u:
            value *= 0.5
        elif "lb" in u or "磅" in u:
            value *= 0.45359237
    elif canon == "sleep":
        if "分钟" in u or "min" in u:
            value /= 60.0
        elif "秒" in u and "sec" in u:
            value /= 3600.0
    elif canon == "water":
        if "升" in u or "(l)" in u:
            value *= 1000
    elif canon == "exercise":
        if "小时" in u or "hour" in u:
            value *= 60
    return value


def _plausible(canon, value):
    if value is None:
        return False
    ranges = {"weight": (20, 300), "steps": (0, 80000), "sleep": (0, 24),
              "heart": (20, 220), "bp_sys": (50, 300), "bp_dia": (30, 200),
              "water": (0, 20000), "exercise": (0, 1440),
              "calories": (0, 10000), "mood": (0, 10)}
    lo, hi = ranges.get(canon, (-1e9, 1e9))
    return lo <= value <= hi


def _parse_apple(rows, src):
    head = [_norm(c) for c in rows[0]]
    def idx(*names):
        for n in names:
            if n in head:
                return head.index(n)
        return None
    i_type = idx("type")
    i_value = idx("value")
    i_unit = idx("unit")
    i_start = idx("startdate", "start")
    i_end = idx("enddate", "end")
    if i_type is None or i_value is None:
        return []
    out = []
    for row in rows[1:]:
        if len(row) <= max(i_type, i_value):
            continue
        raw_type = _norm(row[i_type])
        canon = _APPLE_TYPES.get(raw_type)
        if not canon:
            continue
        date = _date_only(row[i_end] if i_end is not None and i_end < len(row)
                          else row[i_start] if i_start is not None and i_start < len(row)
                          else "")
        if not date:
            continue
        if canon == "sleep":
            # 睡眠是类别数据：只统计真正睡着的时间段（InBed/清醒不算）
            flag = _norm(row[i_value])
            if "asleep" not in flag:
                continue
            if i_start is None or i_end is None:
                continue
            try:
                a = datetime.fromisoformat(row[i_start].replace("/", "-")[:19])
                b = datetime.fromisoformat(row[i_end].replace("/", "-")[:19])
                hours = max(0.0, (b - a).total_seconds() / 3600.0)
            except ValueError:
                continue
            if _plausible("sleep", hours):
                out.append((_date_only(row[i_start]), "sleep", round(hours, 2), src))
            continue
        value = _num(row[i_value])
        value = _scale_value(canon, "", value,
                             row[i_unit] if i_unit is not None and i_unit < len(row) else "")
        if _plausible(canon, value):
            out.append((date, canon, value, src))
    return out


def _parse_health_grid(rows, src):
    best_idx, best_score = 0, 0
    for i, row in enumerate(rows[:10]):
        score = sum(1 for c in row if _health_field(c))
        if score > best_score:
            best_idx, best_score = i, score
    if best_score == 0:
        return []
    head = rows[best_idx]
    fields = [_health_field(c) for c in head]
    date_col = next((i for i, f in enumerate(fields) if f and f[0] == "date"), None)
    type_col = next((i for i, f in enumerate(fields) if f and f[0] == "type"), None)
    value_col = next((i for i, f in enumerate(fields) if f and f[0] == "value"), None)
    metric_cols = [(i, f[1]) for i, f in enumerate(fields)
                   if f and f[0] == "metric" and f[1]]
    unit_col = next((i for i, f in enumerate(fields) if f and f[0] == "unit"), None)
    if date_col is None:
        return []
    out = []
    # 长表：日期 + 类型 + 数值
    if type_col is not None and value_col is not None and not metric_cols:
        for row in rows[best_idx + 1:]:
            if max(type_col, value_col) >= len(row) or date_col >= len(row):
                continue
            date = _date_only(row[date_col])
            canon = _HEALTH_ALIAS.get(_norm(_base(row[type_col])))
            canon = canon[1] if canon and canon[0] == "metric" else None
            if not date or not canon:
                continue
            value = _scale_value(canon, "",
                                 _num(row[value_col]),
                                 row[unit_col] if unit_col is not None and unit_col < len(row) else "")
            if _plausible(canon, value):
                out.append((date, canon, value, src))
        return out
    # 宽表：一行一天多指标
    for row in rows[best_idx + 1:]:
        if date_col >= len(row):
            continue
        date = _date_only(row[date_col])
        if not date:
            continue
        for col, canon in metric_cols:
            if col >= len(row):
                continue
            value = _scale_value(canon, head[col], _num(row[col]),
                                 row[unit_col] if unit_col is not None and unit_col < len(row) else "")
            if _plausible(canon, value):
                out.append((date, canon, value, src))
    return out


def _parse_health_file(path):
    data = _grid(path)
    rows = data.get("rows") or []
    if not rows:
        return [], data
    first = [_norm(c) for c in rows[0]]
    # Apple 健康的标识符在数据行（第 1 列），不在表头；用前几行 + startDate/endDate 判定
    is_apple = ("startdate" in first and "enddate" in first) or any(
        c.startswith("hkquantitytypeidentifier") or c.startswith("hkcategorytypeidentifier")
        for row in rows[1:4] for c in row if c
    )
    if is_apple:
        return _parse_apple(rows, "apple"), data
    return _parse_health_grid(rows, "csv:" + os.path.basename(path)), data


def health_summary(days, root):
    days = max(7, min(int(days or 30), 365))
    files = _find_files(root, "health")
    if not files:
        return {"data": {"days": days, "files": [], "count": 0, "types": [],
                         "daily": {}, "sources": [], "skipped": []},
                "missing": ["health_csv"], "as_of": now_iso(),
                "source": "imports:health"}
    records = []
    skipped = []
    for path in files:
        try:
            rows, data = _parse_health_file(path)
            records.extend(rows)
            if data.get("truncated"):
                skipped.append({"file": os.path.basename(path),
                                "reason": "行数超过 %d，已截断" % MAX_ROWS})
            if data.get("error"):
                skipped.append({"file": os.path.basename(path),
                                "reason": data["error"]})
            elif not rows:
                skipped.append({"file": os.path.basename(path),
                                "reason": "未识别出健康数据（需日期 + 指标列）"})
        except Exception as exc:                               # noqa: BLE001
            skipped.append({"file": os.path.basename(path),
                            "reason": str(exc)[:120]})
    start = (datetime.now(TZ) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    rows = [r for r in records if r[0] >= start]
    if not rows:
        return {"data": {"days": days, "files": [os.path.basename(p) for p in files],
                         "count": 0, "types": [], "daily": {}, "sources": [],
                         "skipped": skipped},
                "missing": ["health_records"], "as_of": now_iso(),
                "source": "imports:health"}

    by_type = defaultdict(list)
    for date, canon, value, src in rows:
        by_type[canon].append((date, value, src))
    types = []
    daily = {}
    for canon in HEALTH_META:
        vals = by_type.get(canon)
        if not vals:
            continue
        # 同一天可能同时导入 Apple / 华为 / 小米，按「记录最多的来源」为主，
        # 避免多设备数据叠加导致步数、睡眠翻倍
        counts = defaultdict(int)
        for _d, _v, src in vals:
            counts[src] += 1
        primary = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        vals = [(d, v) for d, v, src in vals if src == primary]
        mode = HEALTH_AGG.get(canon, "last")
        day_vals = defaultdict(list)
        for date, value in vals:
            day_vals[date].append(value)
        if mode == "sum":
            agg = {d: sum(v) for d, v in day_vals.items()}
        elif mode == "avg":
            agg = {d: sum(v) / len(v) for d, v in day_vals.items()}
        else:
            agg = {d: v[-1] for d, v in day_vals.items()}
        series = sorted(agg.items())[-min(days, 120):]
        latest_date, latest = series[-1]
        plain = list(agg.values())
        types.append({
            "type": canon, "label": HEALTH_META[canon]["label"],
            "unit": HEALTH_META[canon]["unit"],
            "latest": round(latest, 2), "latest_date": latest_date,
            "avg": round(sum(plain) / len(plain), 2), "count": len(plain),
            "min": round(min(plain), 2), "max": round(max(plain), 2),
            "source": primary,
        })
        if canon in HEALTH_DAILY:
            daily[canon] = [{"date": d, "value": round(v, 2)} for d, v in series]
    last_date = max(r[0] for r in rows)
    return {"data": {"days": days, "files": [os.path.basename(p) for p in files],
                     "count": len(rows), "types": types, "daily": daily,
                     "sources": sorted({r[3] for r in rows}),
                     "last_date": last_date, "skipped": skipped},
            "missing": [], "as_of": last_date + "T00:00:00+08:00",
            "source": "imports:health"}


# ──────────────────────────────────────────────────────────────────────────
# 银行流水
# ──────────────────────────────────────────────────────────────────────────
_BANK_FIELDS = {}
for _field, _names in {
    "date": ["交易时间", "交易日期", "日期", "时间", "记账日期", "发生日期",
             "date", "time", "transactiondate", "timestamp"],
    "amount": ["金额", "交易金额", "发生额", "收支金额", "本次金额", "amount",
               "金额(元)", "交易金额(元)"],
    "income": ["收入", "收入金额", "贷方金额", "存入金额", "credit", "收入(元)"],
    "expense": ["支出", "支出金额", "借方金额", "支取金额", "debit", "支出(元)"],
    "direction": ["收/支", "收支", "收支类型", "借贷标志", "借贷"],
    "counterparty": ["交易对方", "对方户名", "对方名称", "商户名称", "商户",
                     "收款方", "付款方", "counterparty", "merchant", "payee"],
    "note": ["商品说明", "商品名称", "商品", "交易摘要", "摘要", "备注", "用途",
             "说明", "交易备注", "memo", "description", "remark"],
    "category": ["交易分类", "分类", "category"],
    "status": ["交易状态", "当前状态", "状态", "status"],
    "account": ["收/付款方式", "支付方式", "付款方式", "account", "卡号", "账号"],
}.items():
    for _name in _names:
        _BANK_FIELDS[_norm(_name)] = (_field, None)

_CATEGORY_RULES = [
    ("工资", ("工资", "薪资", "薪酬", "奖金", "劳务", "报销", "salary")),
    ("餐饮", ("餐饮", "美团", "饿了么", "外卖", "餐厅", "咖啡", "奶茶", "食品",
              "火锅", "小吃", "麦当劳", "肯德基")),
    ("交通", ("滴滴", "出行", "地铁", "公交", "加油", "停车", "铁路", "高铁",
              "航空", "机票", "打车", "高速", "etc", "油费")),
    ("购物", ("淘宝", "天猫", "京东", "拼多多", "超市", "商城", "购物", "便利店",
              "百货", "商场", "amazon", "mall")),
    ("居住", ("房租", "物业", "水费", "电费", "燃气", "宽带", "取暖", "维修")),
    ("医疗", ("医院", "药店", "医疗", "诊所", "体检", "挂号", "药品")),
    ("教育", ("学费", "培训", "课程", "书店", "考试", "教育")),
    ("理财", ("基金", "股票", "证券", "理财", "利息", "债券", "保险")),
    ("转账", ("转账", "红包", "还款", "信用卡", "提现", "充值", "汇款", "借贷")),
    ("通讯", ("话费", "流量", "通讯", "电信", "移动", "联通")),
    ("娱乐", ("电影", "游戏", "会员", "视频", "音乐", "演出", "旅游", "酒店")),
]


def _bank_field(cell):
    return _BANK_FIELDS.get(_norm(cell)) or _BANK_FIELDS.get(_norm(_base(cell)))


def _mask(text, limit=48):
    s = re.sub(r"\d{12,}", "****", str(text or "").strip())
    s = re.sub(r"\s+", " ", s)
    return s[:limit]


def _classify(text):
    low = str(text or "").lower()
    for cat, words in _CATEGORY_RULES:
        if any(w.lower() in low for w in words):
            return cat
    return "其他"


def _bank_kind(head):
    n = [_norm(c) for c in head]
    if "收/支" in n and "交易对方" in n and ("商品说明" in n or "商品名称" in n):
        return "alipay"
    if "收/支" in n and "交易类型" in n and ("当前状态" in n or "交易状态" in n):
        return "wechat"
    if any("借方" in c or "贷方" in c for c in n):
        return "bank"
    if any("summary" in c or "摘要" in c for c in n):
        return "bank"
    return "csv"


def _parse_bank_file(path):
    data = _grid(path)
    rows = data.get("rows") or []
    if not rows:
        return [], "csv", data
    best_idx, best_score = 0, 0
    for i, row in enumerate(rows[:10]):
        score = sum(1 for c in row if _bank_field(c))
        if score > best_score:
            best_idx, best_score = i, score
    if best_score == 0:
        return [], "csv", data
    head = rows[best_idx]
    kind = _bank_kind(head)
    fields = [_bank_field(c) for c in head]

    def col(name):
        return next((i for i, f in enumerate(fields) if f and f[0] == name), None)

    i_date = col("date")
    i_amount = col("amount")
    i_income = col("income")
    i_expense = col("expense")
    i_dir = col("direction")
    i_cp = col("counterparty")
    i_note = col("note")
    i_cat = col("category")
    i_status = col("status")
    if i_date is None or (i_amount is None and i_income is None and i_expense is None):
        return [], kind, data

    def cell(row, i):
        return row[i] if i is not None and i < len(row) else ""

    out = []
    for row in rows[best_idx + 1:]:
        date = _date_only(cell(row, i_date))
        if not date:
            continue
        status = _norm(cell(row, i_status))
        if any(w in status for w in ("失败", "已关闭", "关闭", "已撤销")):
            continue
        direction = _norm(cell(row, i_dir))
        if "不计" in direction:
            continue
        signed = None
        known_dir = False
        if i_income is not None or i_expense is not None:
            inc = _num(cell(row, i_income)) if i_income is not None else 0.0
            exp = _num(cell(row, i_expense)) if i_expense is not None else 0.0
            if inc or exp:
                signed = abs(inc or 0) - abs(exp or 0)
                known_dir = True
        elif direction:
            amt = abs(_num(cell(row, i_amount)) or 0)
            if "收" in direction or "贷" in direction:
                signed, known_dir = amt, True
            elif "支" in direction or "借" in direction:
                signed, known_dir = -amt, True
            else:
                signed = _num(cell(row, i_amount))   # 中性/其他：金额符号保留，方向未知
        else:
            raw = _num(cell(row, i_amount))
            if raw is None:
                continue
            signed = raw          # 有符号金额以符号为准；正数无方向标记按「未知」处理
        if signed is None or abs(signed) < 0.005:
            continue
        note = _mask(cell(row, i_note))
        cp = _mask(cell(row, i_cp), 32)
        cat_hint = cell(row, i_cat)
        category = _classify((cat_hint + " " + note + " " + cp).strip()) \
            if cat_hint else _classify((note + " " + cp).strip())
        out.append({"date": date, "amount": round(signed, 2),
                    "income": signed > 0, "known_dir": known_dir,
                    "category": category, "counterparty": cp, "note": note,
                    "source": kind})
    return out, kind, data


def bank_summary(days, root):
    days = max(7, min(int(days or 30), 730))
    files = _find_files(root, "bank")
    if not files:
        return {"data": {"days": days, "files": [], "count": 0},
                "missing": ["bank_csv"], "as_of": now_iso(),
                "source": "imports:bank"}
    rows = []
    skipped = []
    for path in files:
        try:
            parsed, _kind, data = _parse_bank_file(path)
            rows.extend(parsed)
            if data.get("truncated"):
                skipped.append({"file": os.path.basename(path),
                                "reason": "行数超过 %d，已截断" % MAX_ROWS})
            if data.get("error"):
                skipped.append({"file": os.path.basename(path),
                                "reason": data["error"]})
            elif not parsed:
                skipped.append({"file": os.path.basename(path),
                                "reason": "未识别出流水（需日期 + 金额列）"})
        except Exception as exc:                               # noqa: BLE001
            skipped.append({"file": os.path.basename(path),
                            "reason": str(exc)[:120]})
    start = (datetime.now(TZ) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    rows = sorted((r for r in rows if r["date"] >= start),
                  key=lambda r: r["date"])
    # 同一段账单可能被重复导出（如银行 + 支付宝各一份），按日期/金额/对方/摘要去重
    unique = {}
    for r in rows:
        key = (r["date"], r["amount"], r["counterparty"], r["note"])
        unique.setdefault(key, r)
    duplicates = len(rows) - len(unique)
    rows = sorted(unique.values(), key=lambda r: r["date"])
    if not rows:
        return {"data": {"days": days, "files": [os.path.basename(p) for p in files],
                         "count": 0, "skipped": skipped},
                "missing": ["bank_records"], "as_of": now_iso(),
                "source": "imports:bank"}

    income = sum(r["amount"] for r in rows if r["known_dir"] and r["amount"] > 0)
    expense = -sum(r["amount"] for r in rows if r["known_dir"] and r["amount"] < 0)
    unknown = [r for r in rows if not r["known_dir"]]
    cats = defaultdict(lambda: {"income": 0.0, "expense": 0.0, "count": 0})
    daily = defaultdict(lambda: {"income": 0.0, "expense": 0.0})
    for r in rows:
        c = cats[r["category"]]
        c["count"] += 1
        if r["known_dir"]:
            day = daily[r["date"]]
            if r["amount"] > 0:
                c["income"] += r["amount"]
                day["income"] += r["amount"]
            else:
                c["expense"] += -r["amount"]
                day["expense"] += -r["amount"]
    by_category = [{"category": k, "income": round(v["income"], 2),
                    "expense": round(v["expense"], 2), "count": v["count"]}
                   for k, v in cats.items()]
    by_category.sort(key=lambda x: -(x["expense"] + x["income"]))
    series = [{"date": d, "income": round(v["income"], 2),
               "expense": round(v["expense"], 2),
               "net": round(v["income"] - v["expense"], 2)}
              for d, v in sorted(daily.items())]
    top_out = sorted((r for r in rows if r["known_dir"] and r["amount"] < 0),
                     key=lambda r: r["amount"])[:8]
    top_in = sorted((r for r in rows if r["known_dir"] and r["amount"] > 0),
                    key=lambda r: -r["amount"])[:8]
    kinds = sorted({r["source"] for r in rows})
    last_date = max(r["date"] for r in rows)
    warnings = []
    if unknown:
        warnings.append("有 %d 笔记录无法判断收支方向（无收/支列且金额为正），未计入收支合计"
                        % len(unknown))
    return {"data": {
        "days": days, "files": [os.path.basename(p) for p in files],
        "sources": kinds, "count": len(rows),
        "duplicates": duplicates,
        "income": round(income, 2), "expense": round(expense, 2),
        "net": round(income - expense, 2),
        "unknown": len(unknown), "warnings": warnings,
        "by_category": by_category[:10],
        "daily": series[-min(days, 120):],
        "top_expenses": [{"date": r["date"], "amount": -r["amount"],
                          "category": r["category"],
                          "counterparty": r["counterparty"], "note": r["note"]}
                         for r in top_out],
        "top_income": [{"date": r["date"], "amount": r["amount"],
                        "category": r["category"],
                        "counterparty": r["counterparty"], "note": r["note"]}
                       for r in top_in],
        "skipped": skipped,
    }, "missing": [], "as_of": last_date + "T00:00:00+08:00",
        "source": "imports:bank"}
