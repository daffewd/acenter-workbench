# -*- coding: utf-8 -*-
# Loaded after core.py. Keep this migrated app scoped to the discovery platforms below.

# 发现抓取：国内平台 + 原有 5 个海外平台（都已有对应提取器）
TARGET_PLATFORMS = ("xiaohongshu", "toutiao", "bilibili", "reddit", "tiktok", "instagram", "x", "product_hunt")

# 账号管理台支持更多海外媒体（只影响账号登记/筛选/打开登录页，不参与发现抓取）
# 顺序即前端筛选栏的展示顺序
ACCOUNT_PLATFORMS = TARGET_PLATFORMS + (
    "youtube",
    "facebook",
    "linkedin",
    "threads",
    "medium",
    # 国内：还没接抓取，先支持账号登记 / 扫码登录
    "douyin",
    "weibo",
    "douban",
)


def _scope_dict(value, keys=None):
    keys = keys or ACCOUNT_PLATFORMS
    return {key: value[key] for key in keys if key in value}


PLATFORM_NAMES = _scope_dict(PLATFORM_NAMES)
PLATFORM_GROUPS = _scope_dict(PLATFORM_GROUPS)
PLATFORM_LOGIN_URLS = _scope_dict(PLATFORM_LOGIN_URLS)
PLATFORM_ICON_URLS = {key: "/assets/platforms/%s.svg" % key for key in ACCOUNT_PLATFORMS}
PLATFORM_CREATOR_URLS = _scope_dict(PLATFORM_CREATOR_URLS)
# 发现抓取仍只放开 TARGET_PLATFORMS，避免前端多出抓不到的入口
PLATFORM_DISCOVERY_URLS = _scope_dict(PLATFORM_DISCOVERY_URLS, TARGET_PLATFORMS)
