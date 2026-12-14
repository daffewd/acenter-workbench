# app/setting（规划中）

设置应用的前端目录。当前设置界面内嵌在工作台外壳（`static/dock.js` 的设置窗口，macOS 风格侧栏 + 分组列表）。

后续迁移计划：随 `system/setting` 后端就位后，把设置界面改造为 Vue 单页
（风格与其他内建应用一致，遵循仓库级 iOS 风格规范），经 `/app/setting/` 托管；
工作台 Dock 的设置图标届时改为打开该页面窗口。
