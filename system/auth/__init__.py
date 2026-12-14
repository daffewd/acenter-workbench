# 鉴权中心：用户/会话/登录日志（data/auth/auth.db）。
# server.py 以 Blueprint 注册 auth_api.bp（前缀 /api/auth），网关鉴权在
# server.py 的 _auth_guard 里做；本包不含独立服务进程。
