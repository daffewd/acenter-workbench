# -*- coding: utf-8 -*-
"""
媒体发帖平台 · 工作台内建版启动器（2026-08-30 完整迁移，仿 todo 方式）。
- 后端代码：system/media/backend/（原 personal/media/app/backend 原样复制，
  其中 data 目录以 Junction 指向 gongzuotai/data/media，frontend 以 Junction 指向 app/media
  ——原文件内容零改动，仅存放位置迁入仓库）
- 前端：app/media/（原版「社交媒体中心」页面，由原后端自身路由托管）
- 数据库：data/media/media_publisher.db（2026-08-30 随数据目录整体迁入，含浏览器登录态）
- 端口：58005（工作台入口）；原 personal/media/:8899 已停用，平台内为唯一入口
运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))            # system/media
BACKEND = os.path.join(HERE, "backend")                      # 复制进来的原后端
PORT = 58005

sys.path.insert(0, BACKEND)
os.chdir(BACKEND)                    # 原后端按相对路径访问 数据/规则/素材/newsnow（均经 Junction 落位）

# 原后端会从兄弟项目 control_center 加载 llm_client（GLM 调用封装）；
# 复制件的三级相对路径已变化，这里按当前仓库位置补回真实路径。
sys.path.insert(0, os.path.normpath(os.path.join(
    HERE, "..", "..", "..", "personal", "control_center")))

import server as media_server        # noqa: E402  原后端模块（导入即完成全部路由注册）

app = media_server.app

# 复制件以模块方式导入，原后端 __main__ 块不执行；
# 这里按其启动序列显式补齐：建库、加载配置（LLM 收口下发值在此生效）、后台任务
def _run_original_init():
    media_server.init_db()
    media_server.load_settings()
    for name, fn in (("自动入队调度", media_server.start_auto_enqueue_scheduler),
                     ("每日流水线调度", media_server.start_daily_pipeline_scheduler),
                     ("风格中心定时发布", media_server.start_style_schedule_scheduler),
                     ("NewsNow 预热", media_server.start_newsnow_warmup),
                     ("NewsNow 源预热", media_server.start_newsnow_sources_warmup),
                     ("指标自动同步", media_server.start_analytics_auto_sync),
                     ("小红书收藏同步调度", media_server.start_xhs_fav_scheduler),
                     ("小红书登录看门狗", media_server.start_xhs_fav_login_watchdog)):
        try:
            fn()
        except Exception as exc:
            print("[warn] %s 启动失败:" % name, exc)
    # 启动时清一遍重复的生成草稿（历史入口缺去重攒下的残留，幂等）
    try:
        result = media_server.dedupe_generated_articles()
        if result.get("removed") or result.get("queue_cancelled"):
            print("[info] 生成稿去重: 删除草稿 %d 篇、取消重复队列项 %d 条"
                  % (result.get("removed") or 0, result.get("queue_cancelled") or 0))
    except Exception as exc:
        print("[warn] 生成稿去重失败:", exc)

if __name__ == "__main__":
    _run_original_init()
    print("媒体发帖平台（工作台内建版）: http://127.0.0.1:%d" % PORT)
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
