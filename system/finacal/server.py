# -*- coding: utf-8 -*-
"""
金融看板 · 工作台内建版启动器（2026-09-01 完整迁移，仿 media 方式）。
- 后端代码：system/finacal/backend/（原 personal/finacal 的 app.py / core / routes /
  scripts / -finance-news-scraper-main 原样复制，原文件内容零改动，仅存放位置迁入仓库）
- 前端：app/finacal/（index.html + static/，原 personal/finacal 的前端入口与静态资源）
- 数据库：data/finacal/（Junction 回指 personal/finacal/data —— stock_wealth.db 有 4.4GB，
  不做搬移，等原 :57777 服务停掉后可直接搬进来、只换这一个 Junction）
- 端口：58006（工作台入口）；原 personal/finacal:57777 不再由工作台拉起
运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import os
import sys
import threading
import time

from flask import send_from_directory

_T0 = time.time()


def _mark(msg):
    """启动阶段计时打点。

    为什么要有这个：历史上只留下一句"启动约 45 秒"，但没人说得清时间花在
    模块导入 / init_db / QMT 探测哪一步。拆开打点后，下次看日志就能直接定位。
    """
    print("[boot] %-26s +%.1fs" % (msg, time.time() - _T0), flush=True)

HERE = os.path.dirname(os.path.abspath(__file__))            # system/finacal
ROOT = os.path.dirname(os.path.dirname(HERE))                # gongzuotai
BACKEND = os.path.join(HERE, "backend")                      # 复制进来的原后端
FRONTEND = os.path.join(ROOT, "app", "finacal")              # 前端目录
PORT = 58006

sys.path.insert(0, BACKEND)
os.chdir(BACKEND)                    # 原后端习惯以项目根为工作目录（脚本、相对资源）

# LLM 调用已收口到工作台：后端目录下自带 llm_client.py，读 data/setting/llm.json 的
# apps.finacal（设置 → 模型配置 → 应用模型分配），不再依赖 personal/control_center。

import app as finacal_app            # noqa: E402  原后端模块（导入即完成全部路由注册）

_mark("模块导入")

app = finacal_app.app

# GET /identity：把工作台登录态（Cookie wb_session）暴露给前端，见 system/_shared/wb_identity.py。
# 失败只打一行日志，绝不影响看板本身启动。
try:
    sys.path.insert(0, os.path.join(ROOT, "system", "_shared"))
    from wb_identity import register as _register_identity   # noqa: E402
    _register_identity(app)
except Exception as _ident_err:                              # noqa: BLE001
    print("[identity] 未启用：%s" % _ident_err, flush=True)

# 前端已迁入 app/finacal：原后端这两个路由用 send_from_directory 的相对目录，
# Flask 会按 root_path（= 后端目录）解析，前端搬走后就找不着了。
# 这里只替换已注册 endpoint 的视图函数、指向新位置，原后端代码一行不改。
_VIEWS = app.view_functions


def _no_cache(resp):
    """静态资源统一 no-cache。

    为什么必须：前端是 ES module，模块之间互相 import 的路径带不了 ?v= 版本号，
    浏览器对 .js 走的是启发式缓存（10% (now - Last-Modified)，可能几小时）。
    后果是改完前端用户那边跑的还是旧 JS——踩过：持仓明细新加的 AI 按钮点了没反应，
    排查半天发现是缓存。no-cache 不是不缓存，是每次带 ETag 回来校验，没变就 304。
    """
    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


if "market.index" in _VIEWS:
    _VIEWS["market.index"] = lambda: _no_cache(
        send_from_directory(FRONTEND, "index.html"))
else:                                                        # pragma: no cover
    print("[warn] 未找到 market.index，首页可能仍指向后端目录")
if "send_static" in _VIEWS:
    _VIEWS["send_static"] = lambda path: _no_cache(
        send_from_directory(os.path.join(FRONTEND, "static"), path))


def _probe_qmt_async():
    """QMT 网关探测放到后台线程，不再占用启动关键路径。

    为什么这么改：qmt_client.start() 本质是一次 TCP ping（timeout=3）。网关不在时，
    连接被拒几乎瞬间返回，但主机不可达要等满 3 秒——这段等待对首屏毫无价值，
    却卡在启动序列里。网关状态本来就是按需查询的（qmt_client.is_started()），
    晚几秒知道结果不影响任何功能。
    """
    def _worker():
        try:
            if finacal_app.qmt_client.start():
                print("[OK] QMT 网关已启动", flush=True)
            else:
                print("[WARN] QMT 网关未启动: %s" % finacal_app.qmt_client.last_error(), flush=True)
        except Exception as exc:
            print("[WARN] QMT 网关异常:", exc, flush=True)
        finally:
            _mark("QMT 探测结束")

    threading.Thread(target=_worker, name="qmt-probe", daemon=True).start()


def _start_em_guard():
    """东财登录态守卫：每天 18:00 校验一次，失效自动拉起客户端续会话。

    为什么放在 server.py 而不是 blueprint：它是后端自己的定时职责，和路由无关；
    起一条 daemon 线程就行（内部有 120s 启动宽限，不和 init_db / OCR 预热抢资源）。
    逻辑见 backend/core/em_session_guard.py。
    """
    try:
        from core import em_session_guard
        em_session_guard.start()
        print("[OK] 东财登录态守卫已启动（每天 %02d:%02d 校验）"
              % (em_session_guard.DAILY_HOUR, em_session_guard.DAILY_MINUTE), flush=True)
    except Exception as exc:                     # noqa: BLE001
        print("[WARN] 东财登录态守卫启动失败:", exc, flush=True)
    # 补录线程：登录态掉线那几天没抓到的收益，会话恢复后自动补（每小时看一次）
    try:
        from core import em_store
        em_store.start_backfill()
        print("[OK] 东财收益补录线程已启动（每小时检查缺口）", flush=True)
    except Exception as exc:                     # noqa: BLE001
        print("[WARN] 东财收益补录线程启动失败:", exc, flush=True)


def _run_original_init():
    """复制件以模块方式导入，原 app.py 的 __main__ 块不执行；这里按其启动序列显式补齐。

    init_db() 建表（幂等，已存在则跳过）。QMT 网关探测已移出关键路径，见 _probe_qmt_async()。
    """
    finacal_app.init_db()
    _mark("init_db 完成")
    _probe_qmt_async()
    _start_em_guard()


if __name__ == "__main__":
    _run_original_init()
    print("金融看板（工作台内建版）: http://127.0.0.1:%d" % PORT)
    _mark("开始监听")
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True, use_reloader=False)
