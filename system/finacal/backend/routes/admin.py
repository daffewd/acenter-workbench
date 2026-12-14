"""管理后台与运行状态路由。

本模块保存配置、告警日志、API 调用统计等低耦合接口。通过依赖注入读取
app.py 里的数据库连接、缓存和统计对象，保证拆分 Blueprint 时不改变现有行为。
"""

import time

from flask import Blueprint, jsonify, request


def create_admin_blueprint(deps):
    """创建管理后台 Blueprint。

    当前阶段只拆路由层，后续可以把配置读写、告警日志查询、统计聚合继续下沉到
    services/admin.py 或 repositories/config.py。
    """
    admin_bp = Blueprint('admin', __name__)

    # 依赖由 app.py 注入，避免路由模块直接 import 主应用导致循环依赖。
    get_db = deps['get_db']
    api_stats = deps['api_stats']
    cache = deps['cache']
    stats_lock = deps['stats_lock']

    @admin_bp.route('/api/admin/config', methods=['GET', 'POST'])
    def api_admin_config():
        """读取或更新用户配置。

        POST 只更新请求体中出现的字段；GET 返回配置时会移除 smtp_pass，避免前端
        或日志里暴露 SMTP 密码。
        """
        conn = get_db()
        c = conn.cursor()
        if request.method == 'POST':
            req = request.get_json() or {}
            fields = []
            values = []
            for key in ['email', 'smtp_host', 'smtp_port', 'smtp_user', 'smtp_pass',
                        'alert_up_pct', 'alert_down_pct', 'alert_cooldown_min']:
                if key in req:
                    fields.append(f"{key}=?")
                    values.append(req[key])
            if fields:
                values.append(1)
                c.execute(f"UPDATE user_config SET {','.join(fields)} WHERE id=?", values)
                conn.commit()
        c.execute("SELECT * FROM user_config WHERE id=1")
        row = c.fetchone()
        conn.close()
        if row:
            data = dict(row)
            data.pop('smtp_pass', None)
        else:
            data = {}
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @admin_bp.route('/api/admin/alert_log')
    def api_alert_log():
        """返回最近告警日志，供管理页展示。"""
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM alert_log ORDER BY id DESC LIMIT 50")
        rows = c.fetchall()
        conn.close()
        data = [dict(row) for row in rows]
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @admin_bp.route('/api/stats')
    def api_stats_route():
        """返回外部 API 调用统计和缓存年龄。"""
        now_ts = time.time()
        with stats_lock:
            per_min = sum(1 for ts in api_stats['minute_log'] if now_ts - ts <= 60)
            per_5min = len(api_stats['minute_log'])
            last_ok = api_stats['last_success']
            last_fail = api_stats['last_fail']
            total = api_stats['total_today']
            fail_count = api_stats['fail_count']

        cache_info = {}
        for key, (ts, _) in list(cache.items()):
            cache_info[key] = round(now_ts - ts, 1)

        return jsonify({
            "code": 0, "msg": "ok",
            "data": {
                "today": api_stats['date'],
                "total_today": total,
                "fail_today": fail_count,
                "per_min": per_min,
                "per_5min": per_5min,
                "last_success_ago": round(now_ts - last_ok, 0) if last_ok else None,
                "last_fail_ago": round(now_ts - last_fail, 0) if last_fail else None,
                "cache_ages": cache_info,
            }
        })

    return admin_bp
