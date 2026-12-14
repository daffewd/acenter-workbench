# -*- coding: utf-8 -*-
"""营养计算引擎 —— 把「识别出的食物」变成「能看懂、能决策的营养结论」。

三层职责：
1. 成分库检索：菜名/别名 → 每 100 克营养值（data_ref/nutrition_db.json）
2. 数值换算：按克重换算单项与总量，算占每日参考摄入量（DRIs）的百分比
3. 风险研判：按中国居民膳食指南口径给出高盐/高油/高糖/高能量等警示与建议

数据源缺失（null）一律按「未知」处理并计入数据完整度，不按 0 参与累加 ——
把未知当 0 会让高盐高油被静默吞掉，那是本应用最不能犯的错。
"""
import json
import os
import re

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_REF = os.path.join(BASE, "data_ref")
DB_FILE = os.path.join(DATA_REF, "nutrition_db.json")
DRI_FILE = os.path.join(DATA_REF, "dri.json")

NUTRIENTS = ["kcal", "protein_g", "fat_g", "carb_g", "fiber_g", "sugar_g", "sodium_mg"]

NUTRIENT_LABELS = {
    "kcal": "能量",
    "protein_g": "蛋白质",
    "fat_g": "脂肪",
    "carb_g": "碳水化合物",
    "fiber_g": "膳食纤维",
    "sugar_g": "糖",
    "sodium_mg": "钠",
}

NUTRIENT_UNITS = {
    "kcal": "kcal",
    "protein_g": "g",
    "fat_g": "g",
    "carb_g": "g",
    "fiber_g": "g",
    "sugar_g": "g",
    "sodium_mg": "mg",
}

# 风险等级排序用
LEVEL_ORDER = {"high": 3, "mid": 2, "low": 1}

# 常见同义/别名词（库别名之外的补充，匹配时会被拆词再试）
_NOISE = re.compile(r"[（(【\[].*?[)）】\]]")


class NutritionError(RuntimeError):
    pass


# ══════════════════════════════════════════════════════════════════════════════
# 数据加载
# ══════════════════════════════════════════════════════════════════════════════
_DB = None
_DRI = None


def load_db(force=False):
    """加载成分库（进程内缓存）。"""
    global _DB
    if _DB is not None and not force:
        return _DB
    try:
        with open(DB_FILE, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError as exc:
        raise NutritionError("营养成分库缺失：%s" % DB_FILE) from exc
    except Exception as exc:
        raise NutritionError("营养成分库读取失败：%s" % exc) from exc

    foods = raw.get("foods") or []
    items = []
    index = {}
    for food in foods:
        per100 = food.get("per100") or {}
        item = {
            "id": food.get("id") or food.get("name") or "",
            "name": food.get("name") or "",
            "alias": [str(a) for a in (food.get("alias") or [])],
            "category": food.get("category") or "其他",
            "per100": per100,
            "allergens": list(food.get("allergens") or []),
            "cooking": food.get("cooking") or "",
            "tags": list(food.get("tags") or []),
        }
        items.append(item)
        # 建立检索索引：主名 + 别名 → 条目（先注册者优先，后同名的低分条目不覆盖）
        for key in [item["name"]] + item["alias"]:
            key = (key or "").strip().lower()
            if key:
                index.setdefault(key, item)

    _DB = {
        "meta": {k: v for k, v in raw.items() if k != "foods"},
        "foods": foods,
        "items": items,
        "index": index,
    }
    return _DB


def load_dri(force=False):
    """加载每日参考摄入量基准。"""
    global _DRI
    if _DRI is not None and not force:
        return _DRI
    try:
        with open(DRI_FILE, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError as exc:
        raise NutritionError("参考摄入量文件缺失：%s" % DRI_FILE) from exc
    except Exception as exc:
        raise NutritionError("参考摄入量读取失败：%s" % exc) from exc
    _DRI = raw
    return _DRI


def db_meta():
    db = load_db()
    return db.get("meta") or {}


# ══════════════════════════════════════════════════════════════════════════════
# 检索
# ══════════════════════════════════════════════════════════════════════════════
def _norm(text):
    if not text:
        return ""
    text = _NOISE.sub("", str(text))
    text = text.strip().lower()
    return re.sub(r"\s+", "", text)


def _score(cand, q):
    """候选打分：完全相等 > 前缀/包含 > 包含词匹配。"""
    q = _norm(q)
    if not q:
        return 0
    name = _norm(cand["name"])
    if name == q:
        return 100
    if name.startswith(q):
        return 80
    if q.startswith(name) and len(name) >= 2:
        return 70
    if q in name:
        return 60
    for alias in cand["alias"]:
        a = _norm(alias)
        if not a:
            continue
        if a == q:
            return 95
        if a.startswith(q):
            return 78
        if q in a:
            return 58
    return 0


def match(name, threshold=45):
    """按名称找最匹配的库条目，找不到返回 None。"""
    db = load_db()
    index = db["index"]
    q = _norm(name)
    if not q:
        return None
    hit = index.get(q)
    if hit:
        return hit
    best = None
    best_score = 0
    for item in db["items"]:
        s = _score(item, q)
        if s > best_score:
            best, best_score = item, s
    if best and best_score >= threshold:
        return best
    return None


def search(query, limit=12):
    """搜索成分库，供前端「营养查询」页用。"""
    db = load_db()
    q = _norm(query)
    scored = []
    for item in db["items"]:
        s = _score(item, q)
        if q and s == 0:
            # 兜底：任意别名包含查询词
            for alias in item["alias"]:
                if q in _norm(alias):
                    s = 30
                    break
        if s > 0:
            scored.append((s, item))
    scored.sort(key=lambda x: (-x[0], x[1]["name"]))
    return [{"score": s, "food": item} for s, item in scored[:limit]]


# ══════════════════════════════════════════════════════════════════════════════
# 换算
# ══════════════════════════════════════════════════════════════════════════════
def _num(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def scale(per100, grams):
    """每 100 克数值 → 指定克重的实际量。None 原样透出（未知）。"""
    out = {}
    g = max(0.0, float(grams or 0))
    for key in NUTRIENTS:
        base = _num((per100 or {}).get(key))
        out[key] = None if base is None else round(base * g / 100.0, 2)
    return out


def sum_nutrients(items):
    """逐项累加（None 不参与），并给出数据完整度。"""
    totals = {k: 0.0 for k in NUTRIENTS}
    covered = {k: 0 for k in NUTRIENTS}
    count = 0
    for item in items:
        count += 1
        vals = item.get("totals") or item.get("nutrition") or {}
        for key in NUTRIENTS:
            v = _num(vals.get(key))
            if v is None:
                continue
            totals[key] += v
            covered[key] += 1
    out = {}
    for key in NUTRIENTS:
        out[key] = round(totals[key], 2) if covered[key] else None
    completeness = 0.0
    if count:
        completeness = sum(covered[k] for k in NUTRIENTS) / float(count * len(NUTRIENTS))
    return out, round(completeness, 3), covered


def dri_percent(totals, dri=None):
    """总量 → 占每日参考摄入量的百分比。"""
    dri = dri or load_dri()
    out = {}
    mapping = {
        "kcal": "energy_kcal",
        "protein_g": "protein_g",
        "fat_g": "fat_g",
        "carb_g": "carb_g",
        "fiber_g": "fiber_g",
        "sugar_g": "sugar_g",
        "sodium_mg": "sodium_mg",
    }
    for key, dri_key in mapping.items():
        base = _num(dri.get(dri_key))
        val = _num(totals.get(key))
        if base and val is not None:
            out[key] = round(val * 100.0 / base, 1)
        else:
            out[key] = None
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 风险研判
# ══════════════════════════════════════════════════════════════════════════════
def _rule(code, level, title, detail, basis):
    return {"code": code, "level": level, "title": title, "detail": detail, "basis": basis}


def assess(items, totals, dri=None, completeness=1.0):
    """按膳食指南口径产出风险清单与建议。

    阈值全部来自 data_ref/dri.json（可改），这里只定义「什么算风险」。
    """
    dri = dri or load_dri()
    limits = dri.get("limits") or {}
    risks = []
    advice = []

    kcal = _num(totals.get("kcal"))
    fat = _num(totals.get("fat_g"))
    sugar = _num(totals.get("sugar_g"))
    sodium = _num(totals.get("sodium_mg"))
    fiber = _num(totals.get("fiber_g"))
    protein = _num(totals.get("protein_g"))
    energy_dri = _num(dri.get("energy_kcal")) or 2250

    # —— 钠 / 盐
    if sodium is not None:
        pct = sodium * 100.0 / (dri.get("sodium_mg") or 2000)
        salt_g = sodium / 400.0 * 0.58 * 1000 / 1000  # 钠→盐：×2.5
        salt_g = sodium * 2.5 / 1000.0
        if pct >= 100:
            risks.append(_rule("high_sodium", "high", "钠严重超标",
                                "这一餐钠约 %d mg（约 %.1f g 盐），已达全天建议上限（%d mg）的 %.0f%%。"
                                % (round(sodium), salt_g, dri.get("sodium_mg") or 2000, pct),
                                "《中国居民膳食指南(2022)》建议每人每日食盐不超过 5g"))
        elif pct >= 50:
            risks.append(_rule("mid_sodium", "mid", "钠偏高",
                                "这一餐钠约 %d mg（约 %.1f g 盐），占全天建议上限的 %.0f%%。"
                                % (round(sodium), salt_g, pct),
                                "《中国居民膳食指南(2022)》建议每人每日食盐不超过 5g"))
        elif pct >= 30:
            risks.append(_rule("low_sodium", "low", "钠略高",
                                "这一餐钠约 %d mg，占全天建议上限的 %.0f%%。"
                                % (round(sodium), pct),
                                "《中国居民膳食指南(2022)》建议每人每日食盐不超过 5g"))
        if pct >= 100:
            advice.append("这一餐盐已经吃满，剩下几餐尽量清淡（少放酱油/蚝油/味精）")
        elif pct >= 50:
            advice.append("这一餐偏咸，接下来的菜建议水煮或清蒸，并多喝水")

    # —— 脂肪 / 油
    if fat is not None:
        fat_pct = fat * 9.0 * 100.0 / energy_dri if kcal is None else fat * 9.0 * 100.0 / kcal
        if fat >= 25:
            risks.append(_rule("high_fat", "high", "脂肪超标",
                                "脂肪约 %.1f g，占全天推荐摄入量（%.0f g）的 %.0f%%。"
                                % (fat, dri.get("fat_g") or 70, fat * 100.0 / (dri.get("fat_g") or 70)),
                                "《中国居民膳食指南(2022)》建议烹调油 25~30g/天"))
        elif fat >= 15:
            risks.append(_rule("mid_fat", "mid", "脂肪偏高",
                                "脂肪约 %.1f g，占全天推荐摄入量的 %.0f%%。"
                                % (fat, fat * 100.0 / (dri.get("fat_g") or 70)),
                                "《中国居民膳食指南(2022)》建议烹调油 25~30g/天"))
        if kcal and fat_pct >= 40:
            risks.append(_rule("fat_ratio", "mid", "供能比中脂肪偏高",
                                "脂肪供能比约 %.0f%%（建议 20%%~30%%）。" % fat_pct,
                                "《中国居民膳食指南(2022)》脂肪供能比 20%~30%"))

    # —— 糖
    if sugar is not None:
        pct = sugar * 100.0 / (dri.get("sugar_g") or 50)
        if sugar >= 25:
            risks.append(_rule("high_sugar", "high", "糖偏高",
                                "糖约 %.1f g，已接近全天建议上限（%.0f g）的 %.0f%%。"
                                % (sugar, dri.get("sugar_g") or 50, pct),
                                "《中国居民膳食指南(2022)》添加糖每天不超过 50g，最好控制在 25g 以内"))
        elif sugar >= 12:
            risks.append(_rule("mid_sugar", "mid", "糖偏多",
                                "糖约 %.1f g，占全天建议上限的 %.0f%%。"
                                % (sugar, dri.get("sugar_g") or 50, pct),
                                "《中国居民膳食指南(2022)》添加糖每天不超过 50g，最好控制在 25g 以内"))
        if sugar >= 25:
            advice.append("糖偏高：这一餐后的饮料、甜点尽量省掉")

    # —— 能量
    if kcal is not None:
        pct = kcal * 100.0 / energy_dri
        if pct >= 45:
            risks.append(_rule("high_energy", "high", "单餐能量过高",
                                "约 %.0f kcal，占全天推荐能量（%.0f kcal）的 %.0f%%。"
                                % (kcal, energy_dri, pct),
                                "一日三餐建议能量分配 3:4:3"))
        elif pct >= 30:
            risks.append(_rule("mid_energy", "mid", "单餐能量偏高",
                                "约 %.0f kcal，占全天推荐能量的 %.0f%%。"
                                % (kcal, energy_dri, pct),
                                "一日三餐建议能量分配 3:4:3"))
        elif kcal < 200:
            risks.append(_rule("low_energy", "low", "这一餐偏少",
                                "约 %.0f kcal，作为一餐偏少。" % kcal,
                                "一般一餐不少于全天能量的 20%"))

    # —— 纤维
    if fiber is not None and fiber < 5:
        risks.append(_rule("low_fiber", "low", "膳食纤维不足",
                            "这一餐膳食纤维约 %.1f g，全天建议 25~30g。" % fiber,
                            "《中国居民膳食指南(2022)》建议每日膳食纤维 25~30g"))
        advice.append("缺少膳食纤维：配一份蔬菜或全谷物")

    # —— 蛋白
    if protein is not None and kcal is not None and kcal >= 300 and protein < 10:
        risks.append(_rule("low_protein", "low", "蛋白质偏少",
                            "蛋白质约 %.1f g，这一餐主食偏多。" % protein,
                            "一般成人蛋白质 65g/天（1.0g/kg 体重）"))

    # —— 加工/腌制类：钠与脂肪同时超标的组合风险
    tags_all = set()
    categories = set()
    allergens = []
    for item in items:
        for t in (item.get("tags") or []):
            tags_all.add(t)
        if item.get("category"):
            categories.add(item["category"])
        for a in (item.get("allergens") or []):
            if a not in allergens:
                allergens.append(a)

    processed = bool(tags_all & {"加工", "加工肉", "腌制", "速食", "预制菜", "外卖"})
    if processed and sodium is not None and sodium >= 800:
        risks.append(_rule("processed", "mid", "加工/腌制食品",
                            "含钠较高（约 %d mg）且为加工或腌制类食品，长期高频食用建议控制。"
                            % round(sodium),
                            "世界癌症研究基金建议每周红肉加工品不超过 50g"))

    # 「油炸/快餐类」只认真正的快餐与油炸工艺 —— 不能拿「高油」标签一锅端：
    # 炒菜用的食用油同样带「高油」标签，但它本身不是油炸食品。
    fried_like = bool(categories & {"快餐"}) or bool(tags_all & {"油炸", "油炸食品"})
    if fried_like:
        risks.append(_rule("fried", "mid", "油炸/快餐类",
                            "油炸或快餐类食物，油脂与钠通常同时偏高。",
                            "《中国居民膳食指南(2022)》建议每周食用油 25~30g"))

    # —— 生食风险
    # 只针对**会被生吃**的东西：水产（刺身/生蚝/凉拌鱼）与凉拌蔬菜。
    # 生鸡蛋、生西红柿是炒菜的原料（会被加热），不是生食风险 —— 别把它们算进去。
    raw_items = []
    for it in items:
        cat = it.get("category") or ""
        cook = it.get("cooking") or ""
        name = it.get("name") or ""
        if cat == "水产" and cook in ("", "生", "凉拌"):
            raw_items.append(it)
        elif cat == "蔬菜" and cook == "凉拌":
            raw_items.append(it)
        elif any(k in name for k in ("刺身", "生鱼片", "生蚝", "醉虾", "醉蟹")):
            raw_items.append(it)
    if raw_items:
        names = "、".join(it.get("name") or "生鲜" for it in raw_items[:3])
        risks.append(_rule("raw", "mid", "生食风险",
                            "含生鲜食材（%s），存在寄生虫与致病菌风险，孕妇、儿童、老人、"
                            "免疫力低下人群尤其要避免。" % names,
                            "《中国居民膳食指南(2022)》提倡熟食，生熟分开"))
        advice.append("生食务必新鲜且充分清洗，凉拌菜注意生熟砧板分开")

    # —— 过敏原
    if allergens:
        risks.append(_rule("allergen", "mid", "含常见过敏原",
                            "含：%s。对相应成分过敏者请勿食用。" % "、".join(allergens),
                            "GB 7718 预包装食品标签通则要求标示致敏物质"))
        advice.append("过敏原：%s（交叉污染也可能带入，请以实际包装标签为准）" % "、".join(allergens))

    # —— 数据完整度
    if completeness < 0.7:
        risks.append(_rule("data_gap", "low", "营养数据不完整",
                            "部分营养素在成分库中缺失或食物未能匹配，结果为估算值，"
                            "准确度约 %.0f%%。" % (completeness * 100),
                            "营养成分库覆盖度"))

    risks.sort(key=lambda r: (-LEVEL_ORDER.get(r["level"], 0), r["code"]))
    return {"risks": risks, "allergens": allergens, "advice": advice}


# ══════════════════════════════════════════════════════════════════════════════
# 对外主入口
# ══════════════════════════════════════════════════════════════════════════════
def analyze_components(components, dri=None):
    """把一组配料算成完整结论。

    components: [{"name": str, "grams": float, "per100": {...}?}]
    per100 缺省时去成分库找；找不到就用调用方给的（视觉模型的估算）；
    两者都没有则该项标记为未知，不参与累加。
    """
    dri = dri or load_dri()
    rows = []
    for comp in components or []:
        name = (comp.get("name") or "").strip()
        if not name:
            continue
        grams = _num(comp.get("grams"))
        if grams is None or grams <= 0:
            grams = 100.0
        hit = match(name)
        if hit:
            per100 = hit["per100"]
            source = "db"
            matched = hit["name"]
            allergens = hit["allergens"]
            category = hit["category"]
            cooking = hit["cooking"]
            tags = hit["tags"]
        else:
            per100 = {k: _num((comp.get("per100") or {}).get(k)) for k in NUTRIENTS}
            source = "llm" if any(v is not None for v in per100.values()) else "none"
            matched = ""
            allergens = list(comp.get("allergens") or [])
            category = comp.get("category") or ""
            cooking = comp.get("cooking") or ""
            tags = list(comp.get("tags") or [])
        totals = scale(per100, grams)
        rows.append({
            "name": name,
            "matched": matched,
            "grams": round(grams, 1),
            "per100": per100,
            "totals": totals,
            "source": source,
            "category": category,
            "cooking": cooking,
            "tags": tags,
            "allergens": allergens,
            "confidence": comp.get("confidence"),
        })

    totals, completeness, covered = sum_nutrients(rows)
    pct = dri_percent(totals, dri)
    result = assess(rows, totals, dri=dri, completeness=completeness)
    return {
        "items": rows,
        "totals": totals,
        "dri": pct,
        "risks": result["risks"],
        "allergens": result["allergens"],
        "advice": result["advice"],
        "completeness": completeness,
        "coverage": covered,
    }


def lookup(name, grams=100.0):
    """按名称查成分库并换算（前端「营养查询」页用）。"""
    dri = load_dri()
    hits = search(name, limit=10)
    exact = match(name)
    chosen = exact or (hits[0]["food"] if hits else None)
    if chosen is None:
        return {"ok": False, "error": "成分库里没找到「%s」" % name, "matches": hits}
    out = analyze_components([{"name": chosen["name"], "grams": grams}])
    out.update({"ok": True, "food": chosen, "matches": hits})
    return out


def daily_summary(records):
    """多日扫描记录 → 当日/累计摄入统计。"""
    dri = load_dri()
    buckets = {}
    for rec in records or []:
        day = (rec.get("day") or "")[:10]
        if not day:
            continue
        totals = rec.get("totals") or {}
        bucket = buckets.setdefault(day, {k: 0.0 for k in NUTRIENTS})
        for key in NUTRIENTS:
            v = _num(totals.get(key))
            if v is not None:
                bucket[key] += v
    days = []
    for day in sorted(buckets, reverse=True):
        totals = {k: round(v, 2) for k, v in buckets[day].items()}
        days.append({
            "day": day,
            "totals": totals,
            "dri": dri_percent(totals, dri),
            "energy_kcal": totals.get("kcal"),
        })
    return {"days": days, "dri_basis": dri.get("basis", "")}
