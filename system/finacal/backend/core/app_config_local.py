# -*- coding: utf-8 -*-
"""本地配置（含凭据，已在仓库根 .gitignore 中显式忽略，不会提交到版本库）。

如需改用环境变量，可在系统/进程环境变量中设置同名变量，优先级高于本文件：
  FEISHU_WEBHOOK_URL  飞书群机器人 webhook
  FEISHU_SECRET       飞书签名密钥（开启签名校验时填）
  WECHAT_WEBHOOK_URL  企业微信群机器人 webhook
  WECHAT_CORPID / WECHAT_AGENTID / WECHAT_CORPSECRET  企业微信应用
"""

# 飞书群机器人 Webhook（用户于 2026-08-11 提供）
FEISHU_WEBHOOK_URL = "https://open.feishu.cn/open-apis/bot/v2/hook/cb301cca-ede8-4401-a99f-b2440972481c"

# 若飞书机器人开启了"签名校验"，把下方 Secret 填上；否则留空
FEISHU_SECRET = ""

# 企业微信（按需填写，可选）
WECHAT_WEBHOOK_URL = ""
WECHAT_CORPID = ""
WECHAT_AGENTID = ""
WECHAT_CORPSECRET = ""

# 小石量化专家（用户本人授权的可信只读金融数据源，2026-09-03 接入）
XIAOSHI_API_BASE = "https://api.shizixi.com"
XIAOSHI_API_KEY = "xs_live_5GfLveoGPypRuvms1lopcuK7WFuoUC0iP_HalbQ4e9g"
