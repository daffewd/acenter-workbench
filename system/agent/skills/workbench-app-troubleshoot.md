---
name: workbench-app-troubleshoot
description: 工作台应用打不开、点击无反应、图标丢失、程序坞不显示时的排查步骤
when: 应用打不开, 点击没反应, 图标丢失, 程序坞, 启动面板, 离线, 端口
tags: 应用, 排查, 工作台
---

## 排查顺序（从便宜到贵）

1. `apps.status` 看目标应用是否在监听：`ok:true` 但 `listening:false` 就是没起来。
2. 主进程是否活着：`http://127.0.0.1:58990/api/health` 返回 200。
3. 端口被占：`Get-NetTCPConnection -LocalPort <port> -State Listen` 的 OwningProcess 是否为旧进程。
4. 前端打不开但后端正常：
   - 程序坞只是快捷方式，条目被移除不应拦截打开（历史 bug：`onDockClick` 里提前 return）。
   - 图标 404 会让卡片回落 emoji，检查 `static/icons/<id>.svg` 是否存在。
5. 卡片整屏空白：`/api/widgets/apps` 失败时前端会保留旧卡并退避重试，看是否有「卡片加载失败 · 点此重试」。

## 常见结论
- `internal:true` 的服务（datahub/scheduler/ingest/ops/crossborder）本来就不在程序坞和启动面板，属于正常。
- 改了前端 js 记得升 `?v=` 版本号，否则浏览器缓存不生效。
