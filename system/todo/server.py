# -*- coding: utf-8 -*-
"""
待办事项应用 · 独立服务入口
- 与工作台完全解耦：独立进程、独立端口（58004），可从工作台 设置 → 应用管理 启停
- 前端：app/todo/（Vue 3，本服务直接托管）
- 后端：todo_api.py 蓝图（/bootstrap、/tasks、/goals、/plans、/dailies …）
- 数据：gongzuotai/data/todo/todo.db
运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import os
import sys

from flask import Flask, jsonify, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))                    # system/todo
ROOT = os.path.dirname(os.path.dirname(BASE))                        # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "todo")                     # 前端目录
PORT = 58004

sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(ROOT, "system", "_shared"))
from todo_api import bp as todo_bp  # noqa: E402
from todo_notify import ensure_worker as ensure_notify_worker  # noqa: E402
from wb_identity import register as register_identity  # noqa: E402

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False
app.register_blueprint(todo_bp)
# GET /identity：侧栏用户卡显示「当前是谁」（读工作台 wb_session，见 system/_shared/wb_identity.py）
register_identity(app)

# 每日待办提醒：到点把「逾期 + 今日到期」汇总投给通知中枢（飞书/桌面由中枢决定）
ensure_notify_worker()


@app.route("/api/health")
def health():
    return jsonify({"ok": True, "app": "todo"})


@app.route("/")
def index():
    return send_from_directory(APP_FRONTEND, "index.html")


@app.route("/<path:fname>")
def files(fname):
    return send_from_directory(APP_FRONTEND, fname)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
