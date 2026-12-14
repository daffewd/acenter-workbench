# -*- coding: utf-8 -*-
"""食品图片识别 —— 把一张照片变成「菜名 + 配料 + 克重 + 营养估算」。

两级策略：
1. 视觉模型出结构化结果（菜名、配料、估计克重、每 100g 营养估算、过敏原）
2. 解析失败时用「修复提示」二次追问，让模型把上一轮的散文/坏 JSON 改写成合法 JSON

识别结果的 per100 是**模型估算**，后端会优先用本地成分库覆盖（更准），
库里没有才用模型估算 —— 两条路径都会在结果里标 source，前端能看出可信度差异。
"""
import json

import llm

NUTRIENTS = ["kcal", "protein_g", "fat_g", "carb_g", "fiber_g", "sugar_g", "sodium_mg"]

PROMPT = """你是食品安全与营养专家。请看这张食物照片，做结构化识别。

严格只输出 JSON，不要任何解释文字、不要 Markdown 代码块。格式：

{
  "is_food": true,
  "dish_name": "菜名（如：番茄炒蛋）",
  "cuisine": "菜系（中式/西式/日式/东南亚/无法判断）",
  "confidence": 0.0,
  "description": "一句话描述这份食物",
  "components": [
    {
      "name": "配料名（如：鸡蛋）",
      "grams": 120,
      "category": "主食/蛋白/蔬菜/水果/乳制品/豆类/水产/油脂/零食/饮料/调味品",
      "cooking": "蒸/煮/炒/炸/烤/生/凉拌/腌制",
      "allergens": ["蛋/奶/大豆/小麦/花生/坚果/鱼/虾/蟹/贝类/芝麻"],
      "per100": {"kcal": 144, "protein_g": 13.3, "fat_g": 8.8, "carb_g": 2.8, "fiber_g": 0, "sugar_g": 0.4, "sodium_mg": 131}
    }
  ],
  "visible_issues": ["肉眼可见的食品安全疑点，没有就空数组"],
  "notes": "分量估计的依据说明"
}

要求：
- grams 是这一份食物里该配料的实际克重（整份，不是每 100 克）。看餐具大小、常见份量估算。
- per100 是该配料每 100 克的营养估算，七个字段都要给：kcal 千卡、protein_g/fat_g/carb_g/fiber_g/sugar_g 为克、sodium_mg 为毫克。
- 油、酱料、糖不要漏，它们往往是一餐钠和脂肪的主要来源（炒菜油 5~15g、酱油 5~15g）。
- 看不清就降低 confidence，不要编造。photo 里没有食物时 is_food 设为 false，dish_name 写空。
- visible_issues 只写肉眼能确认的（明显变质的颜色/发霉/异物/生的肉），不确定就别写。"""

REPAIR_PROMPT = """你上一轮的输出无法被解析为 JSON。请重新输出**严格合法**的 JSON，
且沿用上一轮的识别结论（不要重新编造内容），只修格式。

严格要求：
- 只输出 JSON 本身，第一个字符是 { 或 [，最后一个字符是 } 或 ]
- 不要任何前后缀说明、不要 ```json 代码块标记
- 字符串里的双引号要转义

如果上一轮内容已无法恢复，直接输出：
{"is_food": false, "dish_name": "", "confidence": 0, "components": [],
 "error": "模型输出无法解析"}

需要修的原文如下：
"""


def _default_component():
    return {"name": "", "grams": 100, "category": "", "cooking": "", "allergens": [],
            "per100": {"kcal": None, "protein_g": None, "fat_g": None,
                       "carb_g": None, "fiber_g": None, "sugar_g": None,
                       "sodium_mg": None}}


def _normalize(raw):
    """把模型输出规整成后端要的形状（脏数据不许进业务层）。"""
    if not isinstance(raw, dict):
        raw = {}
    out = {
        "is_food": bool(raw.get("is_food")),
        "dish_name": str(raw.get("dish_name") or "").strip()[:80],
        "cuisine": str(raw.get("cuisine") or "").strip()[:40],
        "description": str(raw.get("description") or "").strip()[:300],
        "notes": str(raw.get("notes") or "").strip()[:300],
        "confidence": _clamp(raw.get("confidence")),
        "visible_issues": [],
        "components": [],
        "error": str(raw.get("error") or "").strip()[:200],
    }
    issues = raw.get("visible_issues")
    if isinstance(issues, str):
        issues = [issues]
    if isinstance(issues, list):
        out["visible_issues"] = [str(x).strip()[:120] for x in issues if str(x).strip()][:8]

    comps = raw.get("components")
    if not isinstance(comps, list):
        comps = []
    for comp in comps[:24]:
        if not isinstance(comp, dict):
            continue
        name = str(comp.get("name") or "").strip()[:40]
        if not name:
            continue
        item = _default_component()
        item["name"] = name
        grams = _num(comp.get("grams"))
        item["grams"] = grams if grams and grams > 0 else 100.0
        item["category"] = str(comp.get("category") or "").strip()[:20]
        item["cooking"] = str(comp.get("cooking") or "").strip()[:20]
        allergens = comp.get("allergens")
        if isinstance(allergens, str):
            allergens = [allergens]
        if isinstance(allergens, list):
            item["allergens"] = [str(a).strip()[:10] for a in allergens if str(a).strip()][:8]
        per100 = comp.get("per100")
        if isinstance(per100, dict):
            for key in NUTRIENTS:
                item["per100"][key] = _num(per100.get(key))
        item["confidence"] = _clamp(comp.get("confidence"))
        out["components"].append(item)
    return out


def _num(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):      # NaN / inf
        return None
    return f


def _clamp(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return max(0.0, min(1.0, f))


def analyze(data_url, hint="", app="foodsafe_vision", want_provider="", want_model=""):
    """识别一张食品图。

    want_provider / want_model：指定首选视觉渠道（留空则按候选链自动选）。
    返回 (识别结果 dict, 用到的渠道 dict, 原始文本)
    """
    import time
    t0 = time.time()
    prompt = PROMPT
    if hint:
        prompt = prompt + "\n\n用户补充信息（优先采信）：%s" % hint

    raw, used = llm.vision_chat(data_url, prompt, app=app, max_tokens=3000,
                                 want_provider=want_provider, want_model=want_model)
    try:
        parsed = llm.parse_json(raw)
        result = _normalize(parsed)
    except llm.LlmError:
        # 解析失败 → 二次修复
        raw2, used2 = llm.vision_chat(
            data_url, REPAIR_PROMPT + raw[:3000], app=app, max_tokens=3000,
            want_provider=want_provider, want_model=want_model)
        parsed2 = llm.parse_json(raw2)
        result = _normalize(parsed2)
        used = used2
        raw = raw2

    result["provider"] = used.get("provider")
    result["model"] = used.get("model")
    result["elapsed_ms"] = int((time.time() - t0) * 1000)
    return result, used, raw
