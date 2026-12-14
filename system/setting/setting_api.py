# -*- coding: utf-8 -*-
"""
设置应用后端（接管原控制中台的 LLM 配置与 Logo 库，控制中台已下线）。
- LLM 配置：data/setting/llm.json（provider / Key / 默认模型），切换模型持久化保存
- Logo 库：data/setting/icons/（从 personal/common/icons 迁移，含 _manifest.json）
- 挂载：server.py 以 Blueprint 注册，路由前缀 /api/setting；图标文件走 /api/setting/res/<file>
"""
import os
import re
import sys
import json
import time
import shutil
import ctypes
import subprocess
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Blueprint, jsonify, request, send_from_directory

from . import llm_usage                     # 用量埋点 / 聚合（sqlite，见同目录 llm_usage.py）

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SETTING_DIR = os.path.join(BASE_DIR, "data", "setting")
LLM_CFG = os.path.join(SETTING_DIR, "llm.json")
BENCH_CFG = os.path.join(SETTING_DIR, "llm_bench.json")
ICON_DIR = os.path.join(SETTING_DIR, "icons")

DEFAULT_TIMEOUT = 30

# 出网一律直连：本机环境带 HTTP_PROXY（Clash 系）。部分上游（tokenharbor 挂在
# Cloudflare 后面）经代理会被直接掐断 TLS（UNEXPECTED_EOF_WHILE_READING，时好时坏）；
# LLM 调用应该和用户脚本同姿势 —— 空 ProxyHandler 完全不读代理。实测同一把 Key
# 同一个模型，直连稳定 200，走代理隔一次断一次。localhost 调用（media 桥接）同理
# 更不能走代理（会被劫持成 502）。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 各 provider 可用模型清单（从控制中台 app.py 原样迁移；模型名大小写敏感）
PROVIDER_MODELS = {
    # bitdeer（api-inference.bitdeer.ai）：/v1/models 一共 60 个，这里只收当前这把 key
    # 真的调得动的（实测：其余 54 个返回 402 insufficient balance，余额为 0 时点了只会红）。
    # free 只按探索页的 FREE 角标标：只有 DeepSeek-V4-Flash 和 Qwen3.8-27B 有角标。
    # 另外 4 个页面没标免费，但余额 0 的情况下也返回 200 并正常出字（没报 402），
    # 说明当前实际能用，所以留在清单里、备注写清楚，不冒充免费。
    # ctx 探不到——超大 max_tokens 只回一句 invalid request，不给数值。
    # 域名挂在 Cloudflare 后面，请求必须带 User-Agent，否则 403 error code 1010。
    "bitdeer": [
        {"name": "deepseek-ai/DeepSeek-V4-Flash", "free": True, "kind": "对话",
         "scenario": "默认主力：页面标 0731，FREE 角标（原价 $0.14/M in、$0.28/M out）"},
        {"name": "deepseek-ai/DeepSeek-V4.1-Flash", "free": True, "kind": "对话",
         "note": "2026-10-26 新收 · 实测 4.3 s",
         "scenario": "V4 Flash 的 4.1 版：出字 4.3 s，比 amd 同款稳（amd 那条三轮全超时）"},
        {"name": "Qwen/Qwen3.8-27B", "free": True, "kind": "对话",
         "scenario": "阿里 Qwen3.8-27B：FREE 角标（原价 $0.35/M in、$2.75/M out）"},
        {"name": "moonshotai/Kimi-K3", "free": False, "kind": "多模态",
         "note": "页面未标免费，余额 0 仍调通",
         "scenario": "Kimi K3：长程编码与工具调用；连通实测 21.9 s"},
        {"name": "deepseek-ai/DeepSeek-V4-Pro", "free": False, "kind": "推理",
         "note": "页面未标免费，余额 0 仍调通",
         "scenario": "DeepSeek V4 Pro：深度推理；连通实测 32.7 s"},
        {"name": "zai-org/GLM-5.3-Flash", "free": False, "kind": "对话",
         "note": "页面未标免费，余额 0 仍调通 · 慢",
         "scenario": "Z.ai GLM-5.3 Flash：thinking 模型，回一句问候也要想很久；连通实测 55.5 s"},
        {"name": "zai-org/GLM-5.3", "free": False, "kind": "推理",
         "note": "页面未标免费，余额 0 仍调通 · 很慢",
         "scenario": "Z.ai GLM-5.3：连通实测 68.1 s，别拿来写正文"},
        # 下面三个 2026-10-26 复核 /v1/models 时才出现，走的是别的接口，没做对话实测：
        {"name": "BAAI/bge-m3", "free": True, "chat": False, "kind": "向量",
         "note": "未实测 · 走 /embeddings",
         "scenario": "BGE-M3 向量模型：语义检索 / RAG，不参与对话测速"},
        {"name": "BAAI/bge-reranker-v2-m3", "free": True, "chat": False, "kind": "重排",
         "note": "未实测 · 走 /rerank",
         "scenario": "BGE Reranker v2 M3：检索结果重排"},
        {"name": "seedream-5.0-lite", "free": True, "chat": False, "kind": "图像",
         "note": "未实测 · 走图像接口",
         "scenario": "Seedream 5.0 Lite：文生图，不参与对话测速"},
    ],
    # bai（api.b.ai）：id 用 GET /v1/models 核对过（2026-09-02），礼物图标=限时免费。
    # out = 实测的 max_tokens 上限（报错原文写的是「max_tokens 范围」，是**输出**上限，
    # 不是上下文窗口，所以没往 ctx 里填；ctx 探不到就留空显示待核对。
    # 2026-10-26 复核 /v1/models（62 个）：新冒出来的 kimi-k3.1-pro / qwen3.8-max /
    # glm-5.3 / deepseek-v4-pro 一律 403 access_denied，hy4-preview / deepseek-v4.1-flash /
    # mimo-v2.6-flash|pro 报 credit insufficient balance，gpt-6-sol / claude-sonnet-5.5 报 429
    # —— 全是付费档，一个都没收（收了点下去只有红灯）。同一天整个渠道直连 10060 超时、
    # 走系统代理 502，属于上游短时不可达，不是 Key 的问题。
    "bai": [
        {"name": "deepseek-v4-flash", "free": True, "kind": "对话",
         "scenario": "默认主力：日常对话、文本生成、代码编写，限时免费"},
        {"name": "deepseek-v4-flash-vision-exp", "free": True, "kind": "视觉", "out": 393216,
         "note": "实验版",
         "scenario": "DeepSeek V4 Flash 的视觉实验版：读图 + 对话，限时免费"},
        {"name": "hy3", "free": True, "kind": "对话",
         "scenario": "Hy3：通用对话，限时免费"},
        {"name": "glm-5.3-flash", "free": True, "kind": "对话", "out": 131072,
         "scenario": "Z.ai GLM-5.3-Flash：快速对话，限时免费"},
        {"name": "qwen3.8-flash", "free": True, "kind": "对话", "out": 131072,
         "scenario": "阿里 Qwen3.8-Flash：中文理解与快速对话，限时免费"},
        {"name": "mimo-v2.5", "free": True, "kind": "对话",
         "note": "实测 503 无可用渠道",
         "scenario": "小米 MiMo-V2.5：限时免费，但上游当前没有可用渠道"},
        {"name": "mimo-v2.5-pro", "free": False, "kind": "推理",
         "note": "账户余额为 0",
         "scenario": "小米 MiMo-V2.5-Pro：付费模型，实测报 insufficient balance，需先充值"},
    ],
    # amd（developer.amd.com.cn Radeon Cloud 的 Public Free Model APIs）。
    # 2026-10-26 用 GET /v1/models 拉全量（15 个）逐个真调核对，结果：
    #   ① 5 个不是对话模型，调了直接 400「is not a chat model」→ 不收：
    #      Clef / d3 / d3-flash / MinerU2.5-Pro（文档解析）/ OmniVoice（TTS）。
    #   ② DeepSeek-V4-Flash-Vision-Exp 已从 /v1/models 消失，MiniCPM5-1B 换成了
    #      MiniCPM5-2B —— 两条老记录同步下线，视觉需求改用 MiniCPM-V-4.7 两个。
    # 另一档 Dedicated Model APIs 要自备额度部署，没收进来。
    # ctx 由报错原文给出（maximum context length / max_model_len / max_completion_tokens），
    # 是**上下文**；MiniCPM-V 两个只吐「最大输出 32768」、ctx 探不到 → 留空标待核对。
    # 速度 = 2026-10-26 多轮实测（同一句问话，含冷启轮）。amd 是动态 worker，
    # 冷启几十秒、热起来 1~4 秒是常态，别拿单次结果判断。
    # label = 展示名。Radeon Cloud 模型库页面把快照版本号拼在名字后面
    # （DeepSeek-V4-Flash-0731 / DeepSeek-V4.1-Flash-1017），但 /v1/models 与
    # chat/completions 只认不带后缀的 id（实测带 -0731/-1017 一律 404 model_not_found），
    # 所以 name 保持真实调用 id 不变，后缀只放进 label 给人看。
    "amd": [
        {"name": "DeepSeek-V4-Flash", "label": "DeepSeek-V4-Flash-0731",
         "free": True, "ctx": 1048576, "kind": "对话",
         "scenario": "当前主力（media / gongkao 在用）：热态 1~2 s；长文实测 22 字/秒且会撞并发限流"},
        {"name": "MiMo-V2.6-Flash", "free": True, "ctx": 1048576, "kind": "对话",
         "scenario": "小米 MiMo V2.6 Flash：1.4~4 s、非 thinking，amd 里速度最均衡的通用模型"},
        {"name": "Qwen3.8-Flash-Next", "free": True, "ctx": 262144, "kind": "对话",
         "note": "原 503 已恢复",
         "scenario": "阿里 Qwen3.8-Flash-Next：2026-10-26 复测恢复可用，1.7~4 s，中文快问快答"},
        {"name": "Qwen3.8-27B", "free": True, "ctx": 262144, "kind": "多模态",
         "scenario": "阿里 Qwen3.8-27B：3.4~4.8 s，自称多模态，中文理解好"},
        {"name": "GLM-5.3-Flash", "free": True, "ctx": 262144, "kind": "对话",
         "note": "限时免费 · 冷启 50~60 s",
         "scenario": "Z.ai GLM-5.3-Flash：动态 worker，冷启 49~60 s，热了 1.5~4 s"},
        {"name": "Gemma-4-31B-IT", "free": True, "ctx": 262144, "kind": "对话",
         "note": "冷启偶发 500，重试即通",
         "scenario": "Gemma 4 31B IT：热态 0.3~2.5 s，编码与 agentic 任务"},
        {"name": "MiniCPM5-2B", "free": True, "ctx": 131072, "kind": "对话",
         "note": "思考过程混在正文里",
         "scenario": "OpenBMB MiniCPM5 2B：0.8~1.4 s 最快；思考不进 reasoning_content，直接写在 content"},
        {"name": "MiniCPM-V-4.7-35B-A3B", "free": True, "out": 32768, "kind": "视觉",
         "note": "别问身份 · 纯文本会卡到超时",
         "scenario": "MiniCPM-V 4.7 35B-A3B：带图提问 0.3~1 s；纯文本 hi 实测 45 s 超时，别当文本模型用"},
        {"name": "MiniCPM-V-4.7-1B", "free": True, "out": 32768, "kind": "视觉",
         "note": "最轻的一档 · 纯文本会卡到超时",
         "scenario": "MiniCPM-V 4.7 1B：带图提问 0.4~3 s；纯文本 hi 实测 45 s 超时；上下文探不到，最大输出 32 K"},
        {"name": "DeepSeek-V4.1-Flash", "label": "DeepSeek-V4.1-Flash-1017",
         "free": True, "ctx": 1048576, "kind": "对话",
         "note": "实测极不稳定，别当主力",
         "scenario": "V4 Flash 的 4.1 版：同日三次 120 s 无响应、一次 31 s 被上游强关，也有 1.1~1.5 s 正常出字的时候"},
    ],
    # 智谱 BigModel（bigmodel.cn）独立渠道；试用模型来自资源包管理页（2026-08-30 核对）。
    # out = 实测 max_tokens 上限（报错写「max_tokens参数非法：限制数值范围」，是**输出**上限，
    # 不是上下文），ctx 探不到就留空。注意 glm-4.6v 与 GLM-4-Flash-250414 没出现在
    # /v1/models 列表里，但实际能调通——这个渠道的模型列表不全，别拿它当白名单。
    # 🔴 2026-10-26 实测：试用资源包 2026-09-13 到期后，清单里 5 个 + /v1/models 新增的
    # glm-5.1/5.2/5.3/5.3-flash/5.3-flashx/glm-5-turbo/glm-4.5/4.6 全部返回
    # 429 code 1113「余额不足或无可用资源包」→ 这个渠道整体不可用，free 全部改成 False。
    # 要恢复得先充值或领新资源包，别在这里加新模型来「试试能不能用」。
    "bigmodel": [
        {"name": "glm-4.7", "free": False, "out": 131072, "kind": "对话",
         "note": "资源包已到期，实测 429",
         "scenario": "需充值：原实名认证 500 万 tokens 资源包（2026-09-13 到期）"},
        {"name": "glm-4.6v", "free": False, "out": 32768, "kind": "视觉",
         "note": "配图审核在用 · 资源包已到期",
         "scenario": "需充值：视觉理解，原 600 万 tokens 资源包（2026-09-13 到期）；thinking 模型，需显式关闭思考"},
        {"name": "glm-4.5-air", "free": False, "out": 98304, "kind": "对话",
         "note": "资源包已到期，实测 429",
         "scenario": "需充值：轻量对话，原 1200 万 tokens 资源包（2026-09-13 到期）"},
        {"name": "GLM-4-Flash-250414", "free": False, "out": 16384, "kind": "对话",
         "note": "资源包已到期，实测 429",
         "scenario": "需充值：Flash 250414（媒体平台原配置）"},
        {"name": "glm-5", "free": False, "out": 131072, "kind": "推理",
         "note": "资源包已到期 · 长文实测 content 为空",
         "scenario": "需充值：专业任务、长文档分析"},
    ],
    # agnes：按官方文档 agnes-ai.com/zh-Hans/docs/<model> 核对（2026-09-01）。
    # 2026-10-26 复核 /v1/models（9 个）：agnes-2.0-flash 确实已下线；新冒出的
    # agnes-3.0-flash 连不通（连续 3 次 TLS 断连：UNEXPECTED_EOF_WHILE_READING），
    # 先收进来标清楚，等它上线；反而 agnes-2.5-pro-alpha 能调通（1.7 s），收回清单。
    # 只有三个文本模型走 /v1/chat/completions；图像走 /v1/images/generations、
    # 视频走异步 POST /v1/videos + GET /agnesapi，所以 chat=False，测速时跳过。
    "agnes": [
        {"name": "agnes-2.5-flash", "free": True, "ctx": 524288, "out": 65536, "kind": "对话",
         "scenario": "默认主力：编码、智能体工作流、工具调用、读图；当前 $0/1M 限免"},
        {"name": "agnes-3.0-flash", "free": True, "ctx": 0, "kind": "对话",
         "note": "实测连不通（TLS 断连）",
         "scenario": "新一代 Flash：2026-10-26 连续 3 次 TLS 断连，暂不可用；上下文待核对"},
        {"name": "agnes-2.5-pro-alpha", "free": False, "ctx": 1048576, "out": 65536, "kind": "推理",
         "note": "Alpha 通道",
         "scenario": "同 Pro 能力；2026-10-26 实测可调通（1.7 s），计费口径未核对"},
        {"name": "agnes-2.5-pro", "free": False, "ctx": 1048576, "out": 65536, "kind": "推理",
         "scenario": "商业化稳定版：工具调用 + 读图 + Reasoning；输入 $0.45/M、输出 $0.90/M"},
        {"name": "agnes-2.5-pro-beta", "free": False, "ctx": 1048576, "out": 65536, "kind": "推理",
         "note": "Beta 通道，比正式版便宜",
         "scenario": "同 Pro 能力；输入 $0.10/M、输出 $0.30/M"},
        {"name": "agnes-image-2.5-flash", "free": True, "chat": False, "kind": "图像",
         "scenario": "最新一代图像：文生图/图生图/多图合成，1K~4K 档位，当前限免（走 /v1/images/generations）"},
        {"name": "agnes-image-2.1-flash", "free": True, "chat": False, "kind": "图像",
         "scenario": "图像生成与编辑，优化高信息密度画面与语义对齐，当前限免"},
        {"name": "agnes-image-2.0-flash", "free": True, "chat": False, "kind": "图像",
         "scenario": "图像生成与编辑基础版：文生图/图生图/风格控制，当前限免"},
        {"name": "agnes-video-2.5-flash", "free": True, "chat": False, "kind": "视频",
         "note": "限时免费",
         "scenario": "视频 2.5 的 Flash 变体：4~12 秒、仅 720P、参考图最多 5 张，当前 $0/秒"},
        {"name": "agnes-video-2.5", "free": False, "chat": False, "kind": "视频",
         "scenario": "文生视频 + 首尾帧 + 图/音/视频参考，4~12 秒；720P $0.025/秒、960P $0.040、2K $0.055"},
        {"name": "agnes-video-v2.0", "free": True, "chat": False, "kind": "视频",
         "scenario": "异步视频生成：文生视频/图生视频/关键帧动画，num_frames 最大 441，当前 $0/秒"},
    ],
    # build.nvidia.com 上标注 Free Endpoint 的模型（2026-09-01 重新核对）。
    # 只保留 integrate.api.nvidia.com/v1/models 真的在服务的 id——build 页面上还有一批
    # 只以 NIM 微服务形式提供（cosmos*、magpie-tts、streampetr、sparsedrive、bevformer、
    # Studio Voice、Background Noise Removal、Active Speaker Detection、paligemma 等），
    # 这些走不了 /chat/completions，列进来只会全红，所以不收。
    # ctx = 实测上下文上限（用超大 max_tokens 触发报错读回来的），0 表示接口没吐限制、待核对。
    # chat=False 的不是对话模型，测速时会跳过。
    # 2026-10-26 复核 /v1/models（85 个）：新增 deepseek-v4.1-flash（冷启 64 s 可通）、
    # step-5-preview（22.5 s 可通）已收；z-ai/glm-5.3 与 gemma-4-31b-it 当天超时/断连，
    # 前者没收、后者保留但别指望当天能用。bge/arctic 这类向量模型仍不收。
    "nv": [
        {"name": "deepseek-ai/deepseek-v4-pro-0813", "free": True, "ctx": 1048576,
         "kind": "推理", "scenario": "DeepSeek V4 Pro：1M 上下文 MoE，长文与代码推理"},
        {"name": "deepseek-ai/deepseek-v4-flash-0731", "free": True, "ctx": 0,
         "kind": "对话", "scenario": "DeepSeek V4 Flash：284B MoE（激活 13B），长上下文对话与代码"},
        {"name": "deepseek-ai/deepseek-v4.1-flash", "free": True, "ctx": 0,
         "kind": "对话", "note": "2026-10-26 新收 · 冷启 64 s，首次请求常被断，要重试",
         "scenario": "V4 Flash 的 4.1 版：首次 TLS 断连、重试 64.4 s 出字；上下文待核对"},
        {"name": "stepfun-ai/step-5-preview", "free": True, "ctx": 0,
         "kind": "对话", "note": "2026-10-26 实测 22.5 s",
         "scenario": "阶跃 Step-5 Preview：出字 22.5 s，偏慢；上下文待核对"},
        {"name": "moonshotai/kimi-k3", "free": True, "ctx": 0,
         "kind": "多模态", "scenario": "Kimi K3：约 2.8T 混合 KDA+MLA 多模态 MoE，长程编码与工具调用"},
        {"name": "nvidia/nemotron-3-ultra-550b-a55b", "free": True, "ctx": 0,
         "kind": "推理", "scenario": "Nemotron 3 Ultra 550B：Mamba-Transformer 混合 MoE，官方标称 1M 上下文"},
        {"name": "nvidia/nemotron-3-super-120b-a12b", "free": True, "ctx": 0,
         "kind": "推理", "scenario": "Nemotron 3 Super 120B：同架构均衡版，官方标称 1M 上下文"},
        {"name": "nvidia/nemotron-3.5-lightning-30b-a3b", "free": True, "ctx": 0,
         "kind": "对话", "scenario": "Nemotron 3.5 Lightning 30B A3B：最快的 30B MoE，偏 agentic 任务"},
        {"name": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "free": True, "ctx": 0,
         "kind": "全模态", "scenario": "Nemotron 3 Nano Omni：图/视频/语音/文本全模态推理"},
        {"name": "openai/gpt-oss-120b", "free": True, "ctx": 0,
         "kind": "推理", "scenario": "GPT-OSS 120B：纯文本 MoE 推理，单卡 80G 可跑"},
        {"name": "openai/gpt-oss-20b", "free": True, "ctx": 131072,
         "kind": "推理", "scenario": "GPT-OSS 20B：轻量 MoE，推理与数学"},
        {"name": "google/gemma-4-31b-it", "free": True, "ctx": 0,
         "kind": "对话", "scenario": "Gemma 4 31B：稠密模型，编码与 agentic 工作流"},
        {"name": "google/diffusiongemma-26b-a4b-it", "free": True, "ctx": 250000,
         "kind": "对话", "scenario": "DiffusionGemma 26B：扩散式并行出词，适合实时文本"},
        {"name": "meta/muse-glimmer-30b", "free": True, "ctx": 1048576,
         "kind": "多模态", "scenario": "Muse Glimmer 30B：图文输入 + 原生工具调用的推理模型"},
        {"name": "meta/llama-3.2-90b-vision-instruct", "free": True, "ctx": 32768,
         "kind": "视觉", "scenario": "Llama 3.2 90B Vision：读图推理"},
        {"name": "meta/llama-3.2-11b-vision-instruct", "free": True, "ctx": 131072,
         "kind": "视觉", "scenario": "Llama 3.2 11B Vision：轻量读图推理"},
        {"name": "minimaxai/minimax-m3", "free": True, "ctx": 0, "note": "官方标注即将下线",
         "kind": "多模态", "scenario": "MiniMax M3 Preview：视觉语言 MoE，推理与编码"},
        {"name": "mistralai/mistral-nemotron", "free": True, "ctx": 0,
         "kind": "对话", "scenario": "Mistral Nemotron：agentic 工作流、指令遵循与 function calling"},
        {"name": "poolside/laguna-xs-2.1", "free": True, "ctx": 0,
         "kind": "代码", "scenario": "Laguna XS 2.1：33B MoE，长程 agentic 编码与终端任务"},
        {"name": "nvidia/ising-calibration-1.5-31b", "free": True, "ctx": 131072,
         "kind": "视觉", "scenario": "Ising Calibration 1.5：基于 Gemma 4 31B 的视觉语言模型，量子校准图表理解"},
        {"name": "nvidia/riva-translate-4b-instruct-v2", "free": True, "ctx": 8192,
         "kind": "翻译", "scenario": "Riva Translate 4B v2：37 种语言翻译"},
        {"name": "nvidia/riva-translate-4b-instruct-v1.1", "free": True, "ctx": 8192,
         "kind": "翻译", "scenario": "Riva Translate 4B v1.1：12 种语言翻译"},
        {"name": "nvidia/nemotron-3.5-content-safety", "free": True, "ctx": 131072,
         "kind": "安全", "scenario": "内容安全审核：多语言多模态识别不当内容"},
        {"name": "nvidia/llama-3.1-nemotron-safety-guard-8b-v3", "free": True, "ctx": 131072,
         "kind": "安全", "scenario": "Nemotron 安全护栏 8B v3：多语言内容审核"},
        {"name": "meta/llama-guard-4-12b", "free": True, "ctx": 65536,
         "kind": "安全", "scenario": "Llama Guard 4 12B：多模态输入/输出安全分类"},
        {"name": "nvidia/nemotron-3-embed-1b", "free": True, "ctx": 0, "chat": False,
         "kind": "向量", "scenario": "1B 向量模型：语义检索与 RAG（走 /embeddings，不参与测速）"},
        {"name": "nvidia/ai-synthetic-video-detector", "free": True, "ctx": 0, "chat": False,
         "kind": "视频", "scenario": "AI 生成视频检测微服务（不走对话接口，不参与测速）"},
    ],
}

bp = Blueprint("setting_app", __name__)

# 「刷新模型」时不收进清单的 id：实测走不了 /chat/completions（400 is not a chat model），
# 或者压根不是对话模型（向量 / 重排 / 图像 / TTS / 文档解析）。刷新只补对话模型，
# 免得清单里堆一堆点下去只会红的条目。来源都写在注释里，别凭感觉加。
SYNC_NON_CHAT = {
    # amd：2026-10-26 实测 400「Model X is not a chat model」
    "Clef", "d3", "d3-flash", "MinerU2.5-Pro", "OmniVoice",
    # bitdeer：向量 / 重排 / 图像，走 /embeddings、/rerank、图像接口
    "BAAI/bge-m3", "BAAI/bge-reranker-v2-m3", "seedream-5.0-lite",
}
SYNC_ADD_LIMIT = 40        # 单渠道单次最多补多少个，防止某个大渠道一次灌进来几十条

# 各渠道管理控制台（模型配置页 Logo 点击跳转）
PROVIDER_CONSOLE = {
    "bai": "https://chat.b.ai/key",
    "bigmodel": "https://bigmodel.cn/finance-center/resource-package/package-mgmt",
    "agnes": "https://platform.agnes-ai.com/settings/usage",
    "amd": "https://developer.amd.com.cn/",
    "nv": "https://build.nvidia.com/models",
    "bitdeer": "https://www.bitdeer.ai/",
}

# 已接入「LLM 收口」的应用：模型配置页可为其单独指定 渠道+模型。
# 应用自身的 LLM 调用配置由这里统一下发（保存时桥接写入各应用的本地配置并热应用）。
# APP_DIRECT_READ 中的应用直接读 llm.json，无需桥接，保存即生效。
# APP_NO_LLM 里的应用目前代码里没有任何 LLM 调用，只是先占位——界面上能选、
# 选择会存进 llm.json 的 apps 里，等哪天那个应用真接了 AI 就直接生效，不用再改设置页。
APP_LABELS = {
    "media": "媒体发帖平台",
    # 2026-11-07：媒体发帖平台里的「媒体抓取」tab（原 mideadata-standalone），
    # 只跑帖子中文摘要 / 翻译，和「媒体发帖平台」分开分配，便于单独换更便宜的模型。
    "media_fetch": "媒体抓取（帖子摘要 / 翻译）",
    "todo": "待办事项（笔记 AI 分析）",
    "finacal": "金融看板（涨停解读 / AI 问答）",
    "gongkao": "公考助手（文书写作）",
    "weather": "天气穿搭（穿搭润色 / 意图抽取）",
    "news": "全球舆情",
    "desk_news": "桌面快讯（AI 研判）",
    "health": "健康管理（体检报告 OCR 解析）",
    "housing": "房价监测",
    "career": "职业系统",
    "assets": "资产盘点",
    "accounts": "账号管理",
    # 2026-12-13：羊毛看板的邮件抽取（文本走 wool，截图 OCR 走 wool_vision）
    "wool": "羊毛看板（邮件羊毛抽取）",
    "wool_vision": "羊毛看板（活动截图抽取）",
    # 工作台自身的视觉识别用途（非独立应用）：图标库 AI 导入 / 批量重识别
    "logo_vision": "Logo 图标识别（图标库 AI 导入 / 重识别）",
}
APP_DIRECT_READ = {"todo", "finacal", "logo_vision", "weather", "gongkao", "desk_news",
                   "media_fetch", "health", "wool", "wool_vision"}
# health 已于 2026-11-21 接入 LLM（体检报告化验单 OCR 解析），不再是占位应用
APP_NO_LLM = {"news", "housing", "career", "assets", "accounts"}
MEDIA_SERVICE = "http://127.0.0.1:58005"
MEDIA_DB = os.path.normpath(os.path.join(BASE_DIR, "data", "media", "media_publisher.db"))


# ---------------------------------------------------------------- LLM 配置
def load_llm():
    with open(LLM_CFG, "r", encoding="utf-8") as f:
        return json.load(f)


def save_llm(cfg):
    with open(LLM_CFG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _tok_txt(n):
    """token 数的短写：2 的整数次幂用 1024 进制（131072 → 128 K），其余按 1000 进制。"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    if not n:
        return ""
    base = 1024 if n % 1024 == 0 else 1000
    if n >= base * base:
        v = n / float(base * base)
        return "%s M" % (int(v) if v == int(v) else round(v, 2))
    if n >= base:
        v = n / float(base)
        return "%s K" % (int(v) if v == int(v) else round(v, 1))
    return str(n)


def _ctx_txt(n):
    """上下文上限的展示文案：探不到就标待核对，别填假数。"""
    txt = _tok_txt(n)
    return "%s 上下文" % txt if txt else "上下文待核对"


def _prov_models(cfg, name):
    """某渠道的模型清单，三级来源：

    1. `llm.json` 里写了 `models` → 用它（页面上新增/改过的自建渠道，整份清单以 json 为准）；
    2. 否则用代码里的 `PROVIDER_MODELS`（带 free/ctx/用途这些人工核对过的元数据）；
    3. 再叠加 `extra_models`（「刷新模型」从上游 /v1/models 捡回来的新模型，只增量、
       不覆盖 1/2 里的条目，所以人工元数据不会被冲掉）。
    """
    c = ((cfg or {}).get("providers") or {}).get(name) or {}
    base = None
    custom = c.get("models")
    if isinstance(custom, list):
        out = [m for m in custom
               if isinstance(m, dict) and str(m.get("name") or "").strip()]
        if out:
            base = out
    if base is None:
        base = PROVIDER_MODELS.get(name, [])
    extra = c.get("extra_models")
    if not isinstance(extra, list) or not extra:
        return base
    seen = {str(m.get("name") or "") for m in base}
    merged = list(base)
    for m in extra:
        n = str((m or {}).get("name") or "").strip() if isinstance(m, dict) else ""
        if n and n not in seen:
            merged.append(m)
            seen.add(n)
    return merged


def _models_out(provider, models=None):
    """模型清单 + 展示字段（上下文/最大输出/用途/是否对话模型全部后端算好）。"""
    out = []
    for m in (models if models is not None else PROVIDER_MODELS.get(provider, [])):
        chat = m.get("chat", True)
        ctx = m.get("ctx", 0)
        max_out = m.get("out", 0)
        # 图像/视频/向量这类不按 token 算，别硬套「上下文待核对」
        ctx_txt = _ctx_txt(ctx) if (chat or ctx) else "不按 token 计费"
        out_txt = "最大输出 %s" % _tok_txt(max_out) if max_out else ""
        out.append(dict(m, chat=chat, ctx=ctx, out=max_out, kind=m.get("kind", ""),
                        note=m.get("note", ""), ctx_txt=ctx_txt, out_txt=out_txt,
                        # label = 给人看的展示名（可带快照版本号），name 才是真实调用 id
                        label=m.get("label") or m.get("name", ""),
                        free_txt="免费" if m.get("free") else "付费"))
    return out


def _llm_headers(c):
    """调用上游 chat/completions 的公共请求头。
    User-Agent 必须带：bitdeer 挂在 Cloudflare 后面，urllib 默认 UA 会被拦成
    403「error code: 1010」，加上 UA 就正常。"""
    return {"Content-Type": "application/json",
            "Authorization": "Bearer " + c.get("api_key", ""),
            "Accept": "*/*",
            "User-Agent": "gongzuotai/1.0"}


def _llm_opener(proxy=""):
    """按渠道配置选 opener。

    默认还是**直连**（空 ProxyHandler，完全不读环境代理）——理由见 _OPENER 上面的注释：
    本机 HTTP_PROXY 指向 Clash 系代理，tokenharbor / beatapi 经代理会被掐 TLS。

    但有个例外必须支持：**intern-ai（书生·浦语）只放行境内 IP**，境外出口会被
    istio 网关拦成 403「RBAC: access denied」（连鉴权都到不了）。这类渠道需要
    在渠道上单独指定一个代理，单独走，不影响其它渠道。
    """
    p = (proxy or "").strip()
    if not p:
        return _OPENER
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": p, "https": p}))


def _mask_key(key):
    if not key:
        return ""
    return key[:4] + "••••••" + key[-4:] if len(key) > 12 else "••••••"


def _fetch_upstream_models(base_url, key, timeout=20, proxy=""):
    """GET {base_url}/models → (模型 id 列表, 错误文案)。Key 不进日志、不进返回值。"""
    names, err, _ = _fetch_upstream_models_full(base_url, key, timeout, proxy=proxy)
    return names, err


def _fetch_upstream_models_full(base_url, key, timeout=20, proxy=""):
    """GET {base_url}/models → (id 列表, 错误文案, 元信息表)。

    两件事必须一起做，缺一个就会拉错：

    1. **id 字段名各渠道不统一**：OpenAI 兼容的多半叫 `id`，aihubmix 叫 `model_id`
       （只认 id/name 的话，aihubmix 会解析出 0 个模型）。
    2. **免费档要靠定价认**：aihubmix 把免费模型标成 pricing 全 0（还有 types 区分
       llm / decision / ocr / stt）。光看 id 后缀认不全，靠 pricing 才分得清免费与付费。

    元信息表：{id: {"free": bool|None, "chat": bool|None}}，取不到的字段就不给这个键。
    """
    req = urllib.request.Request(
        base_url.rstrip("/") + "/models",
        headers={"Authorization": "Bearer " + key, "Accept": "*/*",
                 "User-Agent": "gongzuotai/1.0"})
    try:
        with _llm_opener(proxy).open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        return [], f"HTTP {e.code}：拉取模型列表失败", {}
    except Exception as e:
        return [], f"{type(e).__name__}: {e}", {}
    items = d.get("data") if isinstance(d, dict) else d
    names, meta = [], {}
    for it in (items or []):
        if isinstance(it, dict):
            n = it.get("id") or it.get("name") or it.get("model_id")
            info = {}
            pr = it.get("pricing")
            if isinstance(pr, dict) and pr.get("input") is not None:
                info["free"] = (pr.get("input") == 0 and pr.get("output") == 0)
            t = it.get("types") or it.get("type")
            if t:
                # types: llm=对话；decision / ocr / stt / embedding 之类不是对话模型
                info["chat"] = str(t).lower() in ("llm", "chat", "text", "completion")
            if n:
                meta[str(n)] = info
        else:
            n = it
        if n:
            names.append(str(n))
    # 上限 1000：aihubmix 有 826 个模型，截到 400 会把一半的模型（含部分免费档）挡在门外。
    # 真正进清单的条数另有闸门（SYNC_ADD_LIMIT 单渠道 40 条）。
    return names[:1000], "", meta


def _llm_payload():
    """模型配置页要的全部数据（配置页、保存渠道后都用这一份，避免两处各写一遍）。"""
    cfg = load_llm()
    providers = []
    for name, c in cfg["providers"].items():
        logo_file = os.path.join(ICON_DIR, f"llm_{name}.png")
        providers.append({
            "name": name,
            "base_url": c.get("base_url", ""),
            "model": c.get("model", ""),
            "api_key_masked": _mask_key(c.get("api_key", "")),
            "has_custom_key": bool(c.get("api_key")),
            "models": _models_out(name, _prov_models(cfg, name)),
            "console": c.get("console") or PROVIDER_CONSOLE.get(name, ""),
            "proxy": c.get("proxy") or "",
            "logo": f"/api/setting/res/llm_{name}.png?v=2" if os.path.isfile(logo_file) else "",
            # 自建渠道（模型清单落在 llm.json 里）在页面上可以整个编辑
            "custom": bool(c.get("models")),
        })
    # 已接入收口但尚未分配的应用，用默认渠道/模型补位，保证配置页能看到并直接改
    saved = cfg.get("apps") or {}
    dft = cfg.get("default_provider", "")
    dft_model = (cfg["providers"].get(dft) or {}).get("model", "")
    # 按 APP_LABELS 的顺序输出（真接了 AI 的在前、占位的在后）
    apps = {app_id: (saved.get(app_id) or {"provider": dft, "model": dft_model})
            for app_id in APP_LABELS}
    for app_id, asg in saved.items():           # llm.json 里有、APP_LABELS 没列的也别丢
        apps.setdefault(app_id, asg)
    return {"ok": True, "providers": providers,
            "default_provider": dft,
            "apps": apps, "app_labels": APP_LABELS,
            # jsonify 会按键名排序，展示顺序单独给一份（真接了 AI 的在前）
            "app_order": list(APP_LABELS),
            # 前端据此给占位应用加「暂未接入」标记，别让人以为选了就生效
            "app_pending": sorted(APP_NO_LLM)}


@bp.route("/llm")
def llm_config():
    return jsonify(_llm_payload())


@bp.route("/llm/provider", methods=["POST"])
def llm_provider_save():
    """新增 / 编辑一个渠道，写进 llm.json 的 providers。

    校验口径：name 同时是卡片标题和 apps 里的引用键，只允许小写字母开头 + 小写字母/数字/_/-；
    base_url 必须 http(s)；新增时 Key 与模型清单必填，编辑时 Key 留空 = 保持原值、
    不传 models = 不动清单（内置渠道只改 URL/Key/默认模型时走这条）。
    """
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip().lower()
    base_url = str(data.get("base_url") or "").strip().rstrip("/")
    api_key = str(data.get("api_key") or "").strip()
    console = str(data.get("console") or "").strip()
    proxy = str(data.get("proxy") or "").strip()
    raw_models = data.get("models")
    wanted = str(data.get("model") or "").strip()

    if not re.match(r"^[a-z][a-z0-9_-]{1,23}$", name):
        return jsonify({"ok": False,
                        "error": "渠道 ID 需小写字母开头，只含小写字母/数字/_/-，2~24 位"}), 400
    if not re.match(r"^https?://[^\s]+$", base_url):
        return jsonify({"ok": False, "error": "Base URL 必须以 http:// 或 https:// 开头"}), 400
    if console and not re.match(r"^https?://[^\s]+$", console):
        return jsonify({"ok": False, "error": "控制台地址必须以 http:// 或 https:// 开头"}), 400
    if proxy and not re.match(r"^https?://[^\s]+$", proxy):
        return jsonify({"ok": False, "error": "代理地址必须以 http:// 或 https:// 开头"}), 400
    if raw_models is not None and not isinstance(raw_models, list):
        return jsonify({"ok": False, "error": "models 必须是数组"}), 400

    cfg = load_llm()
    providers = cfg.setdefault("providers", {})
    old = providers.get(name) or {}
    is_new = not old

    models = []
    for m in (raw_models or []):
        if isinstance(m, str):
            n = m.strip()
            if n:
                models.append({"name": n, "free": False, "kind": "对话",
                               "scenario": "自建渠道 · 上下文/计费未核对"})
        elif isinstance(m, dict) and str(m.get("name") or "").strip():
            models.append(m)
    if is_new and not models:
        return jsonify({"ok": False, "error": "至少填一个模型名"}), 400
    if is_new and not api_key:
        return jsonify({"ok": False, "error": "API Key 不能为空"}), 400

    entry = dict(old)
    entry["base_url"] = base_url
    entry["console"] = console          # 留空时读取端会退回 PROVIDER_CONSOLE 的内置地址
    entry["proxy"] = proxy              # 该渠道单独走代理（intern-ai 只放行境内 IP）；留空=直连
    entry["api_key"] = api_key or old.get("api_key", "")
    if models:
        entry["models"] = models
    # 默认模型：优先用传进来的（且得在清单里），否则退到清单第一个
    avail = [m["name"] for m in _prov_models({"providers": {name: entry}}, name)]
    if wanted and (not avail or wanted in avail):
        entry["model"] = wanted
    elif not entry.get("model") and avail:
        entry["model"] = avail[0]
    if not entry.get("model"):
        return jsonify({"ok": False, "error": "缺少默认模型"}), 400

    providers[name] = entry
    save_llm(cfg)
    payload = _llm_payload()
    payload.update({"saved": name, "is_new": is_new})
    return jsonify(payload)


@bp.route("/llm/key")
def llm_key():
    """按需取某个渠道的完整 API Key，只给「复制」按钮用。
    /llm 只返回掩码版，完整 Key 不进页面 DOM；点复制时才拉一次。
    仅接受本机回环请求（主进程只监听 127.0.0.1，多一层保险）。"""
    if request.remote_addr not in ("127.0.0.1", "::1", "localhost"):
        return jsonify({"ok": False, "error": "仅限本机访问"}), 403
    name = (request.args.get("provider") or "").strip()
    c = load_llm()["providers"].get(name) or {}
    key = c.get("api_key", "")
    if not key:
        return jsonify({"ok": False, "error": f"{name or '该渠道'} 未配置 API Key"})
    return jsonify({"ok": True, "api_key": key})


# ---------------------------------------------------------------- 应用模型收口
def _bridge_media_model(prov_name, model, prov_cfg):
    """把中心分配翻译成媒体应用自己的 runtime.model 配置：
    先写入其数据库（重启后仍生效），再尽力热应用到运行中的进程。"""
    import sqlite3
    import urllib.request
    persisted = hot = False
    model_cfg = {}
    try:
        conn = sqlite3.connect(MEDIA_DB, timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=4000")
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key='runtime'").fetchone()
            cfg = json.loads(row["value"]) if row else {}
            model_cfg = cfg.get("model") or {}
            model_cfg.update({
                "provider": prov_name,
                "api_key": prov_cfg.get("api_key", ""),
                "api_url": prov_cfg.get("base_url", "").rstrip("/") + "/chat/completions",
                "current": model,
                "fallback": model_cfg.get("fallback") or model,
            })
            cfg["model"] = model_cfg
            conn.execute(
                "UPDATE app_settings SET value=?, updated_at=datetime('now','localtime') "
                "WHERE key='runtime'",
                (json.dumps(cfg, ensure_ascii=False),))
            conn.commit()
            persisted = True
        finally:
            conn.close()
    except Exception:
        return False, False
    try:
        req = urllib.request.Request(
            MEDIA_SERVICE + "/api/settings",
            data=json.dumps({"settings": {"model": model_cfg}}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="PUT")
        with _OPENER.open(req, timeout=8) as r:
            hot = json.loads(r.read().decode("utf-8")).get("ok", False)
    except Exception:
        hot = False
    return persisted, hot


@bp.route("/llm/app", methods=["POST"])
def llm_set_app():
    """为某个应用分配 渠道+模型（LLM 收口）：保存到 llm.json 并桥接下发。"""
    data = request.get_json(silent=True) or {}
    app_id = data.get("app")
    prov_name, model = data.get("provider"), data.get("model")
    if app_id not in APP_LABELS:
        return jsonify({"ok": False, "error": f"未接入收口的应用: {app_id}"}), 400
    if not prov_name or not model:
        return jsonify({"ok": False, "error": "缺少 provider 或 model 参数"}), 400
    cfg = load_llm()
    c = cfg["providers"].get(prov_name)
    if not c:
        return jsonify({"ok": False, "error": f"未知 provider: {prov_name}"}), 400
    valid = {m["name"] for m in _prov_models(cfg, prov_name)}
    if valid and model not in valid:
        return jsonify({"ok": False, "error": f"模型 {model} 不在 {prov_name} 可用清单中"}), 400
    cfg.setdefault("apps", {})[app_id] = {"provider": prov_name, "model": model}
    save_llm(cfg)
    persisted, hot = False, False
    if app_id == "media":
        persisted, hot = _bridge_media_model(prov_name, model, c)
    elif app_id == "logo_vision":
        persisted = hot = True          # 识别接口每次调用时实时读 llm.json，写完即生效
        msg = "已保存，下次 Logo 识别（AI 导入 / 重识别）立即生效"
    elif app_id in APP_DIRECT_READ:
        persisted = hot = True          # 应用每次调用时实时读 llm.json，写完即生效
    if app_id in APP_NO_LLM:
        msg = "已记在工作台配置里（该应用还没有 AI 功能，接入后自动生效）"
    else:
        msg = ("已下发并热应用到应用" if hot else
               "已写入应用配置（服务未响应，重启应用后生效）" if persisted else
               "已保存到工作台配置（应用数据不可写）")
    return jsonify({"ok": True, "msg": msg, "app": app_id,
                    "provider": prov_name, "model": model,
                    "pending": app_id in APP_NO_LLM,
                    "persisted": persisted, "hot_applied": hot})


@bp.route("/llm/test", methods=["POST"])
def llm_test():
    """对指定 provider 做一次真实连通性测试（OpenAI 兼容 chat/completions）。"""
    cfg = load_llm()
    data = request.get_json(silent=True) or {}
    provider = str(data.get("provider") or "").strip()
    # 带临时参数时用临时值先测（新增渠道保存前的那次「测试」走这里），
    # 没带就按已保存的渠道测。临时 Key 留空可以复用该渠道已存的 Key。
    tmp_url = str(data.get("base_url") or "").strip().rstrip("/")
    tmp_key = str(data.get("api_key") or "").strip()
    tmp_model = str(data.get("model") or "").strip()
    # proxy：显式传了就用它（空串=直连），没传就沿用该渠道已存的值
    has_proxy = "proxy" in data
    tmp_proxy = str(data.get("proxy") or "").strip()
    if tmp_url or tmp_model:
        if not re.match(r"^https?://[^\s]+$", tmp_url):
            return jsonify({"ok": False, "error": "Base URL 必须以 http:// 或 https:// 开头"}), 400
        saved = cfg["providers"].get(provider) or {}
        c = {"base_url": tmp_url,
             "api_key": tmp_key or saved.get("api_key", ""),
             "model": tmp_model or saved.get("model", ""),
             "proxy": tmp_proxy if has_proxy else (saved.get("proxy") or "")}
        provider = provider or "临时渠道"
    else:
        provider = provider or cfg.get("default_provider")
        c = cfg["providers"].get(provider)
        if not c:
            return jsonify({"ok": False, "error": f"未知 provider: {provider}"}), 400
        if has_proxy:
            # 显式传了 proxy 就覆盖已存值（空串=直连），别让「测一下直连」被已存代理劫走
            c = dict(c)
            c["proxy"] = tmp_proxy
    if not c.get("model"):
        return jsonify({"ok": False, "error": "请先填模型名"}), 400
    # 超时可调：amd / nv 这类动态 worker 冷启要 50~60 s，默认 30 s 会把能用的模型误判成失败
    try:
        timeout = min(max(int(data.get("timeout") or DEFAULT_TIMEOUT), 5), 120)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    payload = {
        "model": c.get("model"),
        "messages": [{"role": "user", "content": "请用一句话介绍你自己"}],
        # 200 而不是 80：thinking 类模型（GLM-5.3 / DeepSeek-V4.1 / BeatAPI 的 free 档）
        # 会把 max_tokens 先花在 reasoning 上，80 正好被思考吃光 → content 空白，
        # 页面上看着像「没返回」。多给点额度，回显才拿得到正文。
        "max_tokens": 200,
    }
    req = urllib.request.Request(
        c["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_llm_headers(c),
        method="POST")
    t0 = time.time()
    try:
        with _llm_opener(c.get("proxy")).open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        reply = (d.get("choices") or [{}])[0].get("message", {}).get("content", "")
        if not reply:
            # 思考型模型正文可能是空的，但 reasoning_content 有东西 —— 别让页面上白板
            msg = (d.get("choices") or [{}])[0].get("message", {})
            reply = msg.get("reasoning_content") or ""
        _lat = round(time.time() - t0, 2)
        # 埋点：source=probe（这是设置页主动打的探针，不计入业务消耗，单列展示）
        try:
            llm_usage.record(app="setting", provider=provider, model=c.get("model"),
                             usage=d.get("usage"), latency_ms=int(_lat * 1000),
                             source="probe")
        except Exception:
            pass
        return jsonify({"ok": True, "reply": reply[:200], "provider": provider,
                        "model": c.get("model"),
                        "latency": _lat})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace").strip()
        try:
            detail = json.loads(raw)
            msg = detail.get("error", {}).get("message") or str(detail)[:200]
        except Exception:
            # 纯文本错误体也要带上：istio 网关的 RBAC 拦截就只回一行
            # "RBAC: access denied"，光看 HTTP 403 看不出是地域/来源被拦
            msg = (f"HTTP {e.code}：{raw[:100]}" if raw else f"HTTP {e.code}")
        try:
            llm_usage.record(app="setting", provider=provider, model=c.get("model"),
                             latency_ms=int((time.time() - t0) * 1000),
                             ok=False, err=msg, source="probe")
        except Exception:
            pass
        return jsonify({"ok": False, "error": msg, "provider": provider,
                        "latency": round(time.time() - t0, 2)})
    except Exception as e:
        try:
            llm_usage.record(app="setting", provider=provider, model=c.get("model"),
                             latency_ms=int((time.time() - t0) * 1000),
                             ok=False, err=f"{type(e).__name__}: {e}", source="probe")
        except Exception:
            pass
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}", "provider": provider,
                        "latency": round(time.time() - t0, 2)})


@bp.route("/llm/models", methods=["POST"])
def llm_upstream_models():
    """拉一次上游 GET /v1/models，给「新增渠道」面板填模型清单用（只读，不写配置）。

    手填模型名最容易错（大小写、带不带 vendor 前缀、`DeepSeek V4.1 Flash` 这种展示名
    通常不是真 id），所以给个「按渠道实际清单填」的入口。
    """
    data = request.get_json(silent=True) or {}
    url = str(data.get("base_url") or "").strip().rstrip("/")
    key = str(data.get("api_key") or "").strip()
    provider = str(data.get("provider") or "").strip()
    has_proxy = "proxy" in data
    proxy = str(data.get("proxy") or "").strip()
    saved_cfg = (load_llm()["providers"].get(provider) or {}) if provider else {}
    if not re.match(r"^https?://[^\s]+$", url):
        # 只给了 provider 时，回落到该渠道已存的 Base URL（脚本里按渠道拉清单更方便）
        url = (saved_cfg.get("base_url") or "").strip().rstrip("/")
    if not re.match(r"^https?://[^\s]+$", url):
        return jsonify({"ok": False, "error": "Base URL 必须以 http:// 或 https:// 开头"}), 400
    if not key and provider:                 # 已有渠道：Key 留空时复用已存的那把
        key = saved_cfg.get("api_key", "")
    if not proxy and not has_proxy and provider:   # 同理：代理留空时沿用该渠道已存的值
        proxy = saved_cfg.get("proxy") or ""
    if not key:
        return jsonify({"ok": False, "error": "缺少 API Key"}), 400
    names, err = _fetch_upstream_models(url, key, proxy=proxy)
    if err:
        return jsonify({"ok": False, "error": err})
    return jsonify({"ok": True, "models": names, "count": len(names)})


@bp.route("/llm/models/sync", methods=["POST"])
def llm_models_sync():
    """「刷新模型」：按各渠道 GET /v1/models，把上游有、清单里没有的模型补进来。

    落盘到 llm.json 的 `providers.<name>.extra_models`——只增量，不覆盖 PROVIDER_MODELS
    里人工核对过的 free/ctx/用途，也不把内置渠道改成 custom。
    上游没吐出来的已知模型只在结果里报 missing、**不删**：很多渠道的列表本来就不全
    （bigmodel 的 glm-4.6v、bai 的 deepseek-v4-flash 都不在 /models 里但真调得通）。
    新补的条目一律 free=False + 标「未实测」，没验证过的不冒充免费可用。
    单渠道失败不影响其它渠道，错误逐条返回。
    """
    data = request.get_json(silent=True) or {}
    want = data.get("providers")
    if want is not None and not isinstance(want, list):
        return jsonify({"ok": False, "error": "providers 参数格式错误"}), 400
    cfg = load_llm()
    results, changed = [], False
    for name, c in cfg["providers"].items():
        if want and name not in want:
            continue
        base = (c.get("base_url") or "").rstrip("/")
        key = c.get("api_key") or ""
        rec = {"provider": name, "ok": False, "upstream": 0,
               "added": [], "missing": [], "skipped": [], "error": ""}
        if not base or not key:
            rec["error"] = "缺少 Base URL 或 Key"
            results.append(rec)
            continue
        upstream, err, meta = _fetch_upstream_models_full(base, key, timeout=15,
                                                         proxy=c.get("proxy") or "")
        if err:
            rec["error"] = err
            results.append(rec)
            continue
        known = {str(m.get("name") or "") for m in _prov_models(cfg, name)}
        up_set = set(upstream)
        rec["ok"] = True
        rec["upstream"] = len(upstream)
        rec["missing"] = [n for n in known if n and n not in up_set]
        # 非对话模型不进清单：已知的硬名单 + 上游自己标的 types（aihubmix 那种）
        def _non_chat(n):
            if n in SYNC_NON_CHAT:
                return True
            return (meta.get(n) or {}).get("chat") is False
        rec["skipped"] = [n for n in upstream if n not in known and _non_chat(n)]
        added = [n for n in upstream
                 if n not in known and not _non_chat(n)]
        if len(added) > SYNC_ADD_LIMIT:
            rec["truncated"] = len(added) - SYNC_ADD_LIMIT
            added = added[:SYNC_ADD_LIMIT]
        rec["added"] = added
        rec["free_added"] = [n for n in added if (meta.get(n) or {}).get("free")]
        if added:
            extra = c.get("extra_models")
            if not isinstance(extra, list):
                extra = []
            have = {str(m.get("name") or "") for m in extra if isinstance(m, dict)}
            for n in added:
                if n in have:
                    continue
                info = meta.get(n) or {}
                is_free = bool(info.get("free"))
                extra.append({"name": n, "free": is_free, "chat": True,
                              "note": ("刷新加入 · 上游标 0 定价 · 未实测" if is_free
                                       else "刷新加入 · 未实测"),
                              "scenario": "上游 /v1/models 刷新得到，还没验证能否调通"
                                          "（选之前先点「测试」）"})
                have.add(n)
            c["extra_models"] = extra
            changed = True
        results.append(rec)
    if changed:
        save_llm(cfg)
    return jsonify({"ok": True, "results": results, "changed": changed,
                    "added_total": sum(len(r["added"]) for r in results)})


@bp.route("/llm/default", methods=["POST"])
def llm_set_default():
    """切换默认渠道（llm.json 的 default_provider）。没单独分配模型的应用都用它。"""
    data = request.get_json(silent=True) or {}
    name = str(data.get("provider") or "").strip()
    cfg = load_llm()
    if name not in (cfg.get("providers") or {}):
        return jsonify({"ok": False, "error": f"未知渠道: {name}"}), 400
    cfg["default_provider"] = name
    save_llm(cfg)
    prov = cfg["providers"][name]
    return jsonify({"ok": True, "default_provider": name, "model": prov.get("model", "")})


@bp.route("/llm/model", methods=["POST"])
def llm_set_model():
    """切换指定 provider 的默认模型（持久化到 data/setting/llm.json）。"""
    data = request.get_json(silent=True) or {}
    provider, model = data.get("provider"), data.get("model")
    if not provider or not model:
        return jsonify({"ok": False, "error": "缺少 provider 或 model 参数"}), 400
    cfg = load_llm()
    c = cfg["providers"].get(provider)
    if not c:
        return jsonify({"ok": False, "error": f"未知 provider: {provider}"}), 400
    valid = {m["name"] for m in _prov_models(cfg, provider)}
    if valid and model not in valid:
        return jsonify({"ok": False, "error": f"模型 {model} 不在 {provider} 可用清单中"}), 400
    c["model"] = model
    save_llm(cfg)
    return jsonify({"ok": True, "msg": "模型已切换并保存", "provider": provider, "model": model})


# ---------------------------------------------------------------- 响应速度测速
# 对每个「渠道 + 模型」发一条极短请求（max_tokens=16），统计首字节（TTFB）与完整响应耗时。
# 结果落盘 data/setting/llm_bench.json：last = 最近一次明细，stats = 累计统计，history = 最近 20 次概要。
# 所有平均值、百分比、展示文案都在后端算好，前端只渲染。
BENCH_PROMPT = "hi"
BENCH_MAX_TOKENS = 16
BENCH_DEFAULT_TIMEOUT = 20
BENCH_MAX_TIMEOUT = 300
BENCH_MAX_WORKERS = 8
BENCH_HISTORY_MAX = 20

# 两种测速口径。只测「连通」会看走眼：实测有渠道连通 3 秒、写一篇长文却要 170 秒。
BENCH_MODES = {
    "short": {"label": "连通", "prompt": BENCH_PROMPT,
              "max_tokens": BENCH_MAX_TOKENS, "timeout": BENCH_DEFAULT_TIMEOUT},
    "long": {"label": "长文",
             "prompt": "写一篇 900 字左右的中文短文，主题：秋天骑车通勤要注意什么。"
                       "直接写正文，分 5 段，不要标题、不要小标题、不要总结句。",
             "max_tokens": 2400, "timeout": 240},
}
BENCH_DEFAULT_MODE = "short"


def _ms_txt(ms):
    if ms is None:
        return "--"
    return f"{round(ms / 100) / 10:.1f} s" if ms >= 1000 else f"{ms} ms"


def _bench_load():
    empty = {"last": None, "stats": {}, "history": []}
    if not os.path.exists(BENCH_CFG):
        return empty
    try:
        with open(BENCH_CFG, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return empty
        d.setdefault("last", None)
        d.setdefault("stats", {})
        d.setdefault("history", [])
        return d
    except Exception:
        return empty


def _bench_save(d):
    with open(BENCH_CFG, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def _bench_now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _bench_targets(cfg, providers, all_models, models=None):
    """测速目标 [(provider, model)]：默认各渠道当前模型；models 指定若干模型，
    all_models 覆盖整个可用清单。模型名按清单白名单过滤，不接受清单外的名字。"""
    out = []
    for name, c in cfg["providers"].items():
        if providers is not None and name not in providers:
            continue
        if all_models:
            # 向量/视频检测这类不是对话模型，走不了 /chat/completions，测速时跳过
            names = [m["name"] for m in _prov_models(cfg, name) if m.get("chat", True)]
        elif models:
            valid = {m["name"] for m in _prov_models(cfg, name)} | {c.get("model")}
            names = [m for m in models if m in valid]
        else:
            names = []
        if not names:                       # 清单未维护/未命中时退回当前模型，保证渠道被测到
            names = [c.get("model")]
        for m in names:
            if m and (name, m) not in out:
                out.append((name, m))
    return out


def _bench_one(provider, model, c, timeout, mode=BENCH_DEFAULT_MODE):
    """单次测速：ttfb = 收到响应头（首字节）耗时，total = 读完整响应体耗时。

    mode=long 时改发一条要求写约 900 字的请求，并额外记回复字数与出字速度——
    连通快不代表长文快，这两个数才是「生成一篇文章要等多久」的依据。
    """
    conf = BENCH_MODES.get(mode) or BENCH_MODES[BENCH_DEFAULT_MODE]
    item = {"provider": provider, "model": model, "mode": mode,
            "mode_txt": conf["label"], "ok": False, "status": None,
            "ttfb_ms": None, "total_ms": None, "chars": None,
            "error": "", "reply": ""}
    payload = {"model": model,
               "messages": [{"role": "user", "content": conf["prompt"]}],
               "max_tokens": conf["max_tokens"], "stream": False}
    req = urllib.request.Request(
        c["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_llm_headers(c),
        method="POST")
    t0 = time.time()
    _usage = None
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            item["ttfb_ms"] = int((time.time() - t0) * 1000)
            item["status"] = r.status
            raw = r.read()
        item["total_ms"] = int((time.time() - t0) * 1000)
        try:
            d = json.loads(raw.decode("utf-8", "ignore"))
            _usage = d.get("usage")
            msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
            content = msg.get("content") or ""
            if isinstance(content, list):        # 多模态/分段返回
                content = "".join(str(p.get("text") or "") for p in content
                                  if isinstance(p, dict))
            if not str(content).strip():         # 思考型模型正文可能落在 reasoning_content
                content = msg.get("reasoning_content") or ""
            item["chars"] = len("".join(str(content).split()))
            item["reply"] = str(content)[:60]
        except Exception:
            pass
        item["ok"] = True
    except urllib.error.HTTPError as e:
        item["status"] = e.code
        try:
            detail = json.loads(e.read().decode("utf-8", "ignore"))
            item["error"] = (detail.get("error", {}) or {}).get("message") or str(detail)[:200]
        except Exception:
            item["error"] = f"HTTP {e.code}"
        item["total_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        item["error"] = f"{type(e).__name__}: {e}"
        item["total_ms"] = int((time.time() - t0) * 1000)
    # 测速也花 token：记 probe（不进业务用量，但在「探针消耗」里能看见）
    try:
        llm_usage.record(app="setting", provider=provider, model=model, usage=_usage,
                         latency_ms=item.get("total_ms"), ok=item.get("ok", False),
                         err=item.get("error", ""), source="probe")
    except Exception:
        pass
    return item


def _bar(ms, slow, fast):
    """条长与耗时成正比：最慢的占满，最快的最短（给个下限免得看不见）。"""
    if not (ms and slow):
        return 0, ""
    pct = max(8, min(100, round(ms * 100 / slow)))
    if fast and ms <= fast * 1.3:
        level = "fast"
    elif ms >= slow * 0.8:
        level = "slow"
    else:
        level = "mid"
    return pct, level


def _bench_decorate(items):
    """给本次结果补上展示文案与相对条长（前端零运算）。"""
    oks = [i for i in items if i["ok"] and i["total_ms"] is not None]
    fast = min((i["total_ms"] for i in oks), default=None)
    slow = max((i["total_ms"] for i in oks), default=None)
    for it in items:
        it["total_txt"] = _ms_txt(it["total_ms"]) if it["ok"] else "--"
        it["ttfb_txt"] = _ms_txt(it["ttfb_ms"]) if it["ok"] else "--"
        it["pct"], it["level"] = (_bar(it["total_ms"], slow, fast) if it["ok"] else (0, ""))
        it["chars_txt"] = f"{it['chars']} 字" if it.get("chars") else "--"
        # 出字速度：长文模式下比总耗时更能反映渠道快慢（不受目标字数影响）
        it["speed_txt"] = (f"{round(it['chars'] * 1000 / it['total_ms'])} 字/秒"
                           if (it["ok"] and it.get("chars") and it.get("total_ms")) else "--")
    return fast


def _bench_apply_stats(stats, items, at):
    for it in items:
        mode = it.get("mode") or BENCH_DEFAULT_MODE
        key = f"{it['provider']}|{it['model']}|{mode}"
        s = stats.setdefault(key, {"provider": it["provider"], "model": it["model"],
                                   "mode": mode, "mode_txt": it.get("mode_txt", ""),
                                   "n": 0, "ok": 0, "sum_ms": 0,
                                   "min_ms": None, "max_ms": None,
                                   "last_ms": None, "last_ok": False, "last_at": "",
                                   "last_chars": None})
        s["n"] += 1
        s["mode"] = mode
        s["mode_txt"] = it.get("mode_txt", "")
        s["last_ms"] = it["total_ms"]
        s["last_ok"] = bool(it["ok"])
        s["last_at"] = at
        s["last_chars"] = it.get("chars")
        if it["ok"]:
            s["ok"] += 1
            s["sum_ms"] = (s.get("sum_ms") or 0) + (it["total_ms"] or 0)
            ms = it["total_ms"]
            s["min_ms"] = ms if s["min_ms"] is None else min(s["min_ms"], ms)
            s["max_ms"] = ms if s["max_ms"] is None else max(s["max_ms"], ms)


def _bench_stats_out(stats):
    """累计统计 → 列表，平均值 / 成功率 / 区间全部后端算好。"""
    out = []
    for key, s in stats.items():
        n, ok = s.get("n") or 0, s.get("ok") or 0
        avg = round((s.get("sum_ms") or 0) / ok) if ok else None
        mn, mx = s.get("min_ms"), s.get("max_ms")
        mode = s.get("mode") or BENCH_DEFAULT_MODE
        chars = s.get("last_chars")
        out.append({
            "key": key, "provider": s.get("provider", ""), "model": s.get("model", ""),
            "mode": mode,
            "mode_txt": s.get("mode_txt") or (BENCH_MODES.get(mode) or {}).get("label", ""),
            "n": n, "ok": ok, "fail": n - ok,
            "last_ms": s.get("last_ms"), "last_ok": bool(s.get("last_ok")),
            "last_at": s.get("last_at", ""), "avg_ms": avg,
            "last_txt": _ms_txt(s.get("last_ms")) if s.get("last_ok") else "失败",
            "avg_txt": _ms_txt(avg),
            "rate_txt": f"{round(ok * 100 / n)}%" if n else "--",
            "range_txt": (f"{_ms_txt(mn)} ~ {_ms_txt(mx)}" if (mn is not None and mx is not None)
                          else "--"),
            "chars_txt": f"{chars} 字" if chars else "",
            "speed_txt": (f"{round(chars * 1000 / s['last_ms'])} 字/秒"
                          if (chars and s.get("last_ms") and s.get("last_ok")) else ""),
            "pct": 0, "level": "",
        })
    # 两种口径的耗时不可比，条长各自在同口径内归一
    for mode in BENCH_MODES:
        same = [x for x in out if x["mode"] == mode]
        oks = [x["avg_ms"] for x in same if x["last_ok"] and x["avg_ms"]]
        slow, fast = (max(oks), min(oks)) if oks else (None, None)
        for x in same:
            x["pct"], x["level"] = (_bar(x["avg_ms"], slow, fast) if x["last_ok"] else (0, ""))
    out.sort(key=lambda x: (x["mode"] != BENCH_DEFAULT_MODE, not x["last_ok"],
                            x["avg_ms"] if x["avg_ms"] is not None else 1 << 30))
    return out


def _bench_groups(stats_out, cfg):
    """按渠道分组：一级是渠道（带 logo 与代表耗时），二级是该渠道**全量模型**的各口径速度。
    没测过的模型也列出来（显示未测），可以在二级行单独补测。"""
    by_prov = {}
    for s in stats_out:
        by_prov.setdefault(s["provider"], []).append(s)
    out = []
    for name, c in cfg["providers"].items():
        rows = by_prov.get(name, [])
        cur = c.get("model") or ""
        meta = {m["name"]: m for m in _models_out(name, _prov_models(cfg, name))}
        names = list(meta)
        if cur and cur not in names:      # 配置在用但清单里没有的，补进来免得看不见
            names.append(cur)
        # 清单里已经删掉的模型（比如官方废弃的）不再展示，它们的旧记录也不计入渠道汇总
        rows = [r for r in rows if r["model"] in names]
        # 能测速的对话模型排前面；图像/视频/向量这类不参与测速的沉底，别一展开全是"不参与测速"
        names.sort(key=lambda mn: 0 if (meta.get(mn) or {}).get("chat", True) else 1)
        models = []
        for mname in names:
            cells = []
            for mode, mc in BENCH_MODES.items():
                st = next((r for r in rows if r["model"] == mname and r["mode"] == mode), None)
                cells.append({
                    "mode": mode, "mode_txt": mc["label"],
                    "key": f"{name}|{mname}|{mode}",
                    "tested": st is not None,
                    "last_ok": bool(st and st["last_ok"]),
                    "last_txt": st["last_txt"] if st else "未测",
                    "avg_txt": st["avg_txt"] if st else "--",
                    "range_txt": st["range_txt"] if st else "--",
                    "rate_txt": st["rate_txt"] if st else "--",
                    "n": st["n"] if st else 0, "ok": st["ok"] if st else 0,
                    "speed_txt": st.get("speed_txt", "") if st else "",
                    "pct": st["pct"] if st else 0,
                    "level": st.get("level", "") if st else "",
                })
            info = meta.get(mname) or {}
            done = [x for x in cells if x["tested"]]
            models.append({
                "provider": name, "model": mname,
                "label": info.get("label") or mname,
                "is_current": mname == cur,
                "free": bool(info.get("free")),
                "chat": bool(info.get("chat", True)),
                "kind": info.get("kind", ""),
                "note": info.get("note", ""),
                "ctx_txt": info.get("ctx_txt") or _ctx_txt(0),
                "out_txt": info.get("out_txt", ""),
                "scenario": info.get("scenario", ""),
                "tested": bool(done),
                "last_ok": any(x["last_ok"] for x in cells),
                # 已测口径的一句话小结，未测的不占位
                "sum_txt": " · ".join(
                    "%s 平均 %s（%s/%s）%s" % (x["mode_txt"], x["avg_txt"], x["ok"], x["n"],
                                             " · " + x["speed_txt"] if x["speed_txt"] else "")
                    for x in done),
                "cells": cells,
            })
        # 一级代表行：优先「当前模型 + 默认口径」，否则取平均最快的已测行
        rep = next((r for r in rows if r["model"] == cur and r["mode"] == BENCH_DEFAULT_MODE), None)
        if rep is None:
            ok_rows = [r for r in rows if r["last_ok"] and r["avg_ms"]]
            rep = min(ok_rows, key=lambda r: r["avg_ms"]) if ok_rows else (rows[0] if rows else None)
        n = sum(r["n"] for r in rows)
        ok = sum(r["ok"] for r in rows)
        logo_file = os.path.join(ICON_DIR, f"llm_{name}.png")
        out.append({
            "provider": name,
            "base_url": c.get("base_url", ""),
            "current_model": cur,
            "logo": (f"/api/setting/res/llm_{name}.png?v=2"
                     if os.path.isfile(logo_file) else ""),
            "models": models,
            "model_count": len(names),
            "tested_count": sum(1 for m in models if m["tested"]),
            "n": n, "ok": ok, "fail": n - ok,
            "rate_txt": f"{round(ok * 100 / n)}%" if n else "--",
            "tested": rep is not None,
            "last_ok": bool(rep and rep["last_ok"]),
            "last_at": rep["last_at"] if rep else "",
            "last_txt": rep["last_txt"] if rep else "未测",
            "avg_txt": rep["avg_txt"] if rep else "--",
            "avg_ms": rep["avg_ms"] if rep else None,
            "mode_txt": rep["mode_txt"] if rep else "",
            "pct": rep["pct"] if rep else 0,
            "level": rep.get("level", "") if rep else "",
        })
    out.sort(key=lambda g: (not g["tested"], not g["last_ok"],
                            g["avg_ms"] if g["avg_ms"] is not None else 1 << 30))
    return out


def _bench_payload(d, extra=None):
    """统一输出：GET 读档、POST 测完都返回同一结构，前端直接整体替换。"""
    cfg = load_llm()
    stats = _bench_stats_out(d["stats"])
    last = d["last"] or {}
    out = {"ok": True, "stats": stats, "groups": _bench_groups(stats, cfg),
           "history": d["history"],
           "last_at": last.get("at", ""),
           "last_count": last.get("count", 0), "last_ok": last.get("ok_count", 0),
           "last_mode": last.get("mode", ""), "last_mode_txt": last.get("mode_txt", ""),
           "modes": [{"key": k, "label": v["label"]} for k, v in BENCH_MODES.items()],
           "fast_txt": last.get("fast_txt", "--"), "avg_txt": last.get("avg_txt", "--"),
           "rate_txt": last.get("rate_txt", "--"),
           "providers": [{"name": n, "base_url": c.get("base_url", "")}
                         for n, c in cfg["providers"].items()]}
    if extra:
        out.update(extra)
    return jsonify(out)


@bp.route("/llm/bench", methods=["GET", "POST"])
def llm_bench():
    """响应速度：GET 返回历史统计，POST 跑一轮真实测速。"""
    d = _bench_load()
    if request.method == "GET":
        return _bench_payload(d)

    data = request.get_json(silent=True) or {}
    cfg = load_llm()
    mode = str(data.get("mode") or BENCH_DEFAULT_MODE)
    if mode not in BENCH_MODES:
        return jsonify({"ok": False, "error": f"未知测速口径: {mode}"}), 400
    try:
        timeout = min(int(data.get("timeout") or BENCH_MODES[mode]["timeout"]), BENCH_MAX_TIMEOUT)
    except (TypeError, ValueError):
        timeout = BENCH_MODES[mode]["timeout"]
    # 渠道白名单：只认配置里存在的 provider，避免拿本机当探针去打任意地址
    want = data.get("providers")
    if want is not None:
        if not isinstance(want, list):
            return jsonify({"ok": False, "error": "providers 参数格式错误"}), 400
        unknown = [p for p in want if p not in cfg["providers"]]
        if unknown:
            return jsonify({"ok": False, "error": f"未知 provider: {unknown}"}), 400
    want_models = data.get("models")
    if want_models is not None and not isinstance(want_models, list):
        return jsonify({"ok": False, "error": "models 参数格式错误"}), 400
    targets = _bench_targets(cfg, want, bool(data.get("all_models")), want_models)
    if not targets:
        return jsonify({"ok": False, "error": "没有可测速的目标"}), 400

    at = _bench_now()
    items = []
    with ThreadPoolExecutor(max_workers=min(BENCH_MAX_WORKERS, len(targets))) as pool:
        futs = [pool.submit(_bench_one, p, m, cfg["providers"][p], timeout, mode)
                for p, m in targets]
        for fu in as_completed(futs):
            items.append(fu.result())
    items.sort(key=lambda x: (x["provider"], x["model"]))
    fast = _bench_decorate(items)

    oks = [i for i in items if i["ok"]]
    ok_ms = [i["total_ms"] for i in oks if i["total_ms"] is not None]
    avg = round(sum(ok_ms) / len(ok_ms)) if ok_ms else None
    _bench_apply_stats(d["stats"], items, at)
    mode_txt = BENCH_MODES[mode]["label"]
    d["last"] = {
        "at": at, "items": items, "count": len(items), "ok_count": len(oks),
        "mode": mode, "mode_txt": mode_txt,
        "fast_txt": _ms_txt(fast) if fast is not None else "--",
        "avg_txt": _ms_txt(avg),
        "rate_txt": f"{round(len(oks) * 100 / len(items))}%" if items else "--",
    }
    d["history"].insert(0, {"at": at, "count": len(items), "ok": len(oks),
                            "fail": len(items) - len(oks), "avg_txt": _ms_txt(avg),
                            "mode_txt": mode_txt,
                            "fast_txt": _ms_txt(fast) if fast is not None else "--"})
    d["history"] = d["history"][:BENCH_HISTORY_MAX]
    _bench_save(d)
    return _bench_payload(d, {"items": items, "ran": True})


@bp.route("/llm/bench/reset", methods=["POST"])
def llm_bench_reset():
    """清空测速记录（最近明细 + 累计统计 + 历史）。"""
    _bench_save({"last": None, "stats": {}, "history": []})
    return _bench_payload(_bench_load())


# ---------------------------------------------------------------- 用量 / 额度
# 数据来自 system/setting/llm_usage.py（sqlite 埋点），这里只负责读与额度配置。
def _usage_payload(days=14):
    """用量页要的整份数据（含渠道清单：额度表单要给没用过的渠道也留一行）。"""
    data = llm_usage.summary(days=days)
    consoles = {}
    try:
        cfg = load_llm()
        for name, c in (cfg.get("providers") or {}).items():
            consoles[name] = c.get("console") or PROVIDER_CONSOLE.get(name, "")
        data["providers"] = list(consoles.keys())
    except Exception:
        data["providers"] = []
    # 额度是人工填的上限；真实余额只能去上游看，页面给个入口（白名单地址）
    data["consoles"] = consoles
    data["instruments"] = llm_usage.INSTRUMENTS
    return data


@bp.route("/llm/usage")
def llm_usage_summary():
    """用量聚合：KPI / 按天时序 / 按渠道·模型·应用 / 额度 / 最近调用。"""
    try:
        days = int(request.args.get("days") or 14)
    except (TypeError, ValueError):
        days = 14
    try:
        data = _usage_payload(days)
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(data)


@bp.route("/llm/usage/quota", methods=["POST"])
def llm_usage_quota_set():
    """设置某渠道的额度。limit_tokens=0 表示清除额度（页面显示「未设置」）。"""
    data = request.get_json(silent=True) or {}
    provider = str(data.get("provider") or "").strip().lower()
    if not provider:
        return jsonify({"ok": False, "error": "缺少 provider"}), 400
    try:
        llm_usage.quota_set(
            provider,
            period=str(data.get("period") or "month"),
            limit_tokens=int(data.get("limit_tokens") or 0),
            used_base=int(data.get("used_base") or 0),
            reset_day=int(data.get("reset_day") or 1),
            expire_at=str(data.get("expire_at") or ""),
            note=str(data.get("note") or ""),
        )
    except Exception as e:
        return jsonify({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}), 500
    try:
        days = int(data.get("days") or 14)
    except (TypeError, ValueError):
        days = 14
    return jsonify(_usage_payload(days))


@bp.route("/llm/usage/reset", methods=["POST"])
def llm_usage_reset():
    """清空本工作台的用量事件（额度配置保留）。用来把错误数据/测试数据清掉重记。"""
    try:
        llm_usage.init()
        c = llm_usage._conn()
        try:
            c.execute("DELETE FROM usage_events")
            c.commit()
        finally:
            c.close()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify(_usage_payload())


@bp.route("/open-console", methods=["POST"])
def open_console():
    """在系统默认浏览器打开渠道管理控制台。
    工作台窗口是 Chrome 独立配置目录（无登录态），默认浏览器才是用户日常
    登录过的浏览器；仅允许打开 PROVIDER_CONSOLE 白名单内的地址。"""
    import webbrowser
    data = request.get_json(silent=True) or {}
    url = data.get("url", "")
    if url not in PROVIDER_CONSOLE.values():
        return jsonify({"ok": False, "error": "仅允许打开预置的渠道控制台地址"}), 400
    webbrowser.open(url)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 开机自启动
# 与桌面快捷方式（create_shortcut.vbs）用同一条命令：wscript.exe + launch.vbs。
# 写入当前用户的 Run 项（不需要管理员权限），登录后静默拉起后端并以 App 窗口打开。
# 用注册表而不是启动文件夹：纯 winreg、无子进程、无 .lnk，路径全 ASCII 不会乱码。
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "AcenterWorkbench"
AUTOSTART_VBS = os.path.join(BASE_DIR, "launch.vbs")


def _autostart_cmd():
    r"""Run 项里要写的命令行：wscript.exe "<仓库>\launch.vbs"。"""
    ws = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                      "System32", "wscript.exe")
    return '"%s" "%s"' % (ws, AUTOSTART_VBS)


def _autostart_read():
    """返回 (enabled, 当前命令行)。非 Windows 或未设置都返回 (False, "")。"""
    if sys.platform != "win32":
        return False, ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as k:
            val, _t = winreg.QueryValueEx(k, AUTOSTART_NAME)
        return True, str(val)
    except OSError:          # 键不存在 / 值不存在
        return False, ""


@bp.route("/autostart")
def autostart_get():
    """开机自启动开关状态；stale=已开启但指向的不是当前这份代码。"""
    enabled, cur = _autostart_read()
    want = _autostart_cmd()
    return jsonify({
        "ok": True,
        "supported": sys.platform == "win32",
        "enabled": enabled,
        "stale": bool(enabled and os.path.normcase(cur) != os.path.normcase(want)),
        "target": os.path.normpath(AUTOSTART_VBS),
        "command": want,
    })


@bp.route("/autostart", methods=["POST"])
def autostart_set():
    """开启/关闭开机自启动（写删 HKCU 的 Run 项）。"""
    if sys.platform != "win32":
        return jsonify({"ok": False, "error": "仅支持 Windows"}), 400
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, _autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
    except OSError as e:
        return jsonify({"ok": False, "error": "写入启动项失败：%s" % e}), 500
    return jsonify({"ok": True, "enabled": enabled,
                    "target": os.path.normpath(AUTOSTART_VBS)})


# ---------------------------------------------------------------- 界面偏好
# 桌面卡片显示/隐藏、排序、配色、壁纸、卡片质感等偏好。以前只存浏览器
# localStorage：换浏览器 / 换入口（Chrome ↔ Edge、--app 窗口 ↔ 普通标签页）
# 就各是各的，重启后「改过的设置没生效」。现在权威副本落到 data/setting/ui.json，
# 前端启动时拉一次，换任何入口都是同一套。
UI_CFG = os.path.join(SETTING_DIR, "ui.json")
# 白名单：只收工作台界面自己的键，前端传别的进来一律忽略
UI_PREF_KEYS = {
    "wb_theme", "wb_wallpaper", "wb_wp_dim", "wb_wp_blur",
    "wb_card_style", "wb_card_alpha", "wb_card_blur",
    "wb_card_order", "wb_card_hidden", "wb_desk_tab", "wb_hotlist_src",
    "wb_dock_hidden", "wb_dock_visible", "wb_news_src",
}


def _ui_load():
    try:
        with open(UI_CFG, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _ui_save(prefs):
    os.makedirs(SETTING_DIR, exist_ok=True)
    # tmp 名字带 pid+纳秒：Flask 是多线程的，两个偏好请求撞在同一时刻写同一个 .tmp
    # 会抛 PermissionError（实测 2026-11-07 桌面连点两个胶囊时出现过）
    tmp = "%s.%d.%d.tmp" % (UI_CFG, os.getpid(), time.time_ns())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prefs, f, ensure_ascii=False, indent=2)
    os.replace(tmp, UI_CFG)          # 原子替换：写一半被打断也不会毁掉旧配置


@bp.route("/ui")
def ui_prefs_get():
    """工作台界面偏好整体读出（前端 init 时拉一次覆盖本地缓存）。"""
    return jsonify({"ok": True, "prefs": _ui_load()})


@bp.route("/ui", methods=["POST"])
def ui_prefs_set():
    """增量落盘。body = {"prefs": {"wb_card_hidden": "[\\"news\\"]"}}。
    值一律按字符串存（与前端 localStorage 同一份表示）；value 为 null 表示删除该键
    （对应「恢复默认」这类操作）。"""
    data = request.get_json(silent=True) or {}
    patch = data.get("prefs")
    if not isinstance(patch, dict):
        return jsonify({"ok": False, "error": "prefs 必须是对象"}), 400
    prefs = _ui_load()
    for k, v in patch.items():
        if k not in UI_PREF_KEYS:
            continue
        if v is None:
            prefs.pop(k, None)
        else:
            prefs[k] = str(v)[:20000]
    _ui_save(prefs)
    return jsonify({"ok": True, "prefs": prefs})


# ---------------------------------------------------------------- Logo 库
@bp.route("/icons")
def icons_list():
    """统一图标库清单（含 manifest 中的 label/分类），图标文件经 /api/setting/res/<file> 提供。"""
    icons = []
    manifest = {}
    manifest_path = os.path.join(ICON_DIR, "_manifest.json")
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as fh:
                manifest = json.load(fh)
        except Exception:
            manifest = {}
    if isinstance(manifest, dict) and manifest:
        for key, meta in manifest.items():
            if not isinstance(meta, dict):
                continue
            f = meta.get("file") or key
            icons.append({
                "key": key, "file": f,
                "label": meta.get("label", ""),
                "category": meta.get("category", "other"),
                "source": meta.get("source", ""),
                "url": "/api/setting/res/" + f,
            })
    else:
        for f in sorted(os.listdir(ICON_DIR)):
            if f.lower().endswith(".png"):
                icons.append({"key": os.path.splitext(f)[0], "file": f, "label": "",
                              "category": "other", "source": "", "url": "/api/setting/res/" + f})
    cat_count = {}
    for ic in icons:
        c = ic.get("category", "other")
        cat_count[c] = cat_count.get(c, 0) + 1
    return jsonify({"ok": True, "icons": icons, "icon_dir": ICON_DIR,
                    "categories": cat_count, "cat_list": ICON_CATEGORIES,
                    "total": len(icons)})


@bp.route("/res/<path:fname>")
def icon_file(fname):
    return send_from_directory(ICON_DIR, fname)


# ---------------------------------------------------------------- 壁纸库（外观页：内置 + 用户上传）
# 内置壁纸随仓库分发（static/wallpaper.*），不打进用户数据目录；
# 用户上传的壁纸落在 data/setting/wallpapers/，元数据存 _manifest.json。
# 注意：当前 workbench 用的 Python 没装 PIL，不能解码图片 —— 只用文件头判格式/尺寸，
# 所以「校验」是字节级白名单，不做像素级重建。
WALLPAPER_DIR = os.path.join(SETTING_DIR, "wallpapers")
WP_MANIFEST = os.path.join(WALLPAPER_DIR, "_manifest.json")
_WP_EXTS = ("png", "jpg", "gif", "bmp", "webp")
# 不限制单张大小（用户要求）：所以上传一律**分块流式落盘**，不整个读进内存 ——
# 几十上百 MB 的图也能收，进程内存不会跟着涨。
_WP_CHUNK = 1 << 20                             # 1MB
_WP_HEAD = 65536                                # 留前 64KB 做文件头校验

BUILTIN_WALLPAPERS = (
    ("wallpaper.jpg", "雪山星空", "高清摄影图"),
    ("wallpaper.png", "深海极光", "tools/make_wallpaper.py 生成"),
)

# 文件头 → 扩展名（webp 需再判 RIFF…WEBP，单独处理）
_IMG_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
)


def _img_kind(raw):
    """按文件头识别图片格式，返回扩展名（png/jpg/gif/bmp/webp）或 None。"""
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    for magic, kind in _IMG_MAGIC:
        if raw.startswith(magic):
            return kind
    return None


def _img_size(raw, kind):
    """仅解析文件头取宽高（不依赖 PIL/Pillow）。解析不出返回 (0, 0)。"""
    try:
        if kind == "png" and len(raw) >= 24:
            return (int.from_bytes(raw[16:20], "big"),
                    int.from_bytes(raw[20:24], "big"))
        if kind == "gif" and len(raw) >= 10:
            return (int.from_bytes(raw[6:8], "little"),
                    int.from_bytes(raw[8:10], "little"))
        if kind == "bmp" and len(raw) >= 26:
            w = int.from_bytes(raw[18:22], "little", signed=True)
            h = int.from_bytes(raw[22:26], "little", signed=True)
            return abs(w), abs(h)
        if kind == "jpg":
            i, n = 2, len(raw)
            while i + 9 < n:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return (int.from_bytes(raw[i + 7:i + 9], "big"),
                            int.from_bytes(raw[i + 5:i + 7], "big"))
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg = int.from_bytes(raw[i + 2:i + 4], "big")
                if seg < 2:
                    break
                i += 2 + seg
        if kind == "webp" and len(raw) >= 30:
            chunk = raw[12:16]
            if chunk == b"VP8 ":
                return (int.from_bytes(raw[26:28], "little") & 0x3FFF,
                        int.from_bytes(raw[28:30], "little") & 0x3FFF)
            if chunk == b"VP8L":
                bits = int.from_bytes(raw[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8X":
                return (int.from_bytes(raw[24:27], "little") + 1,
                        int.from_bytes(raw[27:30], "little") + 1)
    except Exception:
        pass
    return 0, 0


def _img_size_of(path, kind, limit=(1 << 22)):
    """按文件头解析宽高，解析不出就多读一点（最多 limit，默认 4MB）。

    为什么要「多读一点」：JPEG 的 SOF 段在前面一段 APPn/EXIF 之后，EXIF 里塞了大缩略图的
    照片，SOF 可能在几十上百 KB 处。上传路径只保留前 64KB 用于识别格式，
    尺寸解析则从落盘文件再读一次，避免这种图被误判成 0x0（进而被「尺寸太小」拒掉）。
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit)
    except OSError:
        return 0, 0
    return _img_size(raw, kind)


def _wp_manifest():
    try:
        with open(WP_MANIFEST, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _wp_manifest_save(data):
    os.makedirs(WALLPAPER_DIR, exist_ok=True)
    with open(WP_MANIFEST, "w", encoding="utf-8", newline="") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _builtin_wp_list():
    out = []
    for fn, label, note in BUILTIN_WALLPAPERS:
        p = os.path.join(BASE_DIR, "static", fn)
        if not os.path.isfile(p):
            continue
        out.append({"id": "builtin:" + fn, "name": label, "note": note,
                    "builtin": True, "size": os.path.getsize(p),
                    "url": "/static/" + fn})
    return out


def _uploaded_wp_list():
    """已上传壁纸清单：以磁盘为准，manifest 补名称/尺寸（缺条目现场补解析）。"""
    out, man, dirty = [], _wp_manifest(), False
    if os.path.isdir(WALLPAPER_DIR):
        stale_cut = time.time() - 3600
        for fn in sorted(os.listdir(WALLPAPER_DIR)):
            if fn.startswith("_") or fn.startswith("."):
                continue
            p = os.path.join(WALLPAPER_DIR, fn)
            if not os.path.isfile(p):
                continue
            if fn.endswith(".tmp"):               # 上传中断留下的半成品：不入库，顺手清老的
                try:
                    if os.path.getmtime(p) < stale_cut:
                        os.remove(p)
                except OSError:
                    pass
                continue
            meta = man.get(fn)
            if not isinstance(meta, dict):
                with open(p, "rb") as fh:
                    head = fh.read(65536)
                kind = _img_kind(head)
                if kind not in _WP_EXTS:
                    continue
                w, h = _img_size_of(p, kind)
                meta = {"name": fn, "w": w, "h": h,
                        "size": os.path.getsize(p), "at": int(os.path.getmtime(p))}
                man[fn] = meta
                dirty = True
            out.append({"id": "file:" + fn, "name": meta.get("name") or fn,
                        "builtin": False, "size": meta.get("size") or os.path.getsize(p),
                        "w": meta.get("w", 0), "h": meta.get("h", 0),
                        "at": meta.get("at", 0),
                        "url": "/api/setting/wallpaper/" + fn})
    if dirty:
        try:
            _wp_manifest_save(man)
        except Exception:
            pass
    out.sort(key=lambda x: -(x.get("at") or 0))
    return out


@bp.route("/wallpapers")
def wallpapers_list():
    """外观页壁纸库：内置 + 用户上传，前端按 id 选择并写 localStorage。"""
    # 不返回 max_bytes：单张大小不设上限（前端也不再拦）
    return jsonify({"ok": True, "builtin": _builtin_wp_list(),
                    "uploaded": _uploaded_wp_list(),
                    "dir": WALLPAPER_DIR, "exts": list(_WP_EXTS)})


def _wp_stream_to(fh_src, dest_path):
    """分块把上传流写到 dest_path（不整个进内存）。返回 (前 64KB 头, 总字节数)。"""
    head, total = b"", 0
    with open(dest_path, "wb") as out:
        while True:
            chunk = fh_src.read(_WP_CHUNK)
            if not chunk:
                break
            if len(head) < _WP_HEAD:
                head = (head + chunk)[:_WP_HEAD]
            total += len(chunk)
            out.write(chunk)
    return head, total


@bp.route("/wallpapers", methods=["POST"])
def wallpaper_upload():
    """上传壁纸。**不限制单张大小**；分块流式落盘，只留前 64KB 做文件头校验
    （本机无 PIL，不解码像素）。落盘名强制 ASCII，用户原名进 manifest。

    校验顺序是「先落盘、再校验头、不合格就删」——这样无论多大都不吃内存。
    """
    os.makedirs(WALLPAPER_DIR, exist_ok=True)
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"ok": False, "error": "没有收到文件"}), 400
    stem = "wp_%s_%04x" % (time.strftime("%Y%m%d_%H%M%S"), int(time.time() * 1000) & 0xFFFF)
    dest = os.path.join(WALLPAPER_DIR, stem + ".tmp")
    try:
        head, total = _wp_stream_to(f.stream, dest)
    except OSError as e:
        return jsonify({"ok": False, "error": "写入失败：%s" % e}), 500
    if not total:
        try:
            os.remove(dest)
        except OSError:
            pass
        return jsonify({"ok": False, "error": "文件为空"}), 400
    kind = _img_kind(head)
    w, h = _img_size_of(dest, kind) if kind in _WP_EXTS else (0, 0)
    err = None
    if kind not in _WP_EXTS:
        err = "不支持的图片格式（仅限 png / jpg / gif / bmp / webp）"
    elif w < 320 or h < 240:
        err = "尺寸太小（%dx%d），壁纸至少 320x240" % (w, h)
    if err:
        try:
            os.remove(dest)                       # 校验不过就不留半个文件在库里
        except OSError:
            pass
        return jsonify({"ok": False, "error": err}), 400
    fn = stem + "." + kind
    try:
        os.replace(dest, os.path.join(WALLPAPER_DIR, fn))
    except OSError as e:
        return jsonify({"ok": False, "error": "落盘失败：%s" % e}), 500
    man = _wp_manifest()
    man[fn] = {"name": os.path.basename(f.filename)[:120], "w": w, "h": h,
               "size": total, "at": int(time.time())}
    _wp_manifest_save(man)
    return jsonify({"ok": True, "item": {
        "id": "file:" + fn, "name": man[fn]["name"], "builtin": False,
        "size": total, "w": w, "h": h, "at": man[fn]["at"],
        "url": "/api/setting/wallpaper/" + fn}})


@bp.route("/wallpapers/delete", methods=["POST"])
def wallpaper_delete():
    """删除用户上传的壁纸（内置壁纸不可删，前端也不给入口）。"""
    data = request.get_json(silent=True) or {}
    fn = os.path.basename(str(data.get("name") or ""))
    if not fn or fn.startswith("_") or fn.startswith("."):
        return jsonify({"ok": False, "error": "非法文件名"}), 400
    p = os.path.join(WALLPAPER_DIR, fn)
    if not os.path.isfile(p):
        return jsonify({"ok": False, "error": "壁纸不存在"}), 404
    try:
        os.remove(p)
    except OSError as e:
        return jsonify({"ok": False, "error": "删除失败：%s" % e}), 500
    man = _wp_manifest()
    if man.pop(fn, None) is not None:
        try:
            _wp_manifest_save(man)
        except Exception:
            pass
    return jsonify({"ok": True, "deleted": fn})


@bp.route("/wallpaper/<path:fname>")
def wallpaper_file(fname):
    return send_from_directory(WALLPAPER_DIR, fname)


# ---------------------------------------------------------------- Logo 库管理（编辑 / 删除 / 导入）
# manifest 中的 shot* 条目是早期从截图网格等分切出的，行列与名称大量错位（shot3_50-53
# 与 shot3_60-63 标签完全重复），这里提供逐个编辑纠偏 + AI 截图导入（视觉模型识别名称、
# 后端等分切图、前端确认后入库），不再依赖盲切猜名。
MANIFEST_PATH = os.path.join(ICON_DIR, "_manifest.json")
STAGING_DIR = os.path.join(ICON_DIR, "_staging")

# AI 识别用的视觉模型候选（按优先级；glm-4.6v 即配图审核在用的那个，实战可靠）。
# 也可由前端指定 provider+model，但必须在 llm.json 的 providers 里存在，避免拿本机当探针。
VISION_CANDIDATES = [
    ("bigmodel", "glm-4.6v"),
    ("bitdeer", "moonshotai/Kimi-K3"),
    ("nv", "meta/llama-3.2-90b-vision-instruct"),
    ("bai", "deepseek-v4-flash-vision-exp"),
]


def _vision_candidates(want_p="", want_m=""):
    """Logo 识别的渠道+模型候选（按优先级去重）：
    前端显式指定 > 模型配置页给 logo_vision 分配的 > 内置兜底清单。"""
    cfg = load_llm()
    providers = cfg.get("providers", {})
    asg = (cfg.get("apps") or {}).get("logo_vision") or {}
    cands = []
    for p, m in [(want_p, want_m),
                 (asg.get("provider"), asg.get("model"))] + VISION_CANDIDATES:
        if p and m and p in providers and (p, m) not in cands:
            cands.append((p, m))
    return cands, providers

# 细分分类清单（新增/编辑/AI 识别都从这里选，避免分类随意发散）
ICON_CATEGORIES = [
    "券商", "银行", "支付", "加密货币", "行情交易", "财经资讯",
    "新闻资讯", "社交媒体", "视频娱乐", "社区论坛", "开发者",
    "科技数码", "游戏", "工具", "其他",
]
_CAT_SET = set(ICON_CATEGORIES)


def _norm_cat(c):
    c = str(c or "").strip()
    return c if c in _CAT_SET else "其他"


_IMPORT_PROMPT = (
    "这是一张应用图标（logo）墙的截图。请识别其中每个图标的名称（App 名或品牌名），\n"
    "并按它们在图中排布的规则网格给出位置。只输出严格 JSON，不要任何解释：\n"
    '{"rows": 行数, "cols": 列数, "items": [{"row": 从0开始的行号, '
    '"col": 从0开始的列号, "name": "官方名称", "category": "分类"}]}\n'
    "要求：rows/cols 为整数且不小于1、不大于20；item 数量与图中图标一一对应，一个不漏；"
    "名称用官方简体中文或英文，不要描述性文字；category 只能从这份清单里选：\n"
    + "、".join(ICON_CATEGORIES) + "。"
)

# 批量重识别：把库内图标拼成网格图，让视觉模型逐个认出名称与分类
_RELABEL_PROMPT = (
    "图中的网格拼贴了若干个 App 图标（logo），按从左到右、从上到下的行列排布，可能有空格。\n"
    "请逐个识别每个非空格子里的图标。只输出严格 JSON，不要任何解释：\n"
    '{"rows": 行数, "cols": 列数, "items": [{"row": 从0开始的行号, '
    '"col": 从0开始的列号, "name": "官方名称", "category": "分类"}]}\n'
    "要求：rows/cols 为整数；items 覆盖所有非空格子，一个不漏；"
    "名称用官方简体中文或英文；认不出的图标 name 填空字符串；"
    "category 只能从这份清单里选：" + "、".join(ICON_CATEGORIES) + "。"
)


def _load_manifest():
    if not os.path.exists(MANIFEST_PATH):
        return {}
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _save_manifest(m):
    os.makedirs(ICON_DIR, exist_ok=True)
    tmp = MANIFEST_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, MANIFEST_PATH)          # 原子替换，避免写一半损坏整个图标库索引


def _unique_key(m, key):
    base, n = key, 2
    while key in m:
        key = "%s-%d" % (base, n)
        n += 1
    return key


def _slug_key(name):
    """名称 → 安全文件 key：\\w 在 Unicode 下含中文，直接保留；其余折叠为下划线。"""
    import re
    s = re.sub(r"[^\w-]+", "_", (name or "").strip(), flags=re.UNICODE).strip("_")
    return s or "icon"


def _read_image_b64(data):
    """dataURL 或裸 base64 → (PIL.Image, raw_bytes)；非法图片抛 ValueError。"""
    import base64
    import io
    if not data:
        raise ValueError("缺少图片数据")
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    raw = base64.b64decode(data, validate=False)
    from PIL import Image
    img = Image.open(io.BytesIO(raw))
    img.load()
    return img, raw


def _save_png(img, path):
    """统一转存为 png（RGBA），统一图标格式与体积。"""
    if img.mode not in ("RGBA", "RGB"):
        img = img.convert("RGBA")
    img.save(path, "PNG")


@bp.route("/icons/update", methods=["POST"])
def icons_update():
    """编辑图标条目：{key, label?, category?, new_key?}。
    new_key 重命名时会同步改名文件（目标已存在则拒绝，不覆盖）。"""
    data = request.get_json(silent=True) or {}
    key = str(data.get("key") or "")
    m = _load_manifest()
    if key not in m:
        return jsonify({"ok": False, "error": f"图标不存在: {key}"}), 404
    meta = m[key]
    old_file = meta.get("file") or (key + ".png")
    old_path = os.path.join(ICON_DIR, old_file)

    new_key = str(data.get("new_key") or "").strip()
    if new_key and new_key != key:
        new_key = _slug_key(new_key)
        if new_key in m:
            return jsonify({"ok": False, "error": f"key 已被占用: {new_key}"}), 400
        ext = os.path.splitext(old_file)[1] or ".png"
        new_file = new_key + ext
        new_path = os.path.join(ICON_DIR, new_file)
        if os.path.exists(new_path):
            return jsonify({"ok": False, "error": f"同名文件已存在: {new_file}"}), 400
        try:
            if os.path.exists(old_path):
                os.replace(old_path, new_path)   # 同盘改名，原子
            else:
                new_file = old_file              # 文件本来就不在，只改索引不动文件
        except OSError as e:
            return jsonify({"ok": False, "error": f"文件改名失败: {e}"}), 500
        del m[key]
        meta = dict(meta, file=new_file)
        key = new_key
    if "label" in data:
        meta["label"] = str(data.get("label") or "").strip()
    if "category" in data:
        meta["category"] = str(data.get("category") or "other").strip() or "other"
    meta["edited_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    m[key] = meta
    _save_manifest(m)
    return jsonify({"ok": True, "key": key, "icon": {
        "key": key, "file": meta.get("file", ""), "label": meta.get("label", ""),
        "category": meta.get("category", "other"),
        "url": "/api/setting/res/" + meta.get("file", "")}})


@bp.route("/icons/delete", methods=["POST"])
def icons_delete():
    """删除图标条目与对应文件（ai/shot 等手工库内容，不含正在被 apps.json 引用的判断——
    那类图标在 /static/icons/，不在这个库）。"""
    data = request.get_json(silent=True) or {}
    key = str(data.get("key") or "")
    m = _load_manifest()
    if key not in m:
        return jsonify({"ok": False, "error": f"图标不存在: {key}"}), 404
    f = m[key].get("file") or (key + ".png")
    del m[key]
    _save_manifest(m)
    try:
        p = os.path.join(ICON_DIR, f)
        if os.path.isfile(p):
            os.remove(p)
    except OSError:
        pass                                    # 索引已删，残留文件不影响展示
    return jsonify({"ok": True, "key": key})


@bp.route("/icons/add", methods=["POST"])
def icons_add():
    """手动新增/替换图标：{image: base64|dataURL, label, category?, key?, replace_key?}。
    replace_key 提供时为替换该条目图片（label 可同时更新）。"""
    data = request.get_json(silent=True) or {}
    label = str(data.get("label") or "").strip()
    category = str(data.get("category") or "other").strip() or "other"
    try:
        img, _raw = _read_image_b64(data.get("image"))
    except Exception as e:
        return jsonify({"ok": False, "error": f"图片无效: {e}"}), 400
    m = _load_manifest()
    replace_key = str(data.get("replace_key") or "").strip()
    if replace_key:
        if replace_key not in m:
            return jsonify({"ok": False, "error": f"要替换的图标不存在: {replace_key}"}), 404
        key = replace_key
        fname = m[key].get("file") or (key + ".png")
    else:
        if not label:
            return jsonify({"ok": False, "error": "缺少名称"}), 400
        key = _slug_key(str(data.get("key") or label))
        key = _unique_key(m, key)
        fname = key + ".png"
    _save_png(img, os.path.join(ICON_DIR, fname))
    m[key] = dict(m.get(key) or {}, file=fname, label=label, category=category,
                  source=str(data.get("source") or "manual"),
                  added_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    _save_manifest(m)
    return jsonify({"ok": True, "key": key, "icon": {
        "key": key, "file": fname, "label": label, "category": category,
        "url": "/api/setting/res/" + fname}})


def _vision_identify(provider, model, data_url):
    """调视觉模型识别截图网格，返回解析后的 dict（rows/cols/items）。
    请求体与普通 chat/completions 同源，仅 content 为图文数组。"""
    c = load_llm()["providers"].get(provider)
    if not c:
        raise ValueError(f"未配置的渠道: {provider}")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": data_url}},
            {"type": "text", "text": _IMPORT_PROMPT},
        ]}],
        "max_tokens": 4096, "temperature": 0,
    }
    req = urllib.request.Request(
        c["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_llm_headers(c), method="POST")
    with _OPENER.open(req, timeout=120) as r:
        d = json.loads(r.read().decode("utf-8"))
    text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    if isinstance(text, list):                   # 部分渠道分段返回
        text = "".join(str(p.get("text") or "") for p in text if isinstance(p, dict))
    text = text.strip()
    if text.startswith("```"):                   # 剥掉 markdown 代码围栏
        text = text.strip("`").lstrip("json\n").strip()
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("模型未返回 JSON")
    out = json.loads(text[i:j + 1])
    rows, cols = int(out.get("rows") or 0), int(out.get("cols") or 0)
    items = out.get("items") or []
    if not (1 <= rows <= 20 and 1 <= cols <= 20) or not items:
        raise ValueError(f"网格参数无效: rows={rows} cols={cols}")
    return {"rows": rows, "cols": cols, "items": items}


@bp.route("/icons/ai-import", methods=["POST"])
def icons_ai_import():
    """AI 智能导入第一步：截图 → 视觉模型识别名称 → 等分网格切图 → 暂存候选。

    入参 {image: base64|dataURL, provider?, model?}。
    切图落 _staging/<sid>/，返回 {sid, rows, cols, items:[{r,c,name,file,url}]}；
    用户在前端确认/改名后调 /icons/ai-commit 正式入库，未确认的暂存由下次导入清理。
    """
    data = request.get_json(silent=True) or {}
    try:
        img, _raw = _read_image_b64(data.get("image"))
    except Exception as e:
        return jsonify({"ok": False, "error": f"图片无效: {e}"}), 400

    want_p, want_m = str(data.get("provider") or ""), str(data.get("model") or "")
    cands, cfg_providers = _vision_candidates(want_p, want_m)
    if not cands:
        return jsonify({"ok": False, "error": "没有已配置 Key 的视觉模型渠道"}), 400

    import base64
    import io
    import uuid

    buf = io.BytesIO()
    if img.mode not in ("RGBA", "RGB"):
        img = img.convert("RGBA")
    img.save(buf, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    _cleanup_staging()                           # 顺手清掉上一次导入遗留的暂存

    result, last_err = None, None
    for p, m in cands:                           # 按优先级逐个试，识别失败自动换下一个
        try:
            result = _vision_identify(p, m, data_url)
            used = {"provider": p, "model": m}
            break
        except Exception as e:
            last_err = f"{p}/{m}: {e}"
    if result is None:
        return jsonify({"ok": False, "error": "识别失败（所有视觉渠道）", "detail": last_err}), 502

    sid = uuid.uuid4().hex[:12]
    sdir = os.path.join(STAGING_DIR, sid)
    os.makedirs(sdir, exist_ok=True)
    with open(os.path.join(sdir, "_src.png"), "wb") as fh:
        fh.write(buf.getvalue())
    rows, cols = result["rows"], result["cols"]
    W, H = img.size
    items = []
    for it in result["items"]:
        try:
            r, c, name = int(it.get("row", -1)), int(it.get("col", -1)), str(it.get("name") or "").strip()
        except (TypeError, ValueError):
            continue
        if not (0 <= r < rows and 0 <= c < cols) or not name:
            continue
        cell = img.crop((round(c * W / cols), round(r * H / rows),
                         round((c + 1) * W / cols), round((r + 1) * H / rows)))
        fname = f"{sid}_{r}_{c}.png"
        _save_png(cell, os.path.join(sdir, fname))
        items.append({"r": r, "c": c, "name": name, "category": _norm_cat(it.get("category")),
                      "file": fname,
                      "url": f"/api/setting/staging/{sid}/{fname}"})
    if not items:
        shutil.rmtree(sdir, ignore_errors=True)
        return jsonify({"ok": False, "error": "识别结果里没有可用图标"}), 502
    return jsonify({"ok": True, "sid": sid, "rows": rows, "cols": cols,
                    "used": used, "items": items})


@bp.route("/icons/ai-commit", methods=["POST"])
def icons_ai_commit():
    """AI 导入第二步：确认入库 {sid, category?, overwrite?, items:[{r, c, name, category?}]}。
    按 r/c 从暂存取切图；key=slug(name)，同名条目默认覆盖（替换图片与名称，用于重导修正），
    overwrite=false 则加序号避开；每个 item 可单独指定 category 覆盖全局值。"""
    data = request.get_json(silent=True) or {}
    sid = str(data.get("sid") or "")
    sdir = os.path.join(STAGING_DIR, sid)
    if not sid or not os.path.isdir(sdir):
        return jsonify({"ok": False, "error": "导入会话不存在或已过期"}), 404
    category = _norm_cat(data.get("category"))
    overwrite = bool(data.get("overwrite", True))
    chosen = data.get("items") or []
    if not isinstance(chosen, list) or not chosen:
        return jsonify({"ok": False, "error": "没有要导入的图标"}), 400
    m = _load_manifest()
    added, skipped = [], []
    try:
        for it in chosen:
            name = str(it.get("name") or "").strip()
            fname = f"{sid}_{int(it.get('r'))}_{int(it.get('c'))}.png"
            src = os.path.join(sdir, fname)
            if not name or not os.path.isfile(src):
                skipped.append({"name": name, "reason": "missing"})
                continue
            cat = _norm_cat(it.get("category")) if it.get("category") else category
            base = _slug_key(name)
            if overwrite and base in m:          # 同名覆盖：重导同一张截图可直接修正旧条目
                key = base
            else:
                key = _unique_key(m, base)
            dest = (m[key].get("file") if key in m else None) or (key + ".png")
            os.replace(src, os.path.join(ICON_DIR, dest))
            m[key] = dict(m.get(key) or {}, file=dest, label=name, category=cat,
                          source="ai_import", added_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            added.append({"key": key, "label": name, "category": cat, "file": dest,
                          "url": "/api/setting/res/" + dest})
        _save_manifest(m)
    finally:
        shutil.rmtree(sdir, ignore_errors=True)  # 无论成功与否都清掉本次暂存
    return jsonify({"ok": True, "added": added, "skipped": skipped, "count": len(added)})


def _relabel_grid(keys, m):
    """把选中条目的图标拼成规则网格图，返回 (data_url, grid) ，grid[r][c]=key（空缺为 None）。"""
    from PIL import Image
    n = len(keys)
    cols = max(4, min(10, int(n ** 0.5) + (1 if int(n ** 0.5) ** 2 < n else 0)))
    rows = (n + cols - 1) // cols
    CELL = 112
    sheet = Image.new("RGB", (cols * CELL, rows * CELL), (255, 255, 255))
    grid = [[None] * cols for _ in range(rows)]
    import io as _io
    import base64 as _b64
    for i, key in enumerate(keys):
        r, c = divmod(i, cols)
        p = os.path.join(ICON_DIR, (m.get(key) or {}).get("file") or (key + ".png"))
        if not os.path.isfile(p):
            grid[r][c] = None              # 文件缺失当空格，模型侧不占格
            continue
        grid[r][c] = key
        try:
            im = Image.open(p).convert("RGBA")
            im.thumbnail((CELL - 8, CELL - 8))
            sheet.paste(im, ((c * CELL) + (CELL - im.width) // 2,
                             (r * CELL) + (CELL - im.height) // 2), im)
        except Exception:
            grid[r][c] = None              # 坏文件当空格处理
    buf = _io.BytesIO()
    sheet.save(buf, "PNG")
    return "data:image/png;base64," + _b64.b64encode(buf.getvalue()).decode("ascii"), grid


@bp.route("/icons/ai-relabel", methods=["POST"])
def icons_ai_relabel():
    """批量重识别：{keys?, dry_run?} 或 {apply: [{key, name?, category?}]}。

    dry_run：把 keys（默认全部）拼成网格图调视觉模型，返回建议 [{key, old_label,
    old_category, name, category, url, source}]，不改库；
    apply：把前端确认后的建议直接写入 manifest（label/category，可选同时改名 new_key）。
    """
    data = request.get_json(silent=True) or {}
    apply_list = data.get("apply")
    if isinstance(apply_list, list):
        m = _load_manifest()
        done, skipped = [], []
        for it in apply_list:
            key = str(it.get("key") or "")
            if key not in m:
                skipped.append({"key": key, "reason": "not_found"})
                continue
            meta = m[key]
            if it.get("name"):
                meta["label"] = str(it["name"]).strip()
            if it.get("category"):
                meta["category"] = _norm_cat(it["category"])
            meta["edited_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            m[key] = meta
            done.append({"key": key, "label": meta.get("label", ""),
                         "category": meta.get("category", "其他")})
        _save_manifest(m)
        return jsonify({"ok": True, "applied": done, "skipped": skipped, "count": len(done)})

    m = _load_manifest()
    want = data.get("keys")
    keys = [k for k in (want if isinstance(want, list) and want else list(m.keys())) if k in m]
    keys = [k for k in keys if not k.startswith("_")]
    if not keys:
        return jsonify({"ok": False, "error": "没有可识别的图标"}), 400
    if len(keys) > 100:
        return jsonify({"ok": False, "error": f"一次最多识别 100 个（当前 {len(keys)}），请缩小范围"}), 400

    data_url, grid = _relabel_grid(keys, m)
    want_p, want_m = str(data.get("provider") or ""), str(data.get("model") or "")
    cands, cfg_providers = _vision_candidates(want_p, want_m)
    if not cands:
        return jsonify({"ok": False, "error": "没有已配置 Key 的视觉模型渠道"}), 400

    result, last_err, used = None, None, None
    payload_prompt = _RELABEL_PROMPT
    for p, mm in cands:
        try:
            c = load_llm()["providers"].get(p)
            payload = {
                "model": mm,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": payload_prompt},
                ]}],
                "max_tokens": 4096, "temperature": 0,
            }
            req = urllib.request.Request(
                c["base_url"].rstrip("/") + "/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=_llm_headers(c), method="POST")
            with _OPENER.open(req, timeout=180) as resp:
                d = json.loads(resp.read().decode("utf-8"))
            text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
            if isinstance(text, list):
                text = "".join(str(pp.get("text") or "") for pp in text if isinstance(pp, dict))
            text = text.strip()
            if text.startswith("```"):
                text = text.strip("`").lstrip("json\n").strip()
            i2, j2 = text.find("{"), text.rfind("}")
            if i2 < 0 or j2 <= i2:
                raise ValueError("模型未返回 JSON")
            out = json.loads(text[i2:j2 + 1])
            pos = {(int(x.get("row", -1)), int(x.get("col", -1))): x for x in (out.get("items") or [])}
            result = pos
            used = {"provider": p, "model": mm}
            break
        except Exception as e:
            last_err = f"{p}/{mm}: {e}"
    if result is None:
        return jsonify({"ok": False, "error": "识别失败（所有视觉渠道）", "detail": last_err}), 502

    suggestions = []
    nrows = len(grid)
    ncols = len(grid[0]) if grid else 0
    for r in range(nrows):
        for c in range(ncols):
            key = grid[r][c]
            if not key:
                continue
            hit = result.get((r, c)) or {}
            name = str(hit.get("name") or "").strip()
            cat = _norm_cat(hit.get("category"))
            meta = m.get(key) or {}
            suggestions.append({
                "key": key, "old_label": meta.get("label", ""),
                "old_category": meta.get("category", "其他"),
                "name": name, "category": cat, "known": bool(name),
                "file": meta.get("file", ""), "url": "/api/setting/res/" + meta.get("file", ""),
            })
    known = sum(1 for s in suggestions if s["known"])
    return jsonify({"ok": True, "used": used, "total": len(suggestions), "known": known,
                    "suggestions": suggestions})


def _cleanup_staging(max_age_hours=6):
    """清理超过 max_age_hours 的遗留暂存会话（用户导入后没确认也不留垃圾）。"""
    try:
        if not os.path.isdir(STAGING_DIR):
            return
        cutoff = time.time() - max_age_hours * 3600
        for name in os.listdir(STAGING_DIR):
            p = os.path.join(STAGING_DIR, name)
            try:
                if os.path.getmtime(p) < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
    except Exception:
        pass


@bp.route("/staging/<sid>/<path:fname>")
def staging_file(sid, fname):
    """导入候选切图预览（仅 _staging 下单层文件，拒绝路径穿越）。"""
    if not sid or "/" in sid or "\\" in sid or sid.startswith("_"):
        from flask import abort
        abort(404)
    return send_from_directory(os.path.join(STAGING_DIR, sid), fname)


# ---------------------------------------------------------------- 资源管理
# 各应用的数据文件位置：data/ 开头 = 工作台仓库内（data/<name>/），其余 = personal 根下相对路径
APP_DATA_PATHS = {
    "workbench": ["data/setting"],
    "todo": ["data/todo"],
    "media": ["media/app/backend/data/media_publisher.db"],
    "finacal": ["finacal/data/stock_wealth.db"],
    "health": ["health/app/data/health.db"],
    "housing": ["house/data/house_price.json"],
    "career": ["career/app/backend/data/career.db"],
    "assets": ["assets/app/data/assets.db"],
    "accounts": ["accounts/app/data/accounts.db"],
}

# 工作台运行时状态（server.py 注册蓝图时通过 bind_workbench 注入，避免循环导入）
_WB = {"load_apps": None, "procs": None, "pid_by_port": None,
       "refresh_states": None, "log_dir": None, "port": None}


def bind_workbench(**kw):
    _WB.update(kw)


def _dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _resolve_data_paths(app_id):
    """返回某应用的数据路径绝对路径列表（存在与否都返回，由调用方判存）。"""
    out = []
    for rel in APP_DATA_PATHS.get(app_id, []):
        out.append(os.path.join(BASE_DIR, *rel.split("/")) if rel.startswith("data/")
                   else os.path.normpath(os.path.join(BASE_DIR, "..", "personal", *rel.split("/"))))
    return out


def _fmt_mb(n):
    return round(n / (1024 * 1024), 2)


_mem_cache = {}          # pid -> (ts, mem_mb)，5 秒缓存，避免频繁查询


def _pid_mem_mb(pid):
    """进程工作集内存（MB）。ctypes 直调 psapi，无子进程（tasklist 会挂起堆积）。"""
    if not pid:
        return 0.0
    now = time.time()
    hit = _mem_cache.get(int(pid))
    if hit and now - hit[0] < 5:
        return hit[1]
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        class PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            mem = 0.0
        else:
            try:
                pmc = PMC()
                pmc.cb = ctypes.sizeof(pmc)
                mem = (round(pmc.WorkingSetSize / (1024 * 1024), 1)
                       if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb) else 0.0)
            finally:
                kernel32.CloseHandle(h)
    except Exception:
        mem = 0.0
    _mem_cache[int(pid)] = (now, mem)
    return mem


def _app_pid(app_id, port):
    """应用进程 PID：工作台自己 / 工作台拉起的记录 / 按端口定位。"""
    if app_id == "workbench":
        return os.getpid()
    proc = (_WB["procs"] or {}).get(app_id)
    if proc is not None and proc.poll() is None:
        return proc.pid
    return _WB["pid_by_port"](port) if _WB["pid_by_port"] else None


@bp.route("/resources")
def resources():
    """各应用的存储（数据文件 + 日志）与内存占用；全部在后端算好，前端只渲染。"""
    if not _WB["load_apps"]:
        return jsonify({"ok": False, "error": "工作台状态未绑定"}), 500
    cfg = _WB["load_apps"]()
    states = _WB["refresh_states"]()
    log_dir = _WB["log_dir"]

    rows = []
    total_mem = total_data = total_log = 0.0

    def add_row(app_id, name, port, running):
        nonlocal total_mem, total_data, total_log
        pid = _app_pid(app_id, port) if running else None
        mem = _pid_mem_mb(pid)
        data = sum(_dir_size(p) if os.path.isdir(p) else _file_sz(p)
                   for p in _resolve_data_paths(app_id))
        if app_id == "workbench":
            log = sum(_file_sz(os.path.join(log_dir, f))
                      for f in (os.listdir(log_dir) if os.path.isdir(log_dir) else [])
                      if f.startswith("workbench"))
        else:
            log = _file_sz(os.path.join(log_dir, f"{app_id}.log"))
        total_mem += mem
        total_data += data
        total_log += log
        rows.append({"id": app_id, "name": name, "port": port, "running": running,
                     "pid": pid, "mem_mb": mem, "data_mb": _fmt_mb(data), "log_mb": _fmt_mb(log)})

    add_row("workbench", "工作台", _WB["port"], True)
    for a in cfg["apps"]:
        add_row(a["id"], a["name"], a.get("port"), bool(states.get(a["id"])))

    # 前端：浏览器里工作台窗口的进程（按 AcenterWorkbench 专属配置识别）。
    # 窗口未打开时统计不到，不显示这一行。
    fprocs, fmem = _frontend_procs()
    if fprocs:
        pdata = _frontend_data_bytes()
        total_mem += fmem
        total_data += pdata
        rows.append({"id": "frontend", "name": "前端（浏览器窗口）", "port": None,
                     "running": True, "pid": None, "procs": fprocs,
                     "mem_mb": fmem, "data_mb": _fmt_mb(pdata), "log_mb": 0.0})

    # 前端（浏览器窗口）置顶，工作台固定其下，其余应用按内存排序
    order = {"frontend": 0, "workbench": 1}
    rows.sort(key=lambda r: (order.get(r["id"], 2), -r["mem_mb"], -r["data_mb"], r["name"]))
    return jsonify({
        "ok": True, "rows": rows,
        "total_mem_mb": round(total_mem, 1),
        "total_data_mb": _fmt_mb(total_data),
        "total_log_mb": _fmt_mb(total_log),
    })


def _file_sz(path):
    try:
        return os.path.getsize(path) if os.path.isfile(path) else 0
    except OSError:
        return 0


# ---------------------------------------------------------------- 前端（浏览器窗口）
# launch.vbs 用 AcenterWorkbench 专属配置目录打开浏览器，命令行里带该路径的
# chrome/msedge 进程就是工作台前端，不会混入用户日常浏览的标签页。
def frontend_profile_dir():
    local = os.environ.get("LOCALAPPDATA", "")
    return os.path.join(local, "AcenterWorkbench", "Profile") if local else ""


_FRONTEND_TTL = 10.0     # 进程查询缓存秒数（PowerShell 冷启动约 1s，不宜每次请求都查）
_frontend_cache = {"ts": 0.0, "procs": 0, "mem_mb": 0.0}
_frontend_data_cache = {"ts": 0.0, "bytes": 0}


def _frontend_procs():
    """工作台浏览器窗口的 (进程数, 内存MB)。PowerShell CIM 按命令行识别，带缓存。"""
    if sys.platform != "win32":
        return 0, 0.0
    now = time.time()
    if now - _frontend_cache["ts"] < _FRONTEND_TTL:
        return _frontend_cache["procs"], _frontend_cache["mem_mb"]
    procs, mem = 0, 0.0
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
              "Where-Object { $_.CommandLine -like '*AcenterWorkbench*' } | "
              "Select-Object -Property ProcessId,WorkingSetSize | ConvertTo-Json -Compress")
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        data = json.loads(out.decode("utf-8", "ignore") or "null")
        items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        for it in items:
            procs += 1
            mem += (it.get("WorkingSetSize") or 0) / (1024 * 1024)
    except Exception:
        pass
    _frontend_cache.update(ts=now, procs=procs, mem_mb=round(mem, 1))
    return procs, _frontend_cache["mem_mb"]


def _frontend_data_bytes():
    """浏览器为工作台窗口落盘的数据（专属配置目录大小，字节），60 秒缓存。"""
    profile = frontend_profile_dir()
    if not profile or not os.path.isdir(profile):
        return 0
    now = time.time()
    if now - _frontend_data_cache["ts"] < 60:
        return _frontend_data_cache["bytes"]
    b = _dir_size(profile)
    _frontend_data_cache.update(ts=now, bytes=b)
    return b
