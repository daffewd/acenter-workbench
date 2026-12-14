# system/setting — 设置应用后端

设置相关接口的原生实现（原控制中台 LLM 配置与 Logo 库已迁入，控制中台已下线）。

## 数据（data/setting/）

- `llm.json` —— LLM provider 配置：`default_provider` + 各 provider 的 `base_url` / `api_key` / `model`。
  在 设置 → 模型配置 切换默认模型会写回此文件（持久化）。
- `icons/` —— 统一图标库（迁自 `personal/common/icons`，含 `_manifest.json` 分类清单）。

## 接口（前缀 /api/setting）

| 路由 | 说明 |
|------|------|
| `GET  /llm` | provider 配置（Key 掩码）+ 各 provider 可用模型清单（免费/付费/场景） |
| `POST /llm/test` | 对指定 provider 发一次真实 chat/completions 连通性测试 |
| `POST /llm/model` | 切换 provider 默认模型（写入 llm.json） |
| `GET  /icons` | Logo 库清单（key/label/分类，url 指向 `/api/setting/res/<file>`） |
| `GET  /res/<file>` | 图标文件 |

LLM 调用为 OpenAI 兼容 `/chat/completions`，纯标准库 urllib 实现，无第三方依赖。
模型名大小写敏感，可用清单见本文件 `PROVIDER_MODELS`。

## 后续

设置前端当前仍内嵌于工作台外壳（`static/dock.js`），Vue 化后迁入 `app/setting/`。
