# -*- coding: utf-8 -*-
"""
公考助手 · 独立服务入口（纯标准库，零第三方依赖）

- 与工作台解耦：独立进程、独立端口（58014），可从工作台 设置 → 应用管理 启停
- 前端：app/gongkao/（Vue 3 本地化，本服务直接托管）
- 匹配引擎：复用 system/gongkao/tools/match_positions.py（**不是二份实现**）
- 数据：data/gongkao/（import/ 职位表与专业目录 + profile.json 画像 + last_match.json 结果缓存）
- 运行: python server.py   （由工作台按 app/apps.json 拉起）

接口一览：
  GET  /api/health                        健康检查
  GET  /api/status                        数据就绪状态（职位表 / 专业目录 / 画像 / 上次匹配）
  GET  /api/stats                         职位表数据质量统计（枚举分布 / 缺失率 / 热门专业）
  GET  /api/options                       画像表单可选项（学历 / 学位 / 政治面貌 / 基层年限 …）
  GET  /api/profile                       读当前画像
  POST /api/profile                       存当前画像
  GET  /api/regform                       报名信息（字段定义 + 明文值，整包 DPAPI 加密落盘）
  POST /api/regform                       保存报名信息（body: values）
  GET  /api/catalog                       专业目录（类 → 关键成员专业）
  POST /api/match                         跑选岗匹配（body 可带 profile / topn；topn=0 或不传 ＝ 全部可报岗）
  GET  /api/match/last                    上次匹配结果（全量缓存 last_match_full.json 优先）
  POST /api/value                         性价比 + 上岸概率排行（挂近3年真实进面分 + 城市房价/待遇）
  GET  /api/value/last                    上次性价比分析结果
  GET  /api/cost                          城市成本与待遇参考表（含来源与时点）
  GET|POST /api/history?uid=              单岗位详情：历年分数线逐条明细（带来源文件）+ 成本画像 + 门槛核验
                                          展开岗位卡时才调用（列表态只给年度聚合，省流量）
  GET  /api/report.html?inline=1&topn=    生成自包含 HTML 分析报告（inline=1 预览，否则下载）
  GET  /api/jobs                          岗位浏览（q 搜索 + 过滤 + 分页）
  GET  /api/job?uid=                      单岗位详情
  GET  /api/enroll?code=&dept=&name=      粉笔当前过审人数（只读，5 分钟缓存）
  GET  /api/study/status                  备考：资料/题库/今日/同步状态
  GET  /api/study/scorelines?region=北京   官方笔试合格分数线（分层，逐年带来源链接）
  GET  /api/study/interview/summary       进面分库概览（京考 2024–2026 / 国考 2026）
  GET  /api/study/interview/bj?year=&level=&q=&page=   京考岗位进面分
  GET  /api/study/interview/gk?q=&sort=&page=          国考 2026 岗位进面分（名单聚合）
  GET  /api/study/fenbi/positions?q=&system=&sort=&page=  粉笔 2027 京考职位库（含过审人数）
  GET  /api/study/fenbi/systems?q=&order=             粉笔系统口径历年分 vs 本站岗位最低分
  GET  /api/study/materials?category=&q=&page=&size=  备考资料列表
  GET  /api/study/material?id=            资料正文
  GET  /api/study/quiz?module=&year=&region=  随机抽题（不含答案）
  POST /api/study/answer                  提交答案（判分 + 记错题）
  GET  /api/study/wrong?module=&done=     错题本
  POST /api/study/wrong/remove            移出错题本
  GET  /api/study/note?id=  POST /api/study/note   单题笔记（错题复盘里自己记，按题保存）
  GET  /api/study/mocks                   模考套卷列表（含分模块正确率）
  GET  /api/study/mock?id=                模考详情（报告 + 逐题解析 + 提分方案）
  GET  /api/study/zhenti                  真题套卷列表（国考 / 省考分地区）
  GET  /api/study/zhenti/paper?id=        真题单套卷（逐题题干 + 答案 + 解析）
  GET  /api/study/zhenti/shenlun          申论真题套卷列表
  GET  /api/study/zhenti/shenlun/paper?id=  申论单套卷（材料 + 题目 + 参考答案）
  POST /api/study/mock/import             模考错题加入错题本（body: id / module）
  GET  /api/study/mock/similar?id=&n=     同题型练习（按模考题题型从题库挑题，不含答案）
  GET  /api/study/plan  POST /api/study/plan   学习计划（每日题量 / 考试日期）
  GET  /api/study/stats?days=             学习统计（连续天数 / 趋势 / 模块正确率）
  POST /api/study/sync  GET /api/study/sync   拉取粉笔资料 + 行测题库（后台子进程）
  GET  /api/export.csv?scope=intent|all   导出选岗表格（CSV，含备注隐性条件列）
  GET  /api/write/options                 文书写作配置（文体 / 字数 / 画像摘要 / 当前模型）
  POST /api/write/generate                生成文书初稿（入党申请书等，结合画像与补充素材）
  —— 申论模块（shenlun_engine.py，数据 data/gongkao/shenlun/）——
  GET  /api/shenlun/status                素材/真题/作答 统计 + 上次同步
  GET  /api/shenlun/essays?source=&column=&theme=&q=&page=&size=  评论素材列表
  GET  /api/shenlun/essay?id=             文章正文 + 可摘句 + 同主题/上下篇
  GET  /api/shenlun/themes                主题分布（对应申论常考话题）
  GET  /api/shenlun/quotes?theme=&page=   跨文章金句汇总
  GET  /api/shenlun/papers?year=&area=&q= 真题卷列表（含年份/地区分布）
  GET  /api/shenlun/paper?id=             单卷题目清单（不含答案）
  GET  /api/shenlun/question?id=&answer=  单题：给定材料 + 题干 + 要求 + 参考答案 + 我的草稿
  GET  /api/shenlun/quiz?type=&year=&area= 随机抽一题（不含答案）
  GET  /api/shenlun/types                 五大题型方法库 + 公文文种 + 规范表达
  GET  /api/shenlun/drafts                我的作答列表
  POST /api/shenlun/draft                 保存作答草稿（body: id / text）
  POST /api/shenlun/review                按采分点批改作答（body: id / text，走 LLM）
  POST /api/shenlun/sync  GET /api/shenlun/sync   同步评论素材 + 申论真题（后台子进程）
  —— 省考模块（province_engine.py，数据 data/gongkao/provinces/<code>.jsonl）——
  GET  /api/province/list                 京津鲁苏浙导入状态 + 层级口径
  POST /api/province/match                按画像跑某省选岗（body: prov / profile / topn）
  GET  /api/province/last?prov=           上次该省匹配结果
  GET  /api/province/jobs?prov=&q=&level=&education=&political=&page=&size=  省考岗位浏览
  GET  /api/province/job?prov=&uid=       省考单岗位详情
  GET  /api/province/table?prov=          省考整表全量（源文件所有岗位 + 逐条「是否符合画像」标记）
  —— 考试时间线（data/gongkao/schedules.json，纯配置，换年度只改这个文件）——
  GET  /api/schedule?exam=guokao|bj|tj|sd|js|zj   时间线 + 各节点状态（已过/进行中/下一个）+ 官方直达链接（links）
"""
import csv
import datetime
import io
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                     # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))                          # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "gongkao")                    # 前端目录
DATA_DIR = os.path.join(ROOT, "data", "gongkao")                       # 数据目录
IMPORT_DIR = os.path.join(DATA_DIR, "import")                          # 导入产物
PORT = int(os.environ.get("PORT", "58014"))

PROFILE_PATH = os.path.join(DATA_DIR, "profile.json")
SCHEDULE_PATH = os.path.join(DATA_DIR, "schedules.json")                # 考试时间线（公告/报名/笔试…）
SAMPLE_PROFILE_PATH = os.path.join(IMPORT_DIR, "profile.sample.json")
LAST_MATCH_PATH = os.path.join(DATA_DIR, "last_match.json")            # 只留 top 10（桌面卡片读它）
LAST_MATCH_FULL_PATH = os.path.join(DATA_DIR, "last_match_full.json")  # 全量（推荐页「全部」用）
MATCH_MAX = 800                       # 单次返回上限，防手滑传个 topn=999999

sys.path.insert(0, os.path.join(BASE, "tools"))
import match_positions as M                                            # noqa: E402
import export_profile as E                                             # noqa: E402
import value_engine as V                                               # noqa: E402
import article_writer as AW                                            # noqa: E402
import unit_insight as UI                                              # noqa: E402
import study_engine as SE                                              # noqa: E402
import shenlun_engine as SL                                            # noqa: E402
import province_engine as PE                                           # noqa: E402
import shiye_engine as SIE                                             # noqa: E402
import reg_store as RS                                                 # noqa: E402
import proof_engine as PF                                              # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("gongkao")

_load_lock = threading.Lock()
_agg_cache = {}


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _mtime_str(path):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        return ""


# ---------------------------------------------------------------- 数据就绪

def positions_ready():
    return os.path.isfile(M.jobs_path())


def catalog_ready():
    return os.path.isfile(os.path.join(IMPORT_DIR, "major_catalog.json"))


def load_jobs():
    """首次加载走锁（19,426 行 JSONL，读入时剔除参公岗 → 18,575），之后命中模块级缓存。"""
    with _load_lock:
        return M.load_jobs()


def current_profile():
    """当前画像：data/gongkao/profile.json 优先，缺失时回落导入目录里的示例画像。"""
    p = _read_json(PROFILE_PATH)
    if p:
        return p, "user"
    p = _read_json(SAMPLE_PROFILE_PATH)
    if p:
        return p, "sample"
    return None, "none"


# ---------------------------------------------------------------- 单位洞察
_asset_lock = threading.Lock()
_asset_cache = None


def _job_assets():
    """岗位 uid 索引 + 单位招录规模索引，首次使用时构建一次。"""
    global _asset_cache
    with _asset_lock:
        if _asset_cache is None:
            jobs = load_jobs()
            _asset_cache = ({j.get("uid"): j for j in jobs if j.get("uid")},
                            UI.build_index(jobs))
        return _asset_cache


def _attach_insight(item, profile):
    """给岗位视图补上财政 / 编制 / 入职职级 / 预计退休职级。"""
    if not isinstance(item, dict):
        return item
    by_uid, index = _job_assets()
    raw = by_uid.get(item.get("uid"))
    if raw:
        item["insight"] = UI.build_insight(raw, profile or {}, index)
    return item


# ---------------------------------------------------------------- 业务逻辑

def api_health():
    return {"ok": True, "app": "gongkao", "port": PORT, "version": "0.1",
            "data_dir": DATA_DIR, "positions_ready": positions_ready()}


POOL_STAT_PATH = os.path.join(DATA_DIR, "pool_stats.json")


def _pool_counts():
    """岗位池口径：参公岗位在读入时已剔除，所以「有多少岗」不能再用导入时的 stats.json。

    stats.json 的 total_rows / headcount_total 是**原始表**口径（含 851 个参公岗），
    页面上写「19,426 个岗位」而筛选结果里找不到参公单位，会让人以为筛漏了。
    算完顺手落一个小文件（几百字节），桌面卡片不用再为此去解析 27MB 的 jsonl。
    """
    jobs = load_jobs()
    hc = 0
    for j in jobs:
        try:
            hc += int(j.get("headcount") or 0)
        except (TypeError, ValueError):
            pass
    st = M.drop_stat()
    out = {"total": len(jobs), "raw_total": st["raw"] or len(jobs),
           "cangong": st["cangong"], "headcount_total": hc}
    try:
        _write_json(POOL_STAT_PATH, out)
    except OSError:
        pass
    return out


def api_status():
    stats = _read_json(os.path.join(IMPORT_DIR, "stats.json"), {}) or {}
    ct = _read_json(os.path.join(IMPORT_DIR, "major_catalog.json"), {}) or {}
    hstat = _read_json(os.path.join(IMPORT_DIR, "history_stats.json"), {}) or {}
    pc = _pool_counts()
    prof, src = current_profile()
    last = _read_json(LAST_MATCH_PATH, {}) or {}
    last_v = _read_json(LAST_VALUE_PATH, {}) or {}
    return {
        "ok": True,
        "positions": {
            "ready": positions_ready(),
            "total": pc["total"],
            "raw_total": pc["raw_total"],
            "cangong": pc["cangong"],
            "headcount_total": pc["headcount_total"] or stats.get("headcount_total", 0),
            "exam_id": stats.get("exam_id", ""),
            "source_file": stats.get("source_file", ""),
            "updated_at": _mtime_str(M.jobs_path()),
            "duplicate_uid": stats.get("duplicate_uid_count", 0),
        },
        "history": {
            "ready": os.path.isfile(V.HISTORY_PATH),
            "total": hstat.get("total", 0),
            "by_exam": hstat.get("by_exam", {}),
            "score_range": hstat.get("score_range", {}),
            "updated_at": _mtime_str(V.HISTORY_PATH),
        },
        "catalog": {
            "ready": catalog_ready(),
            "class_count": ct.get("class_count", 0),
            "coverage_pct": (ct.get("stats") or {}).get("manual_coverage_pct", 0),
            "source": "人工整理（可替换为官方《专业参考目录》）",
        },
        "profile": {"exists": bool(prof), "source": src},
        "last_match": {
            "exists": bool(last),
            "at": last.get("at", ""),
            "candidate_count": last.get("candidate_count", 0),
            "profile_name": (last.get("profile") or {}).get("name", ""),
        },
        "last_value": {
            "exists": bool(last_v),
            "at": last_v.get("at", ""),
            "all_count": last_v.get("all_count", 0),
            "target_score": last_v.get("target_score"),
        },
    }


def _pool_aggregate():
    """岗位池聚合（城市 / 部门 / 机构层级 top）。首次约 1s，之后命中缓存。"""
    if "agg" in _agg_cache:
        return _agg_cache["agg"]
    from collections import Counter
    city, dept, hc_dept = Counter(), Counter(), Counter()
    for j in load_jobs():
        city[j.get("work_city") or "未知"] += 1
        dept[j.get("dept_name") or "未知"] += 1
        try:
            hc_dept[j.get("dept_name") or "未知"] += int(j.get("headcount") or 0)
        except (TypeError, ValueError):
            pass
    agg = {
        "city_top": [{"name": k, "count": v} for k, v in city.most_common(15)],
        "dept_top": [{"name": k, "count": v} for k, v in dept.most_common(10)],
        "dept_headcount_top": [{"name": k, "count": v} for k, v in hc_dept.most_common(10)],
        "agency_count": len(dept),
    }
    _agg_cache["agg"] = agg
    return agg


def api_stats():
    stats = _read_json(os.path.join(IMPORT_DIR, "stats.json"), {}) or {}
    if not stats:
        return {"ok": False, "detail": "尚无数据，请先导入职位表"}
    out = dict(stats)
    out["ok"] = True
    # stats.json 是**导入时**的原始口径（含 851 个参公岗）。页面上「有多少岗 / 招多少人」
    # 必须跟筛选池一致，否则会出现「总数 19426、机构性质里却没有参公」这种自相矛盾。
    pc = _pool_counts()
    out["raw_total_rows"] = stats.get("total_rows", 0)
    out["total_rows"] = pc["total"]
    out["unique_uid"] = pc["total"]
    out["headcount_total"] = pc["headcount_total"] or stats.get("headcount_total", 0)
    out["cangong"] = pc["cangong"]
    out["sheets"] = [s for s in (stats.get("sheets") or [])
                     if "参照" not in (s.get("name") or "")]
    # 缺失率只保留有缺失的列，避免前端渲染 20 多个 0
    out["missing_nonzero"] = sorted(
        [{"field": k, "missing": v["missing"], "rate": v["rate"]}
         for k, v in (stats.get("missing_rate") or {}).items() if v.get("missing")],
        key=lambda x: -x["missing"])
    try:
        out.update(_pool_aggregate())
    except Exception as e:                                    # noqa: BLE001
        logger.warning("岗位池聚合失败: %s", e)
    return out


def api_options():
    """画像表单可选项 —— 取值全部来自真实枚举表，不在前端硬编码。"""
    stats = _read_json(os.path.join(IMPORT_DIR, "stats.json"), {}) or {}
    enums = stats.get("enums") or {}
    return {
        "ok": True,
        "education": list(M.EDU_RANK.keys()),
        "degree": list(M.DEG_RANK.keys()),
        "grassroots_years": list(M.CN_NUM.keys()),
        "political": ["群众", "共青团员", "中共预备党员", "中共党员"],
        "gender": ["男", "女"],
        "enums": enums,
    }


def api_profile_get():
    p, src = current_profile()
    return {"ok": True, "profile": p or {}, "source": src,
            "path": PROFILE_PATH if src == "user" else SAMPLE_PROFILE_PATH}


def api_profile_save(body):
    body = body or {}
    p = body.get("profile") if "profile" in body else body
    try:
        p = M.normalize_profile(p)
    except M.ProfileError as e:
        return {"ok": False, "detail": str(e)}
    _write_json(PROFILE_PATH, p)
    return {"ok": True, "profile": p, "path": PROFILE_PATH}


# ---------------------------------------------------------------- 报名信息（加密）

def api_regform_save(body):
    """报名信息整包加密落盘（Windows DPAPI）。body: {values: {key: value}}"""
    body = body or {}
    values = body.get("values") if "values" in body else body
    if not isinstance(values, dict):
        return {"ok": False, "detail": "values 必须是对象"}
    try:
        return RS.save(values)
    except Exception as e:                                  # noqa: BLE001
        return {"ok": False, "detail": "加密保存失败：%s" % e}


# ---------------------------------------------------------------- 文书写作

def api_write_options():
    """写作表单配置：文体 / 字数档位 / 画像摘要 / 当前模型。"""
    prof, src = current_profile()
    return AW.options(prof, src)


def api_write_generate(body):
    """生成文书初稿。body: type / words / audience / applicant / focus / extra / use_profile"""
    prof, src = current_profile()
    try:
        return AW.generate(body, prof, src)
    except AW.WriteError as e:
        return {"ok": False, "detail": str(e)}


def api_catalog():
    ct = _read_json(os.path.join(IMPORT_DIR, "major_catalog.json"), None)
    if not ct:
        return {"ok": False, "detail": "专业目录未生成（先跑 tools/build_major_catalog.py）"}
    classes = [{"name": k, "keywords": v.get("keywords", []),
                "count": v.get("count", 0), "source": v.get("source", ""),
                "confidence": v.get("confidence", "")}
               for k, v in ct.get("classes", {}).items()]
    classes.sort(key=lambda c: -c["count"])
    return {"ok": True, "class_count": ct.get("class_count", len(classes)),
            "stats": ct.get("stats", {}), "classes": classes}


def api_match(body):
    """跑选岗匹配：不传 profile 则用已存画像。

    topn 传 0（或不传）＝ **全部可报岗**，不再默认截 20 条。
    前端「推荐」页要能自由选条数 / 看到全部，接口就得先把全量算出来
    —— 反正 M.run 本来就要给全量候选打分（均分/最高分依赖全量），截断只是切片。
    """
    body = body or {}
    profile = body.get("profile")
    if not profile:
        profile, src = current_profile()
        if not profile:
            return {"ok": False, "detail": "尚无画像，请先在「我的」页填写并保存"}
    try:
        topn = int(body.get("topn") or 0)
    except (TypeError, ValueError):
        topn = 0
    topn = max(0, min(topn, MATCH_MAX))
    if not positions_ready():
        return {"ok": False, "detail": "职位表未导入"}
    t0 = time.time()
    try:
        res = M.run(profile, load_jobs(), topn or None)
    except M.ProfileError as e:
        return {"ok": False, "detail": str(e)}
    prof = res.get("profile") or profile
    kept, blocked = [], 0
    for it in res.get("top", []):
        hard = [x for x in V.hard_gate(it, prof) if x != "非应届需条件"]
        fails = [x for x in V.check_requirements(it, prof) if x.get("status") == "fail"]
        if hard or fails:
            blocked += 1
            continue
        kept.append(it)
    res["top"] = kept if not topn else kept[:topn]
    res["kept_total"] = len(kept)
    res["blocked"] = blocked
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    res["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    for it in res.get("top", []):
        _attach_insight(it, res.get("profile") or profile)
    if body.get("persist", True):
        try:
            keep = {k: v for k, v in res.items() if k != "ok"}
            # 桌面卡片只读 top[:5]，小文件留给它；全量另存，避免 2MB 文件被桌面反复解析
            _write_json(LAST_MATCH_PATH, dict(keep, top=keep.get("top", [])[:10]))
            _write_json(LAST_MATCH_FULL_PATH, keep)
        except OSError as e:
            logger.warning("写 last_match 失败: %s", e)
    return res


def api_match_last():
    # 优先读全量缓存（推荐页要「全部」），没有才退回只有 10 条的旧缓存
    has_full = os.path.isfile(LAST_MATCH_FULL_PATH)
    last = _read_json(LAST_MATCH_FULL_PATH, None) or _read_json(LAST_MATCH_PATH, None)
    if not last:
        return {"ok": False, "detail": "尚无匹配记录"}
    prof = last.get("profile") or {}
    kept = []
    for it in last.get("top", []):
        hard = [x for x in V.hard_gate(it, prof) if x != "非应届需条件"]
        fails = [x for x in V.check_requirements(it, prof) if x.get("status") == "fail"]
        if hard or fails:
            continue
        _attach_insight(it, prof)
        kept.append(it)
    last["top"] = kept
    last["kept_total"] = max(len(kept), int(last.get("kept_total") or 0))
    # 旧缓存（只有 10 条）会被前端识别出来并自动重跑一次，否则用户一打开只看到 10 个
    last["truncated"] = bool(not has_full and len(kept) >= 10)
    last["ok"] = True
    return last


# ---------------------------------------------------------------- 性价比

LAST_VALUE_PATH = os.path.join(DATA_DIR, "last_value.json")


def api_value(body):
    """性价比 / 上岸概率排行。

    和 /api/match 的区别：match 只看当年职位表里算得出来的 4 个维度；
    这里额外挂上**近 3 年真实进面分**与**城市房价 / 待遇**，给出两件实事：
    这个岗大概要考多少分、考上之后工资买不买得起房。
    """
    body = body or {}
    profile = body.get("profile")
    if not profile:
        profile, _src = current_profile()
        if not profile:
            return {"ok": False, "detail": "尚无画像，请先在「我的」页填写并保存"}
    if not positions_ready():
        return {"ok": False, "detail": "职位表未导入"}
    if not os.path.isfile(V.HISTORY_PATH):
        return {"ok": False, "detail": "历史进面分数线未导入（先跑 tools/import_history.py）"}
    try:
        topn = max(0, min(int(body.get("topn") or 0), 500))   # 0 ＝ 全部
    except (TypeError, ValueError):
        topn = 0
    opts = {"intent_only": body.get("intent_only", True)}
    t0 = time.time()
    try:
        res = V.run(profile, load_jobs(), topn, opts)
    except M.ProfileError as e:
        return {"ok": False, "detail": str(e)}
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    res["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    for it in res.get("top", []):
        _attach_insight(it, res.get("profile") or profile)
    _attach_enroll(res.get("top", []))
    if body.get("persist", True):
        try:
            _write_json(LAST_VALUE_PATH, {k: v for k, v in res.items() if k != "ok"})
        except OSError as e:
            logger.warning("写 last_value 失败: %s", e)
    return res


def api_value_last():
    last = _read_json(LAST_VALUE_PATH, None)
    if not last:
        return {"ok": False, "detail": "尚无性价比分析记录"}
    prof = last.get("profile") or {}
    kept = []
    for it in last.get("top", []):
        # 门槛规则升级后，旧缓存里的岗位也要按新规则复核一遍
        hard = [x for x in V.hard_gate(it, prof) if x != "非应届需条件"]
        fails = [x for x in V.check_requirements(it, prof) if x.get("status") == "fail"]
        if hard or fails:
            continue
        # 成本模型升级后，旧缓存里没有净收入/生活成本字段，读的时候重算一遍
        it["cost"] = V.city_cost(it.get("work_city", ""), it.get("dept_name", ""))
        _attach_insight(it, prof)
        kept.append(it)
    last["top"] = kept
    last["ok"] = True
    return last


def api_cost():
    """城市成本与待遇参考表 —— 让前端能展示每个数字的来源，也便于用户核对/修改。"""
    cm = V.cost_model()
    cities = []
    for name in cm["cities"]:
        c = V.city_cost(name, "")
        cities.append({
            "name": name, "province": c["province"], "price": c["price"],
            "income": c["income"], "income_cash": c["income_cash"],
            "net_income": c["net_income"], "living": c["living"],
            "basis": c["basis"], "sources": c["sources"],
            "price_income_ratio": c["price_income_ratio"],
            "price_income_ratio_gross": c["price_income_ratio_gross"],
        })
    cities.sort(key=lambda c: -c["price"])
    meta = dict(cm["_meta"])
    meta.pop("central_factor", None)
    return {"ok": True, "meta": meta, "cities": cities,
            "fallback": cm["fallback"], "count": len(cities)}


_HIST_STATS = None


def _history_stats():
    """历史分数线库的元信息：总条数 / 各年度 / 原始文件清单（详情页「数据来源」用）。"""
    global _HIST_STATS
    if _HIST_STATS is not None:
        return _HIST_STATS
    out = {"total": 0, "by_exam": {}, "files": [], "source_dir": ""}
    try:
        with open(os.path.join(IMPORT_DIR, "history_stats.json"), encoding="utf-8") as f:
            d = json.load(f)
        out = {"total": d.get("total", 0), "by_exam": d.get("by_exam", {}),
               "source_dir": d.get("source_dir", ""),
               "files": [{"exam": x.get("exam_id"), "file": x.get("file"),
                          "records": x.get("records")} for x in d.get("files", [])]}
    except (OSError, ValueError):
        pass
    _HIST_STATS = out
    return out


def api_history(params, body=None):
    """单岗位详情（岗位卡展开后的 tab 用）：历年分数线**逐条明细** + 成本画像 + 门槛核验。

    列表态只给年度聚合（省流量），展开时才拉这里 —— 明细带 source_file / sheet，
    前端悬浮和表格都能落到「这个分出自哪份表的哪个职位」。
    """
    body = body or {}
    job = body.get("job") or None
    uid = (params.get("uid") or body.get("uid") or "").strip()
    if job is None:
        if not uid:
            return {"ok": False, "detail": "缺少 uid 或 job"}
        for j in load_jobs():
            if j.get("uid") == uid:
                job = j
                break
    if job is None:
        return {"ok": False, "detail": "未找到该岗位：%s" % uid}

    hist = V.load_history()
    idx = V.build_indexes(hist)
    p, _ = current_profile()
    # 必须把画像传给引擎：它要据此判「这条历史记录的专业条件我到底能不能报」，
    # 否则只能按方向硬筛，专业栏明写 0810 的记录会被当「其他方向」丢掉。
    h = V.link_history(job, V.history_index(), idx, with_points=True, profile=p)
    c = V.city_cost(job.get("work_city", ""), job.get("dept_name", ""))
    req = V.check_requirements(job, p or {}) if p else []
    target = None
    if p:
        try:
            target = float(p.get("target_score") or 0) or None
        except (TypeError, ValueError):
            target = None
    margin = None
    if target and h.get("pred") and h.get("scheme") == "normal":
        margin = round(target - h["pred"], 1)
    view = M.job_view(job)
    _attach_insight(view, p or {})
    return {"ok": True, "uid": job.get("uid"), "job": view, "hist": h, "cost": c, "req": req,
            "target_score": target, "pass_margin": margin,
            "scheme_label": V.SCHEME_LABEL.get(h.get("scheme"), ""),
            "history_stats": _history_stats()}


def build_report(params):
    """生成自包含 HTML 分析报告 → (bytes, filename)。

    inline=1 直接在浏览器里看（预览），否则按附件下载。
    报告是一次性的**产物**：内联全部样式与数据，不引用任何外部资源，可打印成 PDF 或直接转发。
    """
    import report as R
    p, _src = current_profile()
    if not p:
        return None, None, "尚无画像，请先在「我的」页填写并保存"
    if not positions_ready():
        return None, None, "职位表未导入"
    try:
        topn = max(1, min(int(params.get("topn") or 25), 100))
    except (TypeError, ValueError):
        topn = 25
    html, _res = R.build(PROFILE_PATH if os.path.isfile(PROFILE_PATH) else None, topn)
    data = html.encode("utf-8")
    safe = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", p.get("name", "选岗分析"))[:30]
    name = "国考选岗分析报告_%s_%s.html" % (safe, time.strftime("%Y%m%d_%H%M"))
    return data, name, None


def api_jobs(params):
    q = (params.get("q") or "").strip()
    try:
        page = max(1, int(params.get("page") or 1))
        size = max(1, min(int(params.get("size") or 20), 100))
    except (TypeError, ValueError):
        page, size = 1, 20
    f_edu = (params.get("education") or "").strip()
    f_pol = (params.get("political") or "").strip()
    f_city = (params.get("city") or "").strip()
    f_dept = (params.get("dept") or "").strip()

    jobs = load_jobs()
    if q:
        ql = q.lower()
        def hit(j):
            return (ql in (j.get("dept_name") or "").lower()
                    or ql in (j.get("position_name") or "").lower()
                    or ql in (j.get("major") or "").lower()
                    or ql in (j.get("agency") or "").lower()
                    or ql in (j.get("job_code") or ""))
        jobs = [j for j in jobs if hit(j)]
    if f_edu:
        jobs = [j for j in jobs if j.get("education") == f_edu]
    if f_pol:
        jobs = [j for j in jobs if j.get("political") == f_pol]
    if f_city:
        jobs = [j for j in jobs if f_city in (j.get("work_city") or "")]
    if f_dept:
        jobs = [j for j in jobs if f_dept in (j.get("dept_name") or "")]

    total = len(jobs)
    start = (page - 1) * size
    prof, _src = current_profile()
    items = [_attach_insight(M.job_view(j), prof or {})
             for j in jobs[start:start + size]]
    return {"ok": True, "total": total, "page": page, "size": size,
            "pages": (total + size - 1) // size, "items": items}


def api_job(params):
    uid = (params.get("uid") or "").strip()
    if not uid:
        return {"ok": False, "detail": "缺少 uid"}
    for j in load_jobs():
        if j.get("uid") == uid:
            prof, _src = current_profile()
            job = dict(j)
            _attach_insight(job, prof or {})
            return {"ok": True, "job": job}
    return {"ok": False, "detail": "未找到该岗位：%s" % uid}


# ---------------------------------------------------------------- 粉笔报名人数
# 粉笔职位库把「过审人数」放在列表接口里公开返回（详情页反而要登录、显示 ***）：
#   GET https://market-api.fenbi.com/toolkit/api/v1/pc/position/listByDepartment
#       ?examId=967936&fuzzyText=<职位代码>&start=0&len=20
# 同一个职位代码可能被多个部门复用，所以还要用部门名 / 职位名二次筛选。
FENBI_EXAM_ID = 967936                       # 2027 年国考
FENBI_LIST_API = ("https://market-api.fenbi.com/toolkit/api/v1/pc/position/"
                  "listByDepartment?examId=%d&fuzzyText=%s&start=0&len=20")
FENBI_TTL = 300                              # 5 分钟内重复点不重复请求
_enroll_cache = {}
_enroll_lock = threading.Lock()


def _fenbi_lookup(code):
    url = FENBI_LIST_API % (FENBI_EXAM_ID, urllib.parse.quote(code))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://m.fenbi.com/page/positions",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read().decode("utf-8"))
    if data.get("code") != 1:
        raise RuntimeError(data.get("msg") or "粉笔接口返回异常")
    return (data.get("data") or {}).get("positions") or []


def _enroll_query(code, dept, name, force=False):
    """按职位代码 + 部门名查粉笔当前过审人数（带 5 分钟缓存）。

    只做只读查询；查不到就如实返回 matched=False，不编数字。
    """
    code = (code or "").strip()
    dept = (dept or "").strip()
    name = (name or "").strip()
    if not code:
        return {"ok": False, "detail": "缺少职位代码 code"}
    key = "%s|%s" % (code, dept)
    now = time.time()
    if not force:
        with _enroll_lock:
            hit = _enroll_cache.get(key)
            if hit and now - hit[0] < FENBI_TTL:
                return hit[1]

    try:
        rows = _fenbi_lookup(code)
    except (urllib.error.URLError, RuntimeError, ValueError, OSError) as e:
        out = {"ok": False, "detail": "粉笔接口请求失败：%s" % e, "code": code}
        with _enroll_lock:
            _enroll_cache[key] = (now, out)
        return out

    exact = [p for p in rows if (p.get("positionCode") or "") == code]
    pick = None
    for p in exact:
        if dept and (p.get("department") or "") == dept:
            pick = p
            break
    if pick is None and name:
        for p in exact:
            if (p.get("positionName") or "") == name:
                pick = p
                break
    if pick is None and exact:
        pick = exact[0]
    if pick is None:
        out = {"ok": True, "matched": False, "code": code,
               "detail": "粉笔职位库里没找到这个职位代码（可能职位表版本不同）"}
        with _enroll_lock:
            _enroll_cache[key] = (now, out)
        return out

    pair = pick.get("dataPair") or {}
    try:
        approved = int(pair.get("value"))
    except (TypeError, ValueError):
        approved = None
    try:
        employ = int(pick.get("employCountDesc") or 0)
    except (TypeError, ValueError):
        employ = 0
    ratio = round(approved / employ, 1) if approved is not None and employ else None
    out = {
        "ok": True,
        "matched": True,
        "code": code,
        "approved": approved,                  # 过审人数（粉笔列表口径）
        "approved_label": pair.get("name") or "过审",   # 粉笔当前展示的统计口径
        "employ": employ,
        "ratio": ratio,
        "position_name": pick.get("positionName") or "",
        "department": pick.get("department") or "",
        "sub_department": pick.get("subDepartment") or "",
        "work_address": pick.get("workAddress") or "",
        "fenbi_id": pick.get("id"),
        "source_url": "https://m.fenbi.com/page/position-detail/%s" % pick.get("id"),
        "source_name": "粉笔职位库 · 2027国考",
        "as_of": time.strftime("%Y-%m-%d %H:%M"),
    }
    with _enroll_lock:
        _enroll_cache[key] = (now, out)
    return out


def api_enroll(params):
    return _enroll_query(params.get("code"), params.get("dept"), params.get("name"))


def api_enroll_batch(body):
    """批量查询：性价比排行一次打开几十个岗位，逐条点太慢，改成并发取。"""
    body = body or {}
    items = body.get("jobs") or []
    force = bool(body.get("force"))
    data = {}

    def work(it):
        d = _enroll_query(it.get("code"), it.get("dept"), it.get("name"), force)
        return str(it.get("uid") or it.get("code") or ""), d

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(items)))) as ex:
        for fut in [ex.submit(work, it) for it in items]:
            try:
                k, d = fut.result()
                data[k] = d
            except Exception as e:                       # 单条失败不影响其它岗位
                logger.warning("粉笔批量查询单条失败: %s", e)
    return {"ok": True, "data": data, "count": len(data),
            "at": time.strftime("%Y-%m-%d %H:%M")}


def _attach_enroll(items, force=False):
    """给性价比岗位挂上粉笔过审人数；失败就留空，不阻塞主流程。"""
    targets = [it for it in items if it.get("job_code")]
    if not targets:
        return

    def work(it):
        return it, _enroll_query(it.get("job_code"), it.get("dept_name"),
                                 it.get("position_name"), force)

    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as ex:
        for fut in [ex.submit(work, it) for it in targets]:
            try:
                it, d = fut.result()
                it["enroll"] = d
            except Exception as e:
                logger.warning("粉笔人数挂载失败: %s", e)


def build_export(profile, jobs, scope="intent"):
    """生成导出表格（CSV 文本 + 文件名）。复用 tools/export_profile.py，逻辑单一来源。

    scope=intent 只看意向省市/编制在京异地；scope=all 全部可报岗。
    排序：非应届可报的优先，组内按总分降序。
    """
    p, res, top = E.collect(profile, jobs, restrict_intent=(scope != "all"))
    top.sort(key=lambda j: (E.fresh_ok(E.parse_remark(j.get("remark", "")), p)[1], -j["total"]))
    rows = [E.build_row(i, j, p, j.get("match_level", ""), j.get("match_why", ""), j["total"])
            for i, j in enumerate(top, 1)]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(E.HEADERS)
    w.writerows(rows)
    text = "\ufeff" + buf.getvalue()          # BOM：Excel 直接双击不乱码
    safe = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", p.get("name", "画像"))[:30]
    fname = "公考选岗_%s_%s.csv" % (safe, time.strftime("%Y%m%d_%H%M"))
    return {"ok": True, "text": text, "filename": fname, "count": len(rows),
            "scope": scope, "candidate_count": res["candidate_count"]}


# ---------------------------------------------------------------- 备考模块

def api_study_status():
    return SE.status()


def api_study_materials(params):
    return SE.list_materials(params.get("category") or "", params.get("q") or "",
                             params.get("page") or 1, params.get("size") or 20)


def api_study_material(params):
    mid = params.get("id") or ""
    if not mid:
        return {"ok": False, "detail": "缺少资料 id"}
    return SE.get_material(mid)


def api_study_quiz(params):
    return SE.pick_question(params.get("module") or "", params.get("year") or "",
                            params.get("region") or "", params.get("paper") or "",
                            params.get("exclude") or "")


def api_study_answer(body):
    return SE.submit_answer((body or {}).get("id"), (body or {}).get("choice"),
                            (body or {}).get("elapsed_ms"))


def api_study_wrong(params):
    include_done = (params.get("done") or "").lower() in ("1", "true", "yes")
    return SE.wrong_list(params.get("module") or "", include_done)


def api_study_mock(params):
    mid = params.get("id") or ""
    if not mid:
        return {"ok": False, "detail": "缺少模考 id"}
    return SE.get_mock(mid)


def api_study_mock_import(body):
    body = body or {}
    mid = body.get("id") or ""
    if not mid:
        return {"ok": False, "detail": "缺少模考 id"}
    return SE.import_mock_wrong(mid, body.get("module") or "")


def api_study_mock_similar(params):
    qid = params.get("id") or ""
    if not qid:
        return {"ok": False, "detail": "缺少题目 id"}
    try:
        n = int(params.get("n") or 5)
    except ValueError:
        n = 5
    return SE.similar_practice(qid, n)


# ---------------------------------------------------------------- 专项（资料分析 / 数量关系）
# 知识点清单 + 本次模考该模块错题按知识点聚合 + 单题解题步骤拆解（走模型，按题缓存）

def api_study_topic(params):
    module = (params.get("module") or "资料分析").strip()
    return SE.topic_overview(module, (params.get("mock") or "").strip())


def api_study_steps(body):
    body = body or {}
    mid = (body.get("mock") or "").strip()
    qid = body.get("qid")
    if not qid:
        return {"ok": False, "detail": "缺少题目 qid"}
    return SE.explain_steps(mid, qid)


def api_study_plan_save(body):
    return SE.save_plan(body or {})


def api_study_sync(body):
    body = body or {}
    return SE.start_sync(body.get("fenbi_pages") or 1,
                         body.get("gwy_years") or "2026",
                         body.get("categories") or "12,178,181,177,164",
                         body.get("modules") or "")


# ---------------------------------------------------------------- 申论模块

def api_shenlun_status():
    return SL.status()


def api_shenlun_essays(params):
    return SL.list_essays(params.get("source") or "", params.get("column") or "",
                          params.get("theme") or "", params.get("q") or "",
                          params.get("page") or 1, params.get("size") or 20)


def api_shenlun_essay(params):
    eid = params.get("id") or ""
    if not eid:
        return {"ok": False, "detail": "缺少文章 id"}
    return SL.get_essay(eid)


def api_shenlun_quotes(params):
    return SL.quote_list(params.get("theme") or "", params.get("page") or 1,
                         params.get("size") or 30)


def api_shenlun_papers(params):
    return SL.list_papers(params.get("year") or "", params.get("area") or "",
                          params.get("q") or "")


def api_shenlun_paper(params):
    pid = params.get("id") or ""
    if not pid:
        return {"ok": False, "detail": "缺少卷宗 id"}
    return SL.get_paper(pid)


def api_shenlun_question(params):
    qid = params.get("id") or ""
    if not qid:
        return {"ok": False, "detail": "缺少题目 id"}
    with_answer = (params.get("answer") or "1").lower() not in ("0", "false", "no")
    return SL.get_question(qid, 1 if with_answer else 0)


def api_shenlun_quiz(params):
    return SL.pick_question(params.get("type") or "", params.get("year") or "",
                            params.get("area") or "", params.get("exclude") or "")


def api_shenlun_draft_save(body):
    return SL.save_draft(body)


def api_shenlun_review(body):
    return SL.review(body)


def api_shenlun_sync(body):
    body = body or {}
    return SL.start_sync(body.get("essay_days") or 15,
                         body.get("papers_years") or "2023,2024,2025,2026",
                         bool(body.get("skip_essays")), bool(body.get("skip_papers")))


# ---------------------------------------------------------------- 省考（京津鲁苏浙）
# 省考是各省一张职位表，和国考那张全国表是两套数据、两套层级口径（市/区/县/街乡）。
# 匹配算法复用 match_positions（不是二份实现），差异只在岗位池与层级标签，见 province_engine。

def api_province_list():
    provs = PE.provinces()
    ready = [p for p in provs if p["ready"]]
    prof, src = current_profile()
    return {
        "ok": True,
        "provinces": provs,
        "ready_count": len(ready),
        "total": sum(p["total"] for p in ready),
        "profile": {"exists": bool(prof), "name": (prof or {}).get("name", ""), "source": src},
        "level_order": PE.LEVEL_ORDER,
        "level_hint": PE.LEVEL_HINT,
    }


def api_province_match(body):
    body = body or {}
    code = (body.get("prov") or "bj").strip()
    profile = body.get("profile")
    if not profile:
        profile, _src = current_profile()
    try:
        topn = max(0, min(int(body.get("topn") or 0), MATCH_MAX))
    except (TypeError, ValueError):
        topn = 0
    res = PE.match(code, profile=profile, topn=topn)
    if res.get("ok") and body.get("persist", True) is False:
        try:
            os.remove(PE.last_path(code))
        except OSError:
            pass
    return res


# ---------------------------------------------------------------- 事业单位
# 一张公告一张岗位表（tools/import_shiye.py 导入），匹配复用同一个 match_positions，
# 「待确认」项（户口/职称/证书/经历方向）单独标出来，不混进硬条件。

def api_shiye_summary():
    return SIE.summary()


def api_shiye_match(body):
    body = body or {}
    profile = body.get("profile")
    if not profile:
        profile, _src = current_profile()
    if not profile:
        return {"ok": False, "detail": "还没有画像，先在「我的」里填一份"}
    try:
        topn = max(0, min(int(body.get("topn") or 0), MATCH_MAX))
    except (TypeError, ValueError):
        topn = 0
    return SIE.match(profile, ann_id=(body.get("ann") or "").strip(), topn=topn)


def api_shiye_job(params):
    return SIE.job_view((params.get("uid") or "").strip())


def api_province_last(params):
    code = (params.get("prov") or "bj").strip()
    return PE.last_match(code)


def api_province_jobs(params):
    try:
        page = max(1, int(params.get("page") or 1))
        size = max(1, min(int(params.get("size") or 20), 100))
    except (TypeError, ValueError):
        page, size = 1, 20
    return PE.browse((params.get("prov") or "bj").strip(),
                     q=params.get("q") or "",
                     level=params.get("level") or "",
                     edu=params.get("education") or "",
                     pol=params.get("political") or "",
                     page=page, size=size)


def api_province_job(params):
    return PE.job((params.get("prov") or "bj").strip(), params.get("uid") or "")


def api_province_table(params):
    """整表（源文件全量，已剔参公）+ 逐条「是否符合画像」标记。

    前端表格的「只看符合画像的岗位」开关关掉时用这个：同一套表格、同一套筛选，
    只是数据源从「匹配候选」换成「整张职位表」。fit = True/False/None(还没跑过匹配)。
    """
    code = (params.get("prov") or "bj").strip()
    jobs = PE.load(code)
    if not jobs:
        return {"ok": False, "detail": "「%s」还没有导入职位表（先跑 tools/import_provinces.py）"
                                       % PE.PROV_NAME.get(code, code)}
    last = PE.last_match(code)
    ok_uids = None
    if last and last.get("ok"):
        ok_uids = {j.get("uid") for j in (last.get("top") or [])}
    items = []
    for j in jobs:
        # 必须走 PE.view：它才是「匹配候选」那条链路用的视图函数，会把 phone1/dept_website
        # 补成 phone/website 别名。这里若用 M.job_view，整表模式下展开行的「咨询电话 / 单位网站」
        # 会因为 v-if="j.phone" 拿不到值而整行消失（匹配模式下有、整表模式下没有，很难发现）。
        v = PE.view(j)
        v["fit"] = None if ok_uids is None else (j.get("uid") in ok_uids)
        items.append(v)
    return {
        "ok": True,
        "prov": code,
        "prov_name": PE.PROV_NAME.get(code, code),
        "total": len(items),
        "fit_total": len(ok_uids) if ok_uids is not None else None,
        "has_profile_match": ok_uids is not None,
        "items": items,
    }


# ---------------------------------------------------------------- 考试时间线
# 数据在 data/gongkao/schedules.json（每年公告出来改这个文件，代码不动）。
# 状态判定放后端：前端只负责画，避免「已过 / 进行中 / 下一个」在两处各算一遍算出不一致。

_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _sched_date(s):
    """'2026-11-29' → date；'2027-01'（只到月）→ 该月 1 号，够用来排序和判过期。"""
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%Y-%m"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _md(s):
    """日期短标签：'2026-11-29' → '11-29'，'2027-01' → '1月'。"""
    s = (s or "").strip()
    if len(s) == 7:
        return str(int(s[5:7])) + "月"
    if len(s) == 10:
        return s[5:].replace("-", "-")
    return s


def _sched_dt(date_s, time_s=None, end_of_day=False):
    """日期（+可选时刻）→ datetime。不带时刻时按当天 00:00，end_of_day=True 按 23:59:59。
    '24:00' 按次日 00:00（公告里常这么写截止时间）。"""
    d = _sched_date(date_s)
    if not d:
        return None
    t = (time_s or "").strip()
    if not t:
        return datetime.datetime.combine(d, datetime.time(23, 59, 59) if end_of_day else datetime.time(0, 0))
    if t.startswith("24:00"):
        return datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time(0, 0))
    try:
        hh, mm = t.split(":")[:2]
        return datetime.datetime.combine(d, datetime.time(int(hh), int(mm)))
    except (ValueError, TypeError):
        return datetime.datetime.combine(d, datetime.time(23, 59, 59) if end_of_day else datetime.time(0, 0))


def _schedule_node(exam):
    raw = _read_json(SCHEDULE_PATH, {}) or {}
    exams = raw.get("exams") or {}
    if exam in ("", "guokao"):
        return raw, exams.get("guokao"), "guokao"
    return raw, (exams.get("province") or {}).get(exam), exam


def _schedule_view(raw, node, code):
    today = datetime.date.today()
    now = datetime.datetime.now()
    items = []
    for e in node.get("events") or []:
        start = _sched_date(e.get("date"))
        if not start:
            continue
        # 起止都带到分钟：公告写「11-09 16:00 截止」的，16:00 之后就该算过了，
        # 只按日期判会在截止当晚还显示「今天截止」，把已经关了的口子说成还开着。
        start_dt = _sched_dt(e.get("date"), e.get("time"))
        if e.get("end_date"):
            end_dt = _sched_dt(e["end_date"], e.get("end_time"), end_of_day=True)
        elif e.get("end_time"):
            end_dt = _sched_dt(e["date"], e["end_time"])
        else:
            end_dt = _sched_dt(e["date"], None, end_of_day=True)
        if now > end_dt:
            state = "past"
        elif now >= start_dt:
            state = "now"
        else:
            state = "future"
        it = dict(e)
        it["state"] = state
        it["md"] = _md(e.get("date"))
        it["weekday"] = _WEEKDAYS[start.weekday()] if len(e.get("date") or "") == 10 else ""
        it["span"] = ("%s → %s" % (_md(e.get("date")), _md(e.get("end_date")))) if e.get("end_date") else ""
        it["days"] = (start - today).days                     # 负数＝已经过了
        items.append(it)

    # 第一个没开始的节点标成 next（不是「下一个动作」，只是「接下来」）
    nxt = None
    for it in items:
        if it["state"] == "future":
            nxt = it
            it["state"] = "next"
            break

    running = [it for it in items if it["state"] == "now"]

    # 顶部的小标签：报名状态（能不能报）永远排第一，距笔试天数排第二。
    reg_badges = []
    for it in running:
        if it.get("kind") != "register":
            continue
        if it.get("end_date"):
            left = (_sched_date(it["end_date"]) - today).days
            tail = (" %s" % it["end_time"]) if it.get("end_time") else ""
            if left <= 0:
                reg_badges.append({"kind": "urgent", "text": "报名今天%s 截止" % tail})
            elif left <= 3:
                reg_badges.append({"kind": "urgent", "text": "报名剩 %d 天（%s%s 截止）" % (left, _md(it["end_date"]), tail)})
            else:
                reg_badges.append({"kind": "register", "text": "报名进行中，剩 %d 天" % left})
        else:
            reg_badges.append({"kind": "register", "text": "报名进行中"})

    written = [it for it in items if it.get("kind") == "written"]
    w_start = _sched_dt(written[0]["date"], written[0].get("time")) if written else None
    w_badges = []
    if written:
        w_end = max([_sched_dt(it.get("end_date") or it["date"], it.get("end_time") or it.get("time"),
                               end_of_day=not it.get("end_time")) for it in written])
        if now > w_end:
            w_badges.append({"kind": "past", "text": "笔试已结束"})
        elif now >= w_start:
            w_badges.append({"kind": "urgent", "text": "笔试进行中"})
        else:
            w_badges.append({"kind": "written", "text": "距笔试 %d 天" % (w_start.date() - today).days})

    # 准考证：开窗了要立刻说，快开窗也说一句（错过这一天连考场都进不去）
    t_badges = []
    for it in items:
        if it.get("kind") != "ticket":
            continue
        if it["state"] == "now":
            tail = (" %s" % it.get("end_time")) if it.get("end_time") else ""
            t_badges.append({"kind": "urgent", "text": "准考证可打印，%s%s 关闭" %
                             (_md(it.get("end_date") or it["date"]), tail)})
        elif it["state"] in ("next", "future"):
            start_dt = _sched_dt(it["date"], it.get("time"))
            days = (start_dt.date() - today).days
            if days <= 10:
                tail = (" %s" % it.get("time")) if it.get("time") else ""
                t_badges.append({"kind": "ticket", "text": "准考证 %s%s 起打印（%d 天后）" %
                                 (_md(it["date"]), tail, days)})
        break                                    # 一年就一条准考证窗口，第一条说了就够

    # 报名还没开 / 已经关了，都要在标题行说清楚（别让人以为现在能报，或者以为已经错过）
    regs = [it for it in items if it.get("kind") == "register"]
    if regs and not reg_badges:
        first, last = regs[0], regs[-1]
        if first["state"] in ("next", "future"):
            start_dt = _sched_dt(first["date"], first.get("time"))
            days = (start_dt.date() - today).days
            tail = (" %s" % first["time"]) if first.get("time") else ""
            if days <= 0:
                reg_badges.append({"kind": "urgent", "text": "报名今天%s 开始" % tail})
            else:
                reg_badges.append({"kind": "urgent" if days <= 2 else "register",
                                   "text": "报名 %s%s 开始（%d 天后）" % (_md(first["date"]), tail, days)})
        elif last["state"] == "past" and w_start and now < w_start:
            # 只提醒「刚截止」的 10 天，两个月前就报完的别再占着标签位
            ended = _sched_date(last.get("end_date") or last["date"])
            if 0 <= (today - ended).days <= 10:
                when = _md(last.get("end_date")) if last.get("end_date") else _md(last["date"])
                tail = (" %s" % last["end_time"]) if last.get("end_time") else ""
                reg_badges.append({"kind": "past", "text": "报名已于 %s%s 截止" % (when, tail)})

    badges = reg_badges + t_badges + w_badges

    return {
        "ok": True,
        "exam": code,
        "name": node.get("name") or "",
        "short": node.get("short") or "",
        "source": node.get("source") or {},
        "links": node.get("links") or [],
        "today": today.isoformat(),
        "updated": raw.get("updated") or "",
        "items": items,
        "running": running,
        "next": nxt,
        "badges": badges,
    }


def api_schedule(params):
    code = (params.get("exam") or "guokao").strip().lower()
    raw, node, code = _schedule_node(code)
    if not node:
        return {"ok": False, "exam": code, "detail": "还没有「%s」的时间线数据（data/gongkao/schedules.json）" % code}
    return _schedule_view(raw, node, code)


def api_shiye_timeline(params):
    """事业单位公告的时间线：节点写在 announcements.json 的 events 里，
    状态/倒计时复用国考同一套算法，不另写一份。"""
    ann = SIE._current_ann((params.get("ann") or "").strip())
    if not ann:
        return {"ok": False, "exam": "shiye", "detail": "还没有导入事业单位公告"}
    node = SIE.timeline_node(ann)
    if not node:
        return {"ok": False, "exam": "shiye", "detail": "这份公告还没有时间线数据"}
    return _schedule_view({}, node, "shiye")


# ---------------------------------------------------------------- 路由

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json",
}


def api_proof_list(params):
    """证明库清单：一次给全，前端在本地做分类/关键词/形态过滤（29 个文件不值得来回请求）。"""
    return PF.list_items(params.get("cat") or "", params.get("q") or "", params.get("kind") or "")


def api_proof_open(params):
    """用系统默认程序打开（Word / PDF 阅读器 / 播放器）。

    这是服务进程在跑 os.startfile —— 只有本机才有意义；越权路径由 PF.resolve 挡掉。
    """
    rel = params.get("rel") or ""
    try:
        return PF.open_local(rel)
    except ValueError as e:
        return {"ok": False, "detail": str(e)}
    except OSError as e:
        return {"ok": False, "detail": "打开失败：%s" % e}


# 页面审查/可视化编辑类工具会把整页 DOM（每个元素都被打上 data-page-node-id）直接写回
# app/gongkao/index.html。那个属性进了 Vue 的模板编译就炸：SyntaxError: Unexpected identifier 'data'
# → 整页白屏，但所有接口还是 200，看起来像"后端挂了"，其实只是 HTML 脏了。
# 磁盘上剥一次是标准做法（记忆里写过），问题是工具会再写一遍，所以出口这里再兜一层：
# 只在返回 .html 时删掉这一个属性，别的内容一个字都不动。
INJECTED_ATTR = re.compile(r'\s+data-page-node-id="[^"]*"')


def scrub_injected(data, path=None):
    """出口清洗：去掉预览/元素审查面板把渲染后 DOM 写回源文件时留下的 data-page-node-id。

    顺手把清洗结果写回磁盘（自愈）—— 这个注入会反复发生，只在出口删的话下一次 Read/Edit
    还是脏的。写回前比对一次：只有磁盘内容仍是我们读到的这份才写，避免覆盖别处的修改。
    """
    if b"data-page-node-id" not in data:
        return data
    text = data.decode("utf-8", "surrogateescape")
    cleaned = INJECTED_ATTR.sub("", text)
    out = cleaned.encode("utf-8", "surrogateescape")
    logger.warning("index.html 被写脏（含 data-page-node-id），已清洗：%d → %d 字节",
                   len(data), len(out))
    if path:
        try:
            with open(path, "rb") as f:
                if f.read() == data:
                    with open(path, "wb") as f:
                        f.write(out)
                    logger.warning("  已把清洗结果写回磁盘：%s", path)
                else:
                    logger.warning("  磁盘内容已变（另一处写过），跳过回写：%s", path)
        except OSError as e:                                  # noqa: BLE001
            logger.warning("  回写失败（不影响本次响应）: %s", e)
    return out


def _scrub_watch(interval=15):
    """后台兜底：预览/元素审查面板会在页面每次重载后把渲染后的 DOM 写回 index.html。

    出口清洗只在「有请求」时才生效，脏文件可能一直躺在盘上等着被编辑工具读到 → 再挂一个
    15 秒轮询，发现就按同一套规则洗掉。只动本应用的 .html，且仅在命中注入特征时写。
    """
    try:
        names = [n for n in os.listdir(APP_FRONTEND) if n.endswith((".html", ".htm"))]
    except OSError:
        return
    while True:
        time.sleep(interval)
        for name in names:
            p = os.path.join(APP_FRONTEND, name)
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            if b"data-page-node-id" in data:
                scrub_injected(data, p)


def _dispatch(method, path, params, body):
    if method == "GET" and path == "/api/health":
        return api_health()
    if method == "GET" and path == "/api/status":
        return api_status()
    if method == "GET" and path == "/api/stats":
        return api_stats()
    if method == "GET" and path == "/api/options":
        return api_options()
    if method == "GET" and path == "/api/profile":
        return api_profile_get()
    if method == "POST" and path == "/api/profile":
        return api_profile_save(body)
    if method == "GET" and path == "/api/regform":
        return RS.load()
    if method == "POST" and path == "/api/regform":
        return api_regform_save(body)
    if method == "GET" and path == "/api/write/options":
        return api_write_options()
    if method == "POST" and path == "/api/write/generate":
        return api_write_generate(body)
    if method == "GET" and path == "/api/catalog":
        return api_catalog()
    if method == "POST" and path == "/api/match":
        return api_match(body)
    if method == "GET" and path == "/api/match/last":
        return api_match_last()
    if method == "POST" and path == "/api/value":
        return api_value(body)
    if method == "GET" and path == "/api/value/last":
        return api_value_last()
    if method == "GET" and path == "/api/cost":
        return api_cost()
    if method == "GET" and path == "/api/history":
        return api_history(params)
    if method == "POST" and path == "/api/history":
        return api_history(params, body)
    if method == "GET" and path == "/api/jobs":
        return api_jobs(params)
    if method == "GET" and path == "/api/job":
        return api_job(params)
    if method == "GET" and path == "/api/enroll":
        return api_enroll(params)
    if method == "POST" and path == "/api/enroll/batch":
        return api_enroll_batch(body)
    # —— 备考模块 ——
    if method == "GET" and path == "/api/study/status":
        return api_study_status()
    if method == "GET" and path == "/api/study/scorelines":
        return SE.scorelines(params.get("region") or "北京")
    if method == "GET" and path == "/api/study/interview/summary":
        return SE.interview_summary()
    if method == "GET" and path == "/api/study/interview/bj":
        return SE.interview_bj(params.get("year") or "", params.get("level") or "",
                               params.get("q") or "", params.get("page") or 1,
                               params.get("size") or 30)
    if method == "GET" and path == "/api/study/interview/gk":
        return SE.interview_gk(params.get("q") or "", params.get("sort") or "score",
                               params.get("page") or 1, params.get("size") or 30)
    if method == "GET" and path == "/api/study/fenbi/positions":
        return SE.fenbi_bj(params.get("q") or "", params.get("system") or "",
                           params.get("sort") or "approved", params.get("page") or 1,
                           params.get("size") or 30)
    if method == "GET" and path == "/api/study/fenbi/systems":
        return SE.fenbi_systems(params.get("q") or "", params.get("order") or "positions")
    if method == "GET" and path == "/api/study/materials":
        return api_study_materials(params)
    if method == "GET" and path == "/api/study/material":
        return api_study_material(params)
    if method == "GET" and path == "/api/study/quiz":
        return api_study_quiz(params)
    if method == "POST" and path == "/api/study/answer":
        return api_study_answer(body)
    if method == "GET" and path == "/api/study/wrong":
        return api_study_wrong(params)
    if method == "GET" and path == "/api/study/mocks":
        return SE.list_mocks()
    if method == "GET" and path == "/api/study/zhenti":
        return SE.list_zhenti()
    if method == "GET" and path == "/api/study/forecast":
        return SE.forecast()
    if method == "GET" and path == "/api/study/zhenti/shenlun":
        return SE.list_shenlun_zhenti()
    if method == "GET" and path == "/api/study/zhenti/shenlun/paper":
        return SE.get_shenlun_zhenti_paper(params.get("id") or "")
    if method == "GET" and path == "/api/study/zhenti/paper":
        return SE.get_zhenti_paper(params.get("id") or "")
    if method == "GET" and path == "/api/study/types":
        return SE.type_overview()
    if method == "GET" and path == "/api/study/bank":
        return SE.bank_index()
    if method == "GET" and path == "/api/study/question":
        return SE.bank_question(params.get("id") or "")
    if method == "GET" and path == "/api/study/mock":
        return api_study_mock(params)
    if method == "GET" and path == "/api/study/mock/module":
        return SE.mock_module_detail(params.get("id") or "", params.get("module") or "")
    if method == "POST" and path == "/api/study/mock/import":
        return api_study_mock_import(body)
    if method == "GET" and path == "/api/study/mock/similar":
        return api_study_mock_similar(params)
    if method == "GET" and path == "/api/study/topic":
        return api_study_topic(params)
    if method == "POST" and path == "/api/study/steps":
        return api_study_steps(body)
    if method == "POST" and path == "/api/study/wrong/remove":
        return SE.remove_wrong((body or {}).get("id"))
    if method == "GET" and path == "/api/study/note":
        return SE.note_get(params.get("id") or "")
    if method == "POST" and path == "/api/study/note":
        return SE.note_save((body or {}).get("id"), (body or {}).get("text"))
    if method == "POST" and path == "/api/study/reset":
        return SE.reset_progress()
    if method == "GET" and path == "/api/study/plan":
        return SE.get_plan()
    if method == "POST" and path == "/api/study/plan":
        return api_study_plan_save(body)
    if method == "GET" and path == "/api/study/stats":
        return SE.stats(params.get("days") or 14)
    if method == "GET" and path == "/api/study/sync":
        return {"ok": True, "task": SE.sync_status()}
    if method == "POST" and path == "/api/study/sync":
        return api_study_sync(body)

    # ---- 申论 ----
    if method == "GET" and path == "/api/shenlun/status":
        return api_shenlun_status()
    if method == "GET" and path == "/api/shenlun/essays":
        return api_shenlun_essays(params)
    if method == "GET" and path == "/api/shenlun/essay":
        return api_shenlun_essay(params)
    if method == "GET" and path == "/api/shenlun/themes":
        return SL.themes()
    if method == "GET" and path == "/api/shenlun/quotes":
        return api_shenlun_quotes(params)
    if method == "GET" and path == "/api/shenlun/papers":
        return api_shenlun_papers(params)
    if method == "GET" and path == "/api/shenlun/paper":
        return api_shenlun_paper(params)
    if method == "GET" and path == "/api/shenlun/question":
        return api_shenlun_question(params)
    if method == "GET" and path == "/api/shenlun/quiz":
        return api_shenlun_quiz(params)
    if method == "GET" and path == "/api/shenlun/types":
        return SL.types()
    if method == "GET" and path == "/api/shenlun/drafts":
        return SL.list_drafts()
    if method == "POST" and path == "/api/shenlun/draft":
        return api_shenlun_draft_save(body)
    if method == "POST" and path == "/api/shenlun/review":
        return api_shenlun_review(body)
    if method == "GET" and path == "/api/shenlun/sync":
        return {"ok": True, "task": SL.sync_status()}
    if method == "POST" and path == "/api/shenlun/sync":
        return api_shenlun_sync(body)

    # ---- 省考（京津鲁苏浙） ----
    if method == "GET" and path == "/api/shiye/summary":
        return api_shiye_summary()
    if method == "POST" and path == "/api/shiye/match":
        return api_shiye_match(body)
    if method == "GET" and path == "/api/shiye/job":
        return api_shiye_job(params)
    if method == "GET" and path == "/api/shiye/timeline":
        return api_shiye_timeline(params)
    if method == "GET" and path == "/api/province/list":
        return api_province_list()
    if method == "POST" and path == "/api/province/match":
        return api_province_match(body)
    if method == "GET" and path == "/api/province/last":
        return api_province_last(params)
    if method == "GET" and path == "/api/province/jobs":
        return api_province_jobs(params)
    if method == "GET" and path == "/api/province/job":
        return api_province_job(params)
    if method == "GET" and path == "/api/province/table":
        return api_province_table(params)

    # ---- 考试时间线 ----
    if method == "GET" and path == "/api/schedule":
        return api_schedule(params)

    # ---- 证明材料库（本机目录索引，不搬文件） ----
    if method == "GET" and path == "/api/proof/list":
        return api_proof_list(params)
    if method == "GET" and path == "/api/proof/open":
        return api_proof_open(params)
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "GongKao/0.1"
    protocol_version = "HTTP/1.1"

    def _send(self, code, ctype, payload):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, code, obj):
        self._send(code, "application/json; charset=utf-8", obj)

    def _export_csv(self, params):
        """导出下载：Content-Disposition=attachment，前端 <a download> 直接落盘。"""
        profile, _src = current_profile()
        if not profile:
            return self._send_json(200, {"ok": False, "detail": "尚无画像，请先在「我的」页填写并保存"})
        if not positions_ready():
            return self._send_json(200, {"ok": False, "detail": "职位表未导入"})
        scope = "all" if (params.get("scope") or "").lower() == "all" else "intent"
        try:
            out = build_export(profile, load_jobs(), scope)
        except M.ProfileError as e:
            return self._send_json(200, {"ok": False, "detail": str(e)})
        if out["count"] == 0:
            return self._send_json(200, {"ok": False, "detail": "没有符合条件的岗位可导出（试试 scope=all）"})
        data = out["text"].encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition",
                         "attachment; filename=\"export.csv\"; filename*=UTF-8''"
                         + urllib.parse.quote(out["filename"]))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        logger.info("导出 %s：%d 条 → %s", scope, out["count"], out["filename"])

    def _safe_join(self, rel):
        rel = urllib.parse.unquote(rel).lstrip("/")
        if not rel:
            rel = "index.html"
        target = os.path.normpath(os.path.join(APP_FRONTEND, rel))
        if os.path.commonpath([target, APP_FRONTEND]) != APP_FRONTEND:
            return None
        return target

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send_json(400, {"ok": False, "detail": "请求体不是合法 JSON"})

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if self.command == "GET" and path == "/api/study/zhenti/img":
            name = (params.get("name") or "").replace("\\", "/")
            base = os.path.normpath(SE.ZT_IMG_DIR)
            target = os.path.normpath(os.path.join(base, name))
            if (not name.lower().endswith(".png") or not target.startswith(base + os.sep)
                    or not os.path.isfile(target)):
                return self._send_json(404, {"ok": False, "detail": "图片不存在"})
            with open(target, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if self.command == "GET" and path == "/api/study/zhenti/pdf":
            name = os.path.basename(params.get("name") or "")
            base = os.path.normpath(SE.ZT_PDF_DIR)
            target = os.path.normpath(os.path.join(base, name))
            if (not name.lower().endswith(".pdf") or os.path.dirname(target) != base
                    or not os.path.isfile(target)):
                return self._send_json(404, {"ok": False, "detail": "PDF 不存在"})
            with open(target, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition",
                             "inline; filename=\"zhenti.pdf\"; filename*=UTF-8''"
                             + urllib.parse.quote(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if self.command == "GET" and path == "/api/export.csv":
            try:
                return self._export_csv(params)
            except Exception as e:                              # noqa: BLE001
                logger.exception("导出失败")
                return self._send_json(500, {"ok": False, "detail": "导出失败: %s" % e})

        if self.command == "GET" and path in ("/api/report", "/api/report.html"):
            try:
                data, name, err = build_report(params)
            except Exception as e:                              # noqa: BLE001
                logger.exception("生成报告失败")
                return self._send_json(500, {"ok": False, "detail": "生成报告失败: %s" % e})
            if err:
                return self._send_json(200, {"ok": False, "detail": err})
            inline = (params.get("inline") or "").lower() in ("1", "true", "yes")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if not inline:
                self.send_header("Content-Disposition",
                                 "attachment; filename=\"report.html\"; filename*=UTF-8''"
                                 + urllib.parse.quote(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            logger.info("报告：%d KB（inline=%s）", len(data) // 1024, inline)
            return

        try:
            result = _dispatch(self.command, path, params, body)
        except Exception as e:                                  # noqa: BLE001
            logger.exception("接口异常: %s %s", self.command, path)
            return self._send_json(500, {"ok": False, "detail": "内部错误: %s" % e})
        if result is not None:
            return self._send_json(200, result)

        target = self._safe_join(path)
        if not target or not os.path.isfile(target):
            return self._send_json(404, {"ok": False, "detail": "not found"})
        with open(target, "rb") as f:
            data = f.read()
        ext = os.path.splitext(target)[1].lower()
        if ext in (".html", ".htm"):
            data = scrub_injected(data, target)
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):
        pass


def main():
    os.chdir(BASE)
    os.makedirs(DATA_DIR, exist_ok=True)
    logger.info("公考助手服务启动: http://127.0.0.1:%d", PORT)
    logger.info("  职位表: %s（%s）", "已导入" if positions_ready() else "未导入", M.jobs_path())
    logger.info("  专业目录: %s", "已生成" if catalog_ready() else "未生成")
    logger.info("  历史分数线: %s", "已导入" if os.path.isfile(V.HISTORY_PATH) else "未导入")

    def _warm():
        try:
            info = V.warmup()
            logger.info("预热完成 %.2fs（岗位 %s / 历史 %s 条；含索引 %.2fs）",
                        info["total_s"], info["jobs"], info["history"], info["index_s"])
        except Exception as e:                                 # noqa: BLE001
            logger.warning("预热失败（不影响使用，首屏会慢）: %s", e)

    threading.Thread(target=_warm, name="warmup", daemon=True).start()
    threading.Thread(target=_scrub_watch, name="scrub-watch", daemon=True).start()

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
