# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

ANALYTICS_PLATFORMS = ("baijiahao", "weixin", "toutiao", "toutiao_micro")
_analytics_chrome_page_id = None
# 本模块「自建」的抓取标签页 id 集合：轮次结束统一关闭，避免页面在浏览器里越积越多。
# 只记 create_chrome_debug_tab / open_in_chrome 拉起的页；复用用户已打开的标签页
# （如 find_existing_toutiao_index_page 找到的头条主页）不进集合，绝不能替用户关掉。
_analytics_created_page_ids = set()
BAIJIAHAO_CONTENT_URL = "https://baijiahao.baidu.com/builder/rc/content?currentPage=1&pageSize=10&search=&type=&collection=&startDate=&endDate="
TOUTIAO_INDEX_PATH = "/profile_v4/index"

METRIC_LABELS = {
    "impressions": ["展现量", "展现次数", "展现", "展示量", "展示", "曝光量", "曝光", "推荐量", "推荐", "播放展现"],
    "reads": [
        "累计阅读(播放)量", "累计阅读量", "阅读播放量", "图文页阅读人数", "图文页阅读次数",
        "阅读人数", "阅读次数", "阅读量", "阅读", "浏览量", "浏览", "播放量", "播放",
        "打开次数", "打开人数", "点击量", "点击", "访问",
    ],
    "likes": ["点赞量", "点赞", "在看数", "在看", "赞", "喜欢"],
    "comments": ["评论量", "评论", "留言量", "留言"],
    "shares": ["分享量", "分享次数", "分享人数", "分享", "转发量", "转发"],
    "followers": ["总粉丝量", "粉丝量", "粉丝", "关注人数", "关注者"],
    "followers_delta": ["新增粉丝", "新增关注人数", "新增关注", "净增关注人数", "涨粉", "净增粉丝"],
}

_METRIC_LABEL_FLAT = sorted(
    {label for labels in METRIC_LABELS.values() for label in labels},
    key=len,
    reverse=True,
)


def metric_label_pattern(labels=None):
    target_labels = labels or _METRIC_LABEL_FLAT
    return "|".join(
        re.escape(label).replace(r"\(", r"[\(（]").replace(r"\)", r"[\)）]")
        for label in target_labels
        if label
    )


def analytics_now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def analytics_today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def parse_metric_number(value):
    """
    将平台页面里的中文/英文数字压成整数。支持 1.2万、3万+、2,345、10k、1.5w、--。
    """
    if value is None:
        return 0
    text = str(value).strip()
    if not text or text in ("-", "--", "—", "暂无", "无"):
        return 0
    text = text.replace(",", "").replace("，", "").replace("+", "")
    text = text.replace("次", "").replace("人", "").replace("个", "")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*([万亿千kKmMwW]?)", text)
    if not m:
        return 0
    number = float(m.group(1))
    unit = m.group(2).lower()
    if unit in ("万", "w"):
        number *= 10000
    elif unit == "亿":
        number *= 100000000
    elif unit == "千":
        number *= 1000
    elif unit == "k":
        number *= 1000
    elif unit == "m":
        number *= 1000000
    return int(round(number))


def safe_rate(numerator, denominator):
    numerator = float(numerator or 0)
    denominator = float(denominator or 0)
    if denominator <= 0:
        return 0
    return round(numerator / denominator, 6)


def normalize_metric_title(title):
    text = re.sub(r"\s+", "", str(title or "").lower())
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", text)


def parse_metric_date(value):
    text = str(value or "").strip()
    if not text:
        return analytics_today()
    now = datetime.datetime.now()
    if "今天" in text:
        return now.strftime("%Y-%m-%d")
    if "昨天" in text:
        return (now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    m = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(?<!\d)(\d{1,2})[-/.月](\d{1,2})(?:日)?", text)
    if m:
        return "%04d-%02d-%02d" % (now.year, int(m.group(1)), int(m.group(2)))
    return analytics_today()


def extract_metric_from_context(text, labels):
    """
    从一个文本片段内按指标标签提取数字。平台 DOM 不稳定，先使用宽松的 label 邻近匹配。
    """
    if not text:
        return 0
    normalized = re.sub(r"\s+", " ", str(text))
    number = r"(-?\d+(?:[\.,]\d+)?\s*[万亿千kKmMwW]?\+?)"
    any_metric = metric_label_pattern()
    forward_count = len(re.findall(r"(?:%s)\s*[:：]?\s*%s" % (any_metric, number), normalized))
    reverse_count = len(re.findall(number + r"\s*(?:%s)" % any_metric, normalized))
    prefer_reverse = reverse_count > forward_count
    for label in labels:
        label_pattern = metric_label_pattern([label])
        forward = re.search(label_pattern + r"\s*[:：]?\s*" + number, normalized)
        reverse = re.search(number + r"\s*" + label_pattern, normalized)
        for m in ([reverse, forward] if prefer_reverse else [forward, reverse]):
            if m:
                group = m.group(1)
                value = parse_metric_number(group)
                if value or re.search(r"\b0\b", str(group)):
                    return value
    return 0


def has_metric_signal(metrics):
    return any(metrics.get(k) for k in ("impressions", "reads", "likes", "comments", "shares", "followers", "followers_delta"))


def split_creator_text_blocks(raw_text):
    lines = [re.sub(r"\s+", " ", line).strip() for line in str(raw_text or "").splitlines()]
    lines = [line for line in lines if line]
    blocks = []
    for idx in range(len(lines)):
        window = " ".join(lines[idx: idx + 10])
        if len(window) > 12:
            blocks.append(window[:1200])
    if not blocks and raw_text:
        blocks.append(re.sub(r"\s+", " ", str(raw_text))[:2000])
    return blocks[:300]


def find_article_for_block(block, articles):
    normalized_block = normalize_metric_title(block)
    best = None
    best_score = 0
    for article in articles:
        title = article.get("title") or ""
        norm = normalize_metric_title(title)
        if len(norm) < 4:
            continue
        score = 0
        if norm in normalized_block:
            score = len(norm)
        else:
            prefix = norm[: min(len(norm), 16)]
            if len(prefix) >= 6 and prefix in normalized_block:
                score = len(prefix)
            else:
                # 平台经常截断标题，取连续 8 字以上的片段做弱匹配。
                for size in (14, 12, 10, 8):
                    if len(norm) < size:
                        continue
                    for start in range(0, max(1, len(norm) - size + 1), max(1, size // 2)):
                        part = norm[start:start + size]
                        if part and part in normalized_block:
                            score = max(score, size)
                            break
                    if score:
                        break
        if score > best_score:
            best_score = score
            best = article
    return best if best_score >= 6 else None


def metric_dict_from_context(context):
    metrics = {}
    for key, labels in METRIC_LABELS.items():
        metrics[key] = extract_metric_from_context(context, labels)
    metrics["ctr"] = safe_rate(metrics.get("reads"), metrics.get("impressions"))
    engagement = (metrics.get("likes") or 0) + (metrics.get("comments") or 0) + (metrics.get("shares") or 0)
    metrics["interaction_rate"] = safe_rate(engagement, metrics.get("reads"))
    metrics["follower_rate"] = safe_rate(metrics.get("followers_delta"), metrics.get("reads"))
    return metrics


def metric_dict_from_label_values(label_values):
    """
    将结构化 DOM 中抽出来的 {label: value} 转成统一指标。
    """
    metrics = {key: 0 for key in METRIC_LABELS.keys()}
    if not isinstance(label_values, dict):
        label_values = {}
    for raw_label, raw_value in label_values.items():
        label = normalize_metric_title(raw_label)
        if not label:
            continue
        for key, aliases in METRIC_LABELS.items():
            for alias in aliases:
                alias_norm = normalize_metric_title(alias)
                if alias_norm and (alias_norm == label or alias_norm in label or label in alias_norm):
                    value = parse_metric_number(raw_value)
                    if value or str(raw_value).strip() in ("0", "0.0"):
                        metrics[key] = max(metrics.get(key) or 0, value)
                    break
    metrics["ctr"] = safe_rate(metrics.get("reads"), metrics.get("impressions"))
    engagement = (metrics.get("likes") or 0) + (metrics.get("comments") or 0) + (metrics.get("shares") or 0)
    metrics["interaction_rate"] = safe_rate(engagement, metrics.get("reads"))
    metrics["follower_rate"] = safe_rate(metrics.get("followers_delta"), metrics.get("reads"))
    return metrics


def metric_dict_from_toutiao_recent_work(label_values):
    """
    今日头条首页「最近作品」卡片字段：
    展现量 -> impressions，阅读量 -> reads，评论 -> comments，点赞 -> likes。
    顶部的粉丝数、总阅读(播放)量、累计收益不是单篇作品数据，不能混入这里。
    """
    metrics = {key: 0 for key in METRIC_LABELS.keys()}
    if not isinstance(label_values, dict):
        label_values = {}
    for raw_label, raw_value in label_values.items():
        label = normalize_metric_title(raw_label)
        value = parse_metric_number(raw_value)
        if "展现" in label:
            metrics["impressions"] = max(metrics.get("impressions") or 0, value)
        elif "阅读" in label or "播放" in label:
            metrics["reads"] = max(metrics.get("reads") or 0, value)
        elif "评论" in label:
            metrics["comments"] = max(metrics.get("comments") or 0, value)
        elif "点赞" in label or label == "赞":
            metrics["likes"] = max(metrics.get("likes") or 0, value)
    metrics["ctr"] = safe_rate(metrics.get("reads"), metrics.get("impressions"))
    engagement = (metrics.get("likes") or 0) + (metrics.get("comments") or 0) + (metrics.get("shares") or 0)
    metrics["interaction_rate"] = safe_rate(engagement, metrics.get("reads"))
    metrics["follower_rate"] = safe_rate(metrics.get("followers_delta"), metrics.get("reads"))
    return metrics


def is_baijiahao_content_date_line(line):
    text = str(line or "").strip()
    return bool(re.match(r"^20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}(?:日)?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$", text))


def is_simple_metric_number(line):
    return bool(re.match(r"^-?\d+(?:[\.,]\d+)?\s*[万亿千kKmMwW]?\+?$", str(line or "").strip()))


def collapse_repeated_title(title):
    text = re.sub(r"\s+", " ", str(title or "")).strip()
    compact = normalize_metric_title(text)
    if len(compact) >= 8 and len(compact) % 2 == 0:
        half = len(compact) // 2
        if compact[:half] == compact[half:]:
            raw_half = len(text) // 2
            if normalize_metric_title(text[:raw_half]) == compact[:half]:
                return text[:raw_half].strip()
    return text


def should_skip_baijiahao_title(line):
    text = str(line or "").strip()
    if not text:
        return True
    nav_words = (
        "首页", "内容管理", "作品管理", "话题管理", "素材管理", "原创保护", "互动管理", "评论管理",
        "私信管理", "粉丝管理", "消息管理", "数据中心", "内容分析", "消息分析", "号主页分析",
        "变现中心", "收入中心", "成长中心", "学习中心", "个人中心", "更多", "发布作品",
        "切换", "全部", "搜索", "筛选", "标题", "状态", "发布时间", "操作", "更多数据",
    )
    status_words = ("已发布", "审核中", "未通过", "草稿", "图文", "视频", "动态", "原创", "转载")
    if text in nav_words or text in status_words:
        return True
    if text.startswith(("百度首页", "规则中心", "服务协议", "社区规范", "侵权反馈", "隐私协议", "京公网", "互联网新闻", "©", "Copyright")):
        return True
    if re.search(r"(推荐量|阅读量|评论量|点赞量|分享量|展现量|播放量|累计|总粉丝量|上一页|下一页|跳转|当前页)", text):
        return True
    return is_simple_metric_number(text) or is_baijiahao_content_date_line(text)


def metric_dict_from_baijiahao_content_values(values):
    metrics = {key: 0 for key in METRIC_LABELS.keys()}
    metrics["impressions"] = int(values[0] or 0) if len(values) > 0 else 0
    metrics["reads"] = int(values[1] or 0) if len(values) > 1 else 0
    metrics["comments"] = int(values[2] or 0) if len(values) > 2 else 0
    metrics["likes"] = int(values[3] or 0) if len(values) > 3 else 0
    metrics["shares"] = int(values[4] or 0) if len(values) > 4 else 0
    metrics["ctr"] = safe_rate(metrics.get("reads"), metrics.get("impressions"))
    engagement = (metrics.get("likes") or 0) + (metrics.get("comments") or 0) + (metrics.get("shares") or 0)
    metrics["interaction_rate"] = safe_rate(engagement, metrics.get("reads"))
    metrics["follower_rate"] = safe_rate(metrics.get("followers_delta"), metrics.get("reads"))
    return metrics


def baijiahao_content_state(raw_text):
    text = str(raw_text or "")
    total_match = re.search(r"共\s*(\d+)\s*篇", text)
    dates = re.findall(r"20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}(?:日)?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?", text)
    return {
        "total": int(total_match.group(1)) if total_match else None,
        "article_rows": len(dates),
        "has_content_tabs": bool(re.search(r"(全部\s+图文|已发布\s+待发布|待发布\s+未通过|已撤回\s+草稿)", text)),
    }


def baijiahao_content_has_article_signal(raw_text):
    state = baijiahao_content_state(raw_text)
    if not state.get("has_content_tabs"):
        return False
    if not state.get("total") or state.get("total") <= 0:
        return False
    text = str(raw_text or "")
    return bool(
        state.get("article_rows")
        and re.search(r"20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}(?:日)?\s+\d{1,2}:\d{2}", text)
        and re.search(r"(已发布|待发布|未通过|已撤回|草稿)", text)
        and re.search(r"(内容加热|查看评论|详细数据|加入合集|更多)", text)
    )


def extract_baijiahao_content_metrics(raw_text, articles):
    """
    百家号「内容管理 -> 作品管理」列表页。
    页面列顺序一般是：推荐量、阅读量、评论量、点赞量、分享量。
    """
    lines = [re.sub(r"\s+", " ", line.replace("\u00a0", " ")).strip() for line in str(raw_text or "").splitlines()]
    lines = [line for line in lines if line]
    items = []
    warnings = []
    if not lines:
        return [], ["百家号作品管理页面为空"]

    for idx, line in enumerate(lines):
        if not is_baijiahao_content_date_line(line):
            continue
        metric_date = parse_metric_date(line)
        title = ""
        for j in range(idx - 1, max(-1, idx - 8), -1):
            candidate = collapse_repeated_title(lines[j])
            if not should_skip_baijiahao_title(candidate):
                title = candidate
                break
        if not title:
            continue

        context = " ".join(lines[max(0, idx - 8): min(len(lines), idx + 18)])
        metrics = metric_dict_from_context(context)
        has_content_values = False
        if not has_metric_signal(metrics):
            values = []
            for j in range(idx + 1, min(len(lines), idx + 16)):
                if is_baijiahao_content_date_line(lines[j]):
                    break
                if is_simple_metric_number(lines[j]):
                    values.append(parse_metric_number(lines[j]))
                    if len(values) >= 5:
                        break
            if len(values) >= 5:
                metrics = metric_dict_from_baijiahao_content_values(values)
                has_content_values = True
        if not has_metric_signal(metrics) and not has_content_values:
            continue

        article = find_article_for_block(title, articles)
        article_id = article["id"] if article else None
        final_title = (article.get("title") if article else title) or title
        items.append({
            "article_id": article_id,
            "title": final_title[:180],
            "metric_date": metric_date,
            "metrics": metrics,
            "raw_context": context[:1600],
            "match": "baijiahao_content" if article_id else "baijiahao_content_unmatched",
        })

    if not items:
        warnings.append("未从百家号作品管理解析到文章数据")
    elif any(not item.get("article_id") for item in items):
        warnings.append("部分百家号作品管理记录未匹配到本地文章，已按作品标题保留")
    return items, warnings


def is_weixin_publish_date_line(line):
    text = str(line or "").strip()
    return bool(re.match(r"^(今天|昨天|星期[一二三四五六日天])(?:\s+\d{1,2}:\d{2})?$", text) or re.match(r"^20\d{2}年\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?$", text))


def parse_weixin_publish_record_date(line):
    text = str(line or "").strip()
    if re.match(r"^星期[一二三四五六日天]", text):
        mapping = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
        weekday = mapping.get(text[2:3])
        if weekday is not None:
            now = datetime.datetime.now()
            delta = (now.weekday() - weekday) % 7
            return (now - datetime.timedelta(days=delta)).strftime("%Y-%m-%d")
    return parse_metric_date(text)


def is_weixin_publish_metric_token(line):
    text = str(line or "").strip()
    if re.match(r"^[¥￥]\s*-?\d+(?:[\.,]\d+)?$", text):
        return True
    return bool(re.match(r"^-?\d+(?:[\.,]\d+)?\s*[万亿千kKmMwW]?\+?$", text))


def is_weixin_publish_money_token(line):
    return bool(re.match(r"^[¥￥]\s*-?\d+(?:[\.,]\d+)?$", str(line or "").strip()))


def is_weixin_publish_badge(line):
    return str(line or "").strip() in ("已发表", "原创", "付费", "转载", "广告", "赞赏", "合集")


def should_skip_weixin_publish_title(line):
    text = str(line or "").strip()
    if not text:
        return True
    if text in ("首页", "内容管理", "草稿箱", "素材库", "发表记录", "原创", "合集", "互动管理", "数据分析", "收入变现", "账号成长", "设置与开发", "新的功能", "通知中心"):
        return True
    if text.startswith(("全部 ", "已通知 ", "未通知 ", "置顶 ", "关于腾讯", "Copyright", "服务协议", "规则中心")):
        return True
    if re.search(r"下一页|跳转|上传日志|反馈官号", text):
        return True
    return is_weixin_publish_metric_token(text) or is_weixin_publish_badge(text) or is_weixin_publish_date_line(text)


def metric_dict_from_weixin_publish_values(values):
    metrics = {key: 0 for key in METRIC_LABELS.keys()}
    metrics["reads"] = int(values[0] or 0) if len(values) > 0 else 0
    metrics["likes"] = int(values[1] or 0) if len(values) > 1 else 0
    metrics["shares"] = int(values[2] or 0) if len(values) > 2 else 0
    metrics["impressions"] = int(values[3] or 0) if len(values) > 3 else 0
    metrics["comments"] = int(values[4] or 0) if len(values) > 4 else 0
    metrics["ctr"] = safe_rate(metrics.get("reads"), metrics.get("impressions"))
    engagement = (metrics.get("likes") or 0) + (metrics.get("comments") or 0) + (metrics.get("shares") or 0)
    metrics["interaction_rate"] = safe_rate(engagement, metrics.get("reads"))
    metrics["follower_rate"] = safe_rate(metrics.get("followers_delta"), metrics.get("reads"))
    return metrics


def extract_weixin_appmsgpublish_metrics(raw_text, articles):
    """
    微信公众号「内容管理 -> 发表记录」的文章行是固定数字列，行内通常不重复表头。
    顺序按页面列处理：阅读人数、点赞人数、分享人数、推荐人数、留言条数、赞赏相关。
    """
    lines = [re.sub(r"\s+", " ", line.replace("\u00a0", " ")).strip() for line in str(raw_text or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return [], ["微信公众号发表记录页面为空"]

    start = 0
    for idx, line in enumerate(lines):
        if line.startswith("置顶 "):
            start = idx + 1
            break
        if line == "发表记录":
            start = idx + 1

    items = []
    warnings = []
    current_date = analytics_today()
    i = start
    stop_words = ("关于腾讯", "Copyright")
    while i < len(lines):
        line = lines[i]
        if line.startswith(stop_words):
            break
        if is_weixin_publish_date_line(line):
            current_date = parse_weixin_publish_record_date(line)
            i += 1
            continue
        if should_skip_weixin_publish_title(line):
            i += 1
            continue

        title = line[:180]
        j = i + 1
        while j < len(lines) and is_weixin_publish_badge(lines[j]):
            j += 1

        values = []
        raw_values = []
        while j < len(lines) and is_weixin_publish_metric_token(lines[j]):
            token = lines[j]
            raw_values.append(token)
            if not is_weixin_publish_money_token(token):
                values.append(parse_metric_number(token))
            j += 1

        if len(values) < 5:
            i += 1
            continue

        article = find_article_for_block(title, articles)
        article_id = article["id"] if article else None
        final_title = (article.get("title") if article else title) or title
        metrics = metric_dict_from_weixin_publish_values(values)
        item = {
            "article_id": article_id,
            "title": final_title[:180],
            "metric_date": current_date,
            "metrics": metrics,
            "raw_context": ("%s %s" % (title, " ".join(raw_values))).strip()[:1600],
            "match": "weixin_appmsgpublish" if article_id else "weixin_appmsgpublish_unmatched",
        }
        items.append(item)
        i = j

    if not items:
        warnings.append("未从微信公众号发表记录解析到文章数据")
    elif any(not item.get("article_id") for item in items):
        warnings.append("部分微信公众号发表记录未匹配到本地文章，已按发表标题保留")
    return items, warnings


def metric_quality_score(metrics, context=""):
    keys = ("impressions", "reads", "likes", "comments", "shares", "followers", "followers_delta")
    nonzero = sum(1 for k in keys if metrics.get(k))
    total = sum(int(metrics.get(k) or 0) for k in keys)
    return nonzero * 1000000 + min(total, 999999) + min(len(context or ""), 2000)


def article_metric_context(block, title):
    text = re.sub(r"\s+", " ", str(block or "")).strip()
    title_text = str(title or "").strip()
    if not text or not title_text:
        return text
    idx = text.find(title_text)
    if idx >= 0:
        text = text[max(0, idx - 30):]
    cut_patterns = [
        r"\s+近期数据\b",
        r"\s+数据总览\b",
        r"\s+累计投稿量\b",
        r"\s+累计阅读",
        r"\s+总粉丝量\b",
        r"\s+热门任务\b",
        r"\s+热门话题\b",
        r"\s+快捷导航\b",
        r"\s+更多\s+评论\b",
        r"\s+更多\s+私信\b",
    ]
    for pattern in cut_patterns:
        m = re.search(pattern, text)
        if m and m.start() > 20:
            text = text[:m.start()]
            break
    return text.strip()


def aggregate_metric_context(raw_text):
    blocks = split_creator_text_blocks(raw_text)
    candidates = []
    for block in blocks:
        if re.search(r"(数据总览|近期数据|累计阅读|总粉丝量|新增粉丝|粉丝量|累计投稿|近30天)", block):
            candidates.append(block)
    if candidates:
        return " ".join(candidates[:8])
    return re.sub(r"\s+", " ", str(raw_text or ""))[:5000]


def extract_creator_metrics_from_text(platform, raw_text, articles):
    blocks = split_creator_text_blocks(raw_text)
    best_by_article = {}
    items = []
    warnings = []

    for block in blocks:
        article = find_article_for_block(block, articles)
        if not article:
            continue
        local_context = article_metric_context(block, article.get("title") or "")
        metrics = metric_dict_from_context(local_context)
        if not has_metric_signal(metrics):
            continue
        item = {
            "article_id": article["id"],
            "title": article.get("title") or "",
            "metric_date": parse_metric_date(local_context),
            "metrics": metrics,
            "raw_context": local_context[:1200],
            "match": "title",
        }
        current = best_by_article.get(article["id"])
        if not current or metric_quality_score(metrics, block) > metric_quality_score(current.get("metrics") or {}, current.get("raw_context") or ""):
            best_by_article[article["id"]] = item

    items.extend(best_by_article.values())

    aggregate_context = aggregate_metric_context(raw_text)
    aggregate_metrics = metric_dict_from_context(aggregate_context)
    if has_metric_signal(aggregate_metrics):
        if not items:
            warnings.append("未匹配到本地文章标题，已记录平台汇总数据")
        items.append({
            "article_id": None,
            "title": PLATFORM_NAMES.get(platform, platform) + "平台汇总",
            "metric_date": analytics_today(),
            "metrics": aggregate_metrics,
            "raw_context": aggregate_context[:1600],
            "match": "aggregate",
        })

    if not items:
        warnings.append("未从页面文本中解析到可用指标；已保存原始快照")
    return items, warnings


def structured_item_title(item):
    title = str((item or {}).get("title") or "").strip()
    if title:
        return title
    text = str((item or {}).get("text") or "").strip()
    if not text:
        return ""
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    metric_words = "|".join([re.escape(label) for labels in METRIC_LABELS.values() for label in labels[:4]])
    for line in lines[:8]:
        if re.search(metric_words, line):
            continue
        if re.search(r"^\d+(?:\.\d+)?[万亿千kKmMwW]?$", line):
            continue
        if len(normalize_metric_title(line)) >= 4:
            return line[:120]
    return ""


def extract_metrics_from_structured_items(platform, structured_items, articles):
    """
    从平台专用 DOM 抽取结果中生成指标项。支持未匹配本地文章的“平台文章”保留。
    """
    best_by_key = {}
    items = []
    warnings = []
    for raw in structured_items or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        label_values = raw.get("metrics") or {}
        has_metric_columns = False
        if platform == "toutiao":
            if raw.get("source") != "toutiao_recent_work":
                continue
            metrics = metric_dict_from_toutiao_recent_work(label_values)
            has_metric_columns = bool(label_values)
        elif platform == "weixin":
            metrics = metric_dict_from_context(text)
            if not has_metric_signal(metrics):
                metrics = metric_dict_from_label_values(label_values)
        else:
            metrics = metric_dict_from_label_values(label_values)
            if not has_metric_signal(metrics):
                metrics = metric_dict_from_context(text)
        if platform == "baijiahao" and raw.get("source") == "baijiahao_article_item":
            counts = raw.get("counts") or []
            if len(counts) >= 5:
                metrics = metric_dict_from_baijiahao_content_values([parse_metric_number(v) for v in counts[:5]])
                has_metric_columns = True
        if not has_metric_signal(metrics) and not has_metric_columns:
            continue
        title = structured_item_title(raw)
        metric_date = parse_metric_date(str(raw.get("date") or "") + " " + text)
        match_source = raw.get("source") or "structured"
        article = find_article_for_block((title + "\n" + text).strip(), articles)
        article_id = article["id"] if article else None
        if article:
            title = article.get("title") or title
            match_source = "structured_title"
        if not title:
            title = PLATFORM_NAMES.get(platform, platform) + "未命名作品"
        if not article_id and normalize_metric_title(title).endswith("平台汇总"):
            match_source = "aggregate"
        item = {
            "article_id": article_id,
            "title": title[:180],
            "metric_date": metric_date,
            "metrics": metrics,
            "raw_context": text[:1600],
            "match": match_source if article_id else (match_source + "_unmatched"),
        }
        dedupe_key = "%s|%s|%s" % (article_id or 0, normalize_metric_title(title)[:80], metric_date)
        current = best_by_key.get(dedupe_key)
        if not current or metric_quality_score(metrics, text) > metric_quality_score(current.get("metrics") or {}, current.get("raw_context") or ""):
            best_by_key[dedupe_key] = item

    items.extend(best_by_key.values())
    unmatched = [item for item in items if not item.get("article_id") and "aggregate" not in str(item.get("match") or "")]
    if unmatched:
        warnings.append("部分创作中心作品未匹配到本地文章，已按平台标题保留")
    return items, warnings


def merge_metric_items(primary_items, fallback_items):
    merged = {}
    for item in (primary_items or []) + (fallback_items or []):
        title = item.get("title") or ""
        metric_date = item.get("metric_date") or analytics_today()
        match = item.get("match") or ""
        key = "%s|%s|%s|%s" % (
            item.get("article_id") or 0,
            normalize_metric_title(title)[:80],
            metric_date,
            "aggregate" if "aggregate" in match else "article",
        )
        current = merged.get(key)
        if not current or metric_quality_score(item.get("metrics") or {}, item.get("raw_context") or "") > metric_quality_score(current.get("metrics") or {}, current.get("raw_context") or ""):
            merged[key] = item
    return list(merged.values())


def get_creator_page_text(page):
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": """
        (() => {
          try {
          const visible = el => {
            if (!el || typeof el.getBoundingClientRect !== 'function') return false;
            const s = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
          };
          const textOf = el => {
            if (!el || typeof el !== 'object') return '';
            const attr = name => (typeof el.getAttribute === 'function' ? el.getAttribute(name) : '');
            return String((el.innerText || el.textContent || el.value || el.title || attr('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
          };
          const cards = Array.from(document.querySelectorAll('article,section,tr,li,.card,.item,[class*="card"],[class*="item"],[class*="article"],[class*="data"],[class*="stat"]'))
            .filter(visible)
            .map(el => textOf(el))
            .filter(t => t && t.length >= 6)
            .slice(0, 120);
          const metricAliases = {
            impressions: ['展现量','展现次数','展现','展示量','展示','曝光量','曝光','推荐量','推荐'],
            reads: ['累计阅读(播放)量','累计阅读量','图文页阅读人数','图文页阅读次数','阅读人数','阅读次数','阅读量','阅读','浏览量','播放量','打开次数','打开人数'],
            likes: ['点赞量','点赞','在看数','在看','赞'],
            comments: ['评论量','评论','留言量','留言'],
            shares: ['分享量','分享次数','分享人数','分享','转发量','转发'],
            followers: ['总粉丝量','粉丝量','粉丝','关注人数'],
            followers_delta: ['新增粉丝','新增关注人数','新增关注','净增关注人数','涨粉']
          };
          const allAliases = Object.values(metricAliases).flat();
          const hasMetricWord = text => allAliases.some(alias => String(text || '').includes(alias));
          const numRe = /^[-+]?\\d+(?:[\\.,]\\d+)?\\s*[万亿千kKmMwW]?\\+?$/;
          const normalize = s => String(s || '').replace(/\\s+/g, ' ').trim();
          const extractPairs = root => {
            const out = {};
            const nodes = Array.from(root.querySelectorAll('span,div,p,td,th,li,label,strong,b,em'));
            const vals = nodes.map(el => ({el, text: normalize(textOf(el))})).filter(v => v.text);
            for (let i = 0; i < vals.length; i++) {
              const label = vals[i].text;
              if (!allAliases.some(a => label.includes(a))) continue;
              let value = '';
              const inline = label.match(/(?:展现量|展现次数|展现|展示量|曝光量|曝光|推荐量|推荐|累计阅读\\(播放\\)量|累计阅读量|图文页阅读人数|图文页阅读次数|阅读人数|阅读次数|阅读量|阅读|浏览量|播放量|打开次数|打开人数|点赞量|点赞|在看数|在看|评论量|评论|留言量|留言|分享量|分享次数|分享人数|分享|转发量|转发|总粉丝量|粉丝量|粉丝|关注人数|新增粉丝|新增关注人数|新增关注|净增关注人数|涨粉)\\s*[:：]?\\s*([-+]?\\d+(?:[\\.,]\\d+)?\\s*[万亿千kKmMwW]?\\+?)/);
              if (inline) value = inline[1];
              if (!value) {
                const reverse = label.match(/([-+]?\\d+(?:[\\.,]\\d+)?\\s*[万亿千kKmMwW]?\\+?)\\s*(?:展现量|展现次数|展现|展示量|曝光量|曝光|推荐量|推荐|累计阅读\\(播放\\)量|累计阅读量|图文页阅读人数|图文页阅读次数|阅读人数|阅读次数|阅读量|阅读|浏览量|播放量|打开次数|打开人数|点赞量|点赞|在看数|在看|评论量|评论|留言量|留言|分享量|分享次数|分享人数|分享|转发量|转发|总粉丝量|粉丝量|粉丝|关注人数|新增粉丝|新增关注人数|新增关注|净增关注人数|涨粉)/);
                if (reverse) value = reverse[1];
              }
              if (!value) {
                for (let j = i + 1; j < Math.min(vals.length, i + 5); j++) {
                  if (numRe.test(vals[j].text)) { value = vals[j].text; break; }
                }
              }
              if (!value) {
                for (let j = i - 1; j >= Math.max(0, i - 4); j--) {
                  if (hasMetricWord(vals[j].text)) break;
                  if (numRe.test(vals[j].text)) { value = vals[j].text; break; }
                }
              }
              if (value) out[label.slice(0, 32)] = value;
            }
            return out;
          };
          const titleFrom = root => {
            const titleNodes = Array.from(root.querySelectorAll('[title],a,h1,h2,h3,h4,.title,[class*="title"],[class*="name"],[class*="article"]'));
            for (const el of titleNodes) {
              const t = normalize(el.getAttribute('title') || textOf(el));
              if (t && t.length >= 4 && !hasMetricWord(t) && !/^\\d/.test(t)) return t.slice(0, 140);
            }
            const lines = normalize(textOf(root)).split(' ');
            for (const line of lines.slice(0, 20)) {
              if (line && line.length >= 4 && !hasMetricWord(line) && !numRe.test(line)) return line.slice(0, 140);
            }
            return '';
          };
          const rowItems = Array.from(document.querySelectorAll('tr,[role="row"]'))
            .filter(visible)
            .map(row => {
              const text = textOf(row);
              const metrics = extractPairs(row);
              return {source:'row', title:titleFrom(row), text, metrics};
            })
            .filter(v => v.text && Object.keys(v.metrics || {}).length);
          const cardItems = Array.from(document.querySelectorAll('article,section,li,.card,.item,[class*="card"],[class*="item"],[class*="article"],[class*="work"],[class*="content"],[class*="data"]'))
            .filter(visible)
            .map(card => {
              const text = textOf(card);
              const metrics = extractPairs(card);
              return {source:'card', title:titleFrom(card), text, metrics};
            })
            .filter(v => v.text && Object.keys(v.metrics || {}).length)
            .slice(0, 80);
          const structured = rowItems.concat(cardItems)
            .filter((v, idx, arr) => arr.findIndex(x => x.text === v.text) === idx)
            .slice(0, 120);
          const baijiahaoItems = Array.from(document.querySelectorAll('[class*="articleItem"]'))
            .filter(visible)
            .map(item => {
              const titleEl = item.querySelector('.title,[class*="articleTitle"] a,[class*="articleTitle"]');
              const timeEl = item.querySelector('.time,[class*="time"]');
              const countEls = Array.from(item.querySelectorAll('.count-item')).filter(visible);
              const counts = countEls.map(el => normalize(textOf(el))).filter(Boolean);
              return {
                source: 'baijiahao_article_item',
                title: normalize(titleEl ? textOf(titleEl) : ''),
                date: normalize(timeEl ? textOf(timeEl) : ''),
                text: textOf(item),
                metrics: {
                  '推荐量': counts[0] || '',
                  '阅读量': counts[1] || '',
                  '评论量': counts[2] || '',
                  '点赞量': counts[3] || '',
                  '分享量': counts[4] || ''
                },
                counts
              };
            })
            .filter(v => v.text && (v.title || v.date || (v.counts || []).length))
            .slice(0, 80);
          const toutiaoItems = Array.from(document.querySelectorAll('.recent-works-item'))
            .filter(visible)
            .map(item => {
              const timeEl = item.querySelector('.timeline-info .time,.time');
              const typeText = normalize(textOf(item.querySelector('.timeline-info') || ''));
              const titleEl = item.querySelector('.content-title,.content,[class*="content-wrap"]');
              const metricMap = {};
              Array.from(item.querySelectorAll('.recent-works-item-data-item')).filter(visible).forEach(metric => {
                const countEl = metric.querySelector('.count');
                const labelEl = metric.querySelector('.label');
                const label = normalize(labelEl ? textOf(labelEl) : '').replace(/[：:]/g, '');
                const count = normalize(countEl ? textOf(countEl) : '');
                if (label) metricMap[label] = count;
              });
              return {
                source: 'toutiao_recent_work',
                title: normalize(titleEl ? textOf(titleEl) : ''),
                date: normalize(timeEl ? textOf(timeEl) : ''),
                work_type: /微头条/.test(typeText) ? 'toutiao_micro' : (/文章/.test(typeText) ? 'toutiao_article' : ''),
                text: textOf(item),
                metrics: metricMap
              };
            })
            .filter(v => v.text && v.title && Object.keys(v.metrics || {}).length)
            .slice(0, 30);
          return {
            title: document.title || '',
            url: location.href,
            text: String(document.body && (document.body.innerText || document.body.textContent) || '').slice(0, 90000),
            cards,
            structured: baijiahaoItems.concat(toutiaoItems).concat(structured)
          };
          } catch (err) {
            return {
              title: document.title || '',
              url: location.href,
              text: String(document.body && (document.body.innerText || document.body.textContent) || '').slice(0, 90000),
              cards: [],
              structured: [],
              error: String((err && (err.stack || err.message)) || err || 'unknown')
            };
          }
        })()
        """,
        "returnByValue": True,
    }, timeout=20)
    value = ((result.get("result") or {}).get("result") or {}).get("value") or {}
    return {
        "title": value.get("title") or page.get("title") or "",
        "url": value.get("url") or page.get("url") or "",
        "text": value.get("text") or "",
        "cards": value.get("cards") or [],
        "structured": value.get("structured") or [],
        "error": value.get("error") or "",
    }


def creator_payload_has_metric_signal(payload, platform=None):
    text = ((payload or {}).get("text") or "") + "\n" + "\n".join((payload or {}).get("cards") or [])
    if len(text.strip()) < 80:
        return False
    if platform == "baijiahao":
        url = (payload or {}).get("url") or ""
        if "/builder/rc/content" in url:
            return baijiahao_content_has_article_signal(text)
        return bool(re.search(r"最新作品[\s\S]{0,800}(推荐量|阅读量|点赞量|评论量|分享量)\s*[:：]?\s*\d", text))
    if platform == "toutiao":
        if "profile_v4/index" in ((payload or {}).get("url") or ""):
            if any((item or {}).get("source") == "toutiao_recent_work" for item in ((payload or {}).get("structured") or [])):
                return True
            return bool(re.search(r"\d{2}-\d{2}\s+\d{2}:\d{2}\s+发布了(?:文章|微头条)[\s\S]{0,800}展现量[\s\S]{0,200}阅读量[\s\S]{0,160}评论[\s\S]{0,160}点赞", text))
        return False
    if platform == "weixin" and "appmsgpublish" in ((payload or {}).get("url") or ""):
        return bool(re.search(r"(发表记录|群发记录|已发表|图文消息|阅读|分享|留言|在看|点赞)", text))
    if re.search(r"(阅读量|推荐量|展现量|播放量|评论量|点赞量|分享量|累计阅读|总粉丝量|粉丝量)\s*[:：]?\s*\d", text):
        return True
    if re.search(r"\d+(?:\.\d+)?\s*[万亿千kKmMwW]?\s*(?:阅读|播放|粉丝|评论|点赞|分享|推荐|展现)", text):
        return True
    return False


def wait_for_creator_metrics_payload(page, platform=None, timeout=8):
    deadline = time.time() + timeout
    payload = {}
    empty_payload = None
    empty_since = None
    while True:
        payload = get_creator_page_text(page)
        if platform == "baijiahao" and "/builder/rc/content" in ((payload or {}).get("url") or ""):
            text = ((payload or {}).get("text") or "") + "\n" + "\n".join((payload or {}).get("cards") or [])
            if baijiahao_content_has_article_signal(text):
                return payload
            state = baijiahao_content_state(text)
            if state.get("has_content_tabs") and state.get("total") == 0:
                empty_payload = payload
                empty_since = empty_since or time.time()
                if time.time() - empty_since >= 15.0 and time.time() >= deadline:
                    return empty_payload
            else:
                empty_since = None
            if time.time() >= deadline:
                return empty_payload or payload
            time.sleep(0.8)
            continue
        if creator_payload_has_metric_signal(payload, platform=platform):
            return payload
        if time.time() >= deadline:
            return empty_payload or payload
        time.sleep(0.8)


def get_weixin_token_state(page):
    """
    从微信公众号后台页面 URL、链接、表单和页面源码里提取动态 token。
    """
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": """
        (() => {
          const clean = s => String(s || '').replace(/token=\\d+/g, 'token=*').slice(0, 180);
          const candidates = [location.href];
          const selectors = 'a[href],link[href],iframe[src],script[src],form[action]';
          Array.from(document.querySelectorAll(selectors)).forEach(el => {
            ['href', 'src', 'action'].forEach(attr => {
              const v = el.getAttribute(attr);
              if (v) candidates.push(v);
            });
          });
          const html = String(document.documentElement && document.documentElement.innerHTML || '');
          const joined = candidates.join('\\n') + '\\n' + html.slice(0, 180000);
          const match = joined.match(/(?:[?&]|&amp;)token=(\\d{3,})/);
          let source = '';
          if (match) {
            source = candidates.find(v => new RegExp('(?:[?&]|&amp;)token=' + match[1]).test(v)) || location.href;
          }
          return {
            token: match ? match[1] : '',
            url: location.href,
            title: document.title || '',
            source: clean(source),
            candidate_count: candidates.length,
            has_login_hint: /扫码|登录|二维码|账号密码|微信扫一扫/.test(document.body && document.body.innerText || '')
          };
        })()
        """,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=15)
    return result.get("result", {}).get("result", {}).get("value") or {}


def navigate_weixin_appmsgpublish_page(page, timeout=14):
    """
    微信公众号文章数据入口：内容管理 -> 发表记录。
    登录后的 token 是动态的，先从当前后台页提取，再直达 appmsgpublish 列表页。
    """
    deadline = time.time() + timeout
    last_state = {}
    last_page = page
    while time.time() < deadline:
        fresh = chrome_page_by_id((last_page or {}).get("id")) or last_page
        last_page = fresh
        try:
            last_state = get_weixin_token_state(fresh)
        except Exception as exc:
            last_state = {"error": str(exc)}
        token = last_state.get("token")
        if token:
            target_url = "https://mp.weixin.qq.com/cgi-bin/appmsgpublish?sub=list&begin=0&count=10&token=%s&lang=zh_CN" % urllib.parse.quote(str(token))
            send_chrome_command(fresh["webSocketDebuggerUrl"], "Page.navigate", {"url": target_url}, timeout=12)
            navigated = wait_for_page_url(fresh, "appmsgpublish", timeout=12)
            time.sleep(1.8)
            return {
                "ok": True,
                "mode": "direct_appmsgpublish",
                "url": (navigated or {}).get("url") or target_url,
                "source": last_state.get("source"),
                "page_title": last_state.get("title"),
            }
        time.sleep(0.8)
    return {
        "ok": False,
        "skipped": True,
        "reason": "weixin_token_not_found",
        "state": last_state,
    }


def navigate_baijiahao_content_page(page):
    """
    百家号文章数据入口：内容管理 -> 作品管理。
    """
    fresh = chrome_page_by_id((page or {}).get("id")) or page
    send_chrome_command(fresh["webSocketDebuggerUrl"], "Page.navigate", {"url": BAIJIAHAO_CONTENT_URL}, timeout=12)
    navigated = wait_for_page_url(fresh, "/builder/rc/content", timeout=12)
    time.sleep(1.8)
    return {
        "ok": True,
        "mode": "direct_baijiahao_content",
        "url": (navigated or {}).get("url") or BAIJIAHAO_CONTENT_URL,
    }


def maybe_navigate_creator_metrics_page(page, platform):
    """
    在创作者中心内轻量点击数据入口。失败不阻塞抓取，仍保存当前页快照。
    """
    if platform not in ("baijiahao", "weixin", "toutiao"):
        return {"ok": False, "skipped": True, "reason": "platform_not_supported"}
    if platform == "baijiahao":
        return navigate_baijiahao_content_page(page)
    if platform == "weixin":
        direct = navigate_weixin_appmsgpublish_page(page)
        if direct.get("ok"):
            return direct
        app_log("warn", "analytics.weixin_appmsgpublish_direct_failed", state=direct)
    if platform == "toutiao":
        return {
            "ok": False,
            "skipped": True,
            "reason": "toutiao_index_recent_works",
            "url": (page or {}).get("url"),
        }
    targets = {
        "weixin": ["发表记录", "内容管理", "已发表", "图文消息", "数据", "数据分析", "内容与互动", "内容分析", "图文分析", "统计"],
    }.get(platform) or []
    expression = """
    (() => {
      const targets = __TARGETS__;
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('a,button,span,div,li,[role="button"],[role="menuitem"],[class*="menu"],[class*="nav"]'));
      const scored = nodes.map(el => {
        if (!visible(el)) return null;
        const text = textOf(el);
        if (!text || text.length > 80) return null;
        let score = 0;
        for (const target of targets) {
          if (text === target) score += 160;
          else if (text.includes(target)) score += 80;
        }
        const href = el.getAttribute('href') || '';
        const cls = String(el.className || '');
        const desc = [text, href, cls, el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
        if (/data|stat|analysis|analytics|content|article|publish|appmsg|material/i.test(desc)) score += 28;
        if (/登录|扫码|退出|删除|取消|帮助|客服|消息|评论/.test(text)) score -= 120;
        const r = el.getBoundingClientRect();
        if (r.left < 280 || r.top < 220) score += 8;
        if (score < 80) return null;
        return {el, text, score, x: r.left + r.width / 2, y: r.top + r.height / 2, href};
      }).filter(Boolean).sort((a, b) => b.score - a.score);
      const hit = scored[0];
      if (!hit) return {ok:false, candidates: scored.slice(0, 8).map(v => ({text:v.text, score:v.score, href:v.href}))};
      hit.el.scrollIntoView({block:'center', inline:'center'});
      const r = hit.el.getBoundingClientRect();
      return {ok:true, text:hit.text, score:hit.score, x:r.left + r.width / 2, y:r.top + r.height / 2, href:hit.href};
    })()
    """.replace("__TARGETS__", json.dumps(targets, ensure_ascii=False))
    try:
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=15)
        state = result.get("result", {}).get("result", {}).get("value") or {}
        if not state.get("ok"):
            return {"ok": False, "skipped": True, "state": state}
        x = state.get("x")
        y = state.get("y")
        for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
            params = {"type": event_type, "x": x, "y": y, "button": "left", "clickCount": 1}
            if event_type == "mousePressed":
                params["buttons"] = 1
            send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", params, timeout=10)
            time.sleep(0.08)
        time.sleep(1.8)
        refreshed = chrome_page_by_id(page.get("id")) or page
        return {"ok": True, "clicked_text": state.get("text"), "score": state.get("score"), "url": refreshed.get("url") or page.get("url")}
    except Exception as exc:
        app_log("warn", "analytics.navigate_metrics_failed", platform=platform, error=str(exc))
        return {"ok": False, "skipped": True, "error": str(exc)}


def platform_url_keyword(platform):
    if platform == "toutiao_micro":
        return "mp.toutiao.com"
    if platform == "toutiao":
        return TOUTIAO_INDEX_PATH
    creator_url = PLATFORM_CREATOR_URLS.get(platform) or ""
    parsed = urllib.parse.urlparse(creator_url)
    return parsed.netloc or platform


def chrome_page_by_id(page_id):
    if not page_id:
        return None
    try:
        for page in get_chrome_pages():
            if page.get("id") == page_id and page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                return page
    except RuntimeError:
        return None
    return None


def create_chrome_debug_tab(url):
    # Chrome 调试端口是本机服务，绝不能走系统 HTTP 代理（WorkBuddy shell 会注入
    # HTTP_PROXY，把 127.0.0.1:9222 劫持成 502），这里强制直连。
    endpoint = "http://127.0.0.1:%d/json/new?%s" % (
        CHROME_REMOTE_DEBUGGING_PORT,
        urllib.parse.quote(url, safe=":/?&=%#"),
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_error = None
    for method in ("PUT", "GET"):
        try:
            req = urllib.request.Request(endpoint, method=method)
            with opener.open(req, timeout=5) as response:
                page = json.loads(response.read().decode("utf-8"))
                if page.get("webSocketDebuggerUrl"):
                    return page
        except Exception as exc:
            last_error = exc
    raise RuntimeError("创建后台抓取标签页失败: " + str(last_error))


def wait_for_page_url(page, url_keyword, timeout=12):
    deadline = time.time() + timeout
    last_page = page
    while time.time() < deadline:
        fresh = chrome_page_by_id((last_page or {}).get("id"))
        if fresh:
            last_page = fresh
            if url_keyword in (fresh.get("url") or ""):
                return fresh
        time.sleep(0.4)
    return last_page


def probe_creator_page_state(page):
    if not page or not page.get("webSocketDebuggerUrl"):
        return {}
    try:
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": """
            (() => {
              const text = String(document.body && (document.body.innerText || document.body.textContent) || '');
              return {
                title: document.title || '',
                url: location.href,
                text_length: text.length,
                recent_works_count: document.querySelectorAll('.recent-works-item').length,
                has_toutiao_recent_signal: /发布了(?:文章|微头条)[\\s\\S]{0,500}展现量[\\s\\S]{0,200}阅读量/.test(text),
                text_sample: text.slice(0, 240)
              };
            })()
            """,
            "returnByValue": True,
        }, timeout=8)
        return ((result.get("result") or {}).get("result") or {}).get("value") or {}
    except Exception as exc:
        return {"error": str(exc)}


def merge_page_state(page, state):
    merged = dict(page or {})
    if state.get("url"):
        merged["url"] = state.get("url")
    if state.get("title"):
        merged["title"] = state.get("title")
    if state:
        merged["_analytics_probe"] = state
    return merged


def find_existing_toutiao_index_page():
    try:
        pages = [
            p for p in get_chrome_pages()
            if p.get("type") == "page"
            and p.get("webSocketDebuggerUrl")
            and "mp.toutiao.com" in (p.get("url") or "")
            and TOUTIAO_INDEX_PATH in (p.get("url") or "")
        ]
    except RuntimeError:
        return None
    scored = []
    for page in pages:
        state = probe_creator_page_state(page)
        score = 0
        if state.get("recent_works_count"):
            score += 1000 + int(state.get("recent_works_count") or 0)
        if state.get("has_toutiao_recent_signal"):
            score += 500
        if int(state.get("text_length") or 0) >= 200:
            score += 100
        if page.get("title"):
            score += 10
        scored.append((score, merge_page_state(page, state)))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def _close_created_page(page, reason="reuse_failed", delay=0.5):
    """关闭一个自建标签页（不在集合里就什么都不做）。"""
    if not page or page.get("id") not in _analytics_created_page_ids:
        return
    try:
        close_chrome_page(page, reason=reason, delay=delay)
    except Exception:
        pass
    _analytics_created_page_ids.discard(page.get("id"))


def _close_analytics_created_pages(reason="round_complete"):
    """轮次结束：关闭本模块自建的全部抓取标签页。

    Chrome 里页面只增不减（尤其失败路径会漏关）是用户投诉的「平台页面
    打开后不自动关闭」的根源，这里统一兜底。已关/不存在的 id 静默跳过；
    复用用户自己打开的标签页不在集合里，不受影响。
    """
    global _analytics_chrome_page_id
    ids = list(_analytics_created_page_ids)
    _analytics_created_page_ids.clear()
    closed = []
    for pid in ids:
        page = chrome_page_by_id(pid)
        if not page:
            continue
        try:
            close_chrome_page(page, reason=reason, delay=0.3)
            closed.append(pid)
        except Exception:
            pass
        if _analytics_chrome_page_id == pid:
            _analytics_chrome_page_id = None
    if closed:
        app_log("info", "analytics.round_pages_closed", count=len(closed), reason=reason)


def ensure_analytics_chrome_page(platform, creator_url):
    """
    数据分析专用页面：优先复用同一个 CDP 标签页，只在 Chrome 未启动或没有标签页时创建一次。
    避免复用用户正在编辑/发布的页面，也避免每次同步都 --new-window。
    自建的标签页会登记进 _analytics_created_page_ids，由轮次结束统一关闭。
    """
    global _analytics_chrome_page_id
    keyword = platform_url_keyword(platform)

    if platform == "toutiao":
        existing = find_existing_toutiao_index_page()
        if existing:
            _analytics_chrome_page_id = existing.get("id")
            return existing

    page = chrome_page_by_id(_analytics_chrome_page_id)
    if page:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": creator_url}, timeout=12)
            return wait_for_page_url(page, keyword, timeout=12)
        except RuntimeError as exc:
            app_log("warn", "analytics.reuse_tab_failed", platform=platform, error=str(exc))
            # 复用失败的旧页若是自建的，就地关掉再新建；否则旧页会被遗弃，
            # 每失败一次浏览器里就多一个再也管不到的标签页。
            _close_created_page(page, reason="reuse_tab_failed")
            _analytics_chrome_page_id = None

    try:
        wait_for_chrome_debug_port(timeout=2)
        page = create_chrome_debug_tab(creator_url)
        _analytics_chrome_page_id = page.get("id")
        _analytics_created_page_ids.add(page.get("id"))
        return wait_for_page_url(page, keyword, timeout=12)
    except Exception as exc:
        app_log("warn", "analytics.create_tab_failed", platform=platform, error=str(exc))

    # Chrome 调试端口不存在时才启动一次浏览器；后续会复用这个标签页。
    open_in_chrome(creator_url)
    wait_for_chrome_debug_port(timeout=12)
    page = wait_for_target_chrome_page(keyword, timeout=12, fallback_any=True)
    _analytics_chrome_page_id = page.get("id")
    _analytics_created_page_ids.add(page.get("id"))
    return page


def snapshot_creator_center(platform, account_id=None):
    if platform == "toutiao_micro":
        platform = "toutiao"
    if platform not in PLATFORM_NAMES:
        raise RuntimeError("未知平台: " + str(platform))
    creator_url = PLATFORM_CREATOR_URLS.get(platform)
    if not creator_url:
        raise RuntimeError("暂未配置该平台创作者中心地址")

    app_log("info", "analytics.sync_open", platform=platform, account_id=account_id)
    page = ensure_analytics_chrome_page(platform, creator_url)
    time.sleep(1.2)
    nav_result = maybe_navigate_creator_metrics_page(page, platform)
    if nav_result.get("ok"):
        page = chrome_page_by_id(page.get("id")) or page
    payload_timeout = 24 if platform == "baijiahao" else 8
    payload = wait_for_creator_metrics_payload(page, platform=platform, timeout=payload_timeout)
    raw_text = payload.get("text") or ""
    raw_json = {
        "cards": payload.get("cards") or [],
        "structured": payload.get("structured") or [],
        "structured_count": len(payload.get("structured") or []),
        "text_length": len(raw_text),
        "navigation": nav_result,
        "page": {
            "title": payload.get("title") or "",
            "url": payload.get("url") or "",
        },
    }
    if payload.get("error"):
        raw_json["extract_error"] = payload.get("error")
    if platform == "baijiahao" and "/builder/rc/content" in (payload.get("url") or ""):
        raw_json["baijiahao_content_state"] = baijiahao_content_state(raw_text)

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO analytics_snapshots (platform, account_id, source_url, page_title, raw_text, raw_json)
            VALUES (?,?,?,?,?,?)
            """,
            (
                platform,
                account_id,
                payload.get("url") or creator_url,
                payload.get("title") or "",
                raw_text[:120000],
                json.dumps(raw_json, ensure_ascii=False),
            ),
        )
        snapshot_id = cur.lastrowid
        article_rows = conn.execute("SELECT id, title FROM articles ORDER BY updated_at DESC LIMIT 300").fetchall()
        articles = rows_to_list(article_rows)

    is_baijiahao_content_page = platform == "baijiahao" and "/builder/rc/content" in (payload.get("url") or "")
    is_weixin_publish_page = platform == "weixin" and "appmsgpublish" in (payload.get("url") or "")
    if is_baijiahao_content_page:
        metric_items, warnings = extract_baijiahao_content_metrics(raw_text, articles)
        if not metric_items:
            structured_items, structured_warnings = extract_metrics_from_structured_items(platform, payload.get("structured") or [], articles)
            fallback_items, fallback_warnings = extract_creator_metrics_from_text(platform, raw_text + "\n" + "\n".join(payload.get("cards") or []), articles)
            metric_items = merge_metric_items(structured_items, fallback_items)
            warnings = warnings + structured_warnings + fallback_warnings
    elif is_weixin_publish_page:
        metric_items, warnings = extract_weixin_appmsgpublish_metrics(raw_text, articles)
        if not metric_items:
            structured_items, structured_warnings = extract_metrics_from_structured_items(platform, payload.get("structured") or [], articles)
            fallback_items, fallback_warnings = extract_creator_metrics_from_text(platform, raw_text + "\n" + "\n".join(payload.get("cards") or []), articles)
            metric_items = merge_metric_items(structured_items, fallback_items)
            warnings = warnings + structured_warnings + fallback_warnings
    elif platform == "toutiao":
        metric_items, warnings = extract_metrics_from_structured_items(platform, payload.get("structured") or [], articles)
        if not metric_items:
            warnings.append("未从今日头条最近作品卡片解析到单篇数据；已保存原始快照")
    else:
        structured_items, structured_warnings = extract_metrics_from_structured_items(platform, payload.get("structured") or [], articles)
        fallback_items, warnings = extract_creator_metrics_from_text(platform, raw_text + "\n" + "\n".join(payload.get("cards") or []), articles)
        metric_items = merge_metric_items(structured_items, fallback_items)
        warnings = structured_warnings + warnings
    if nav_result.get("error"):
        warnings.append("尝试进入数据页面失败，已抓取当前创作中心页面")
    elif nav_result.get("skipped") and platform == "weixin":
        warnings.append("未自动识别到数据入口，已抓取当前创作中心页面")
    elif nav_result.get("skipped") and platform == "toutiao" and nav_result.get("reason") != "toutiao_index_recent_works":
        warnings.append("未自动识别到数据入口，已抓取当前创作中心页面")
    saved = upsert_article_metrics(platform, account_id, payload.get("url") or creator_url, metric_items, snapshot_id)
    income_result = None
    if platform == "weixin":
        try:
            income_result = sync_weixin_income(platform, account_id=account_id)
        except Exception as exc:
            app_log("warn", "analytics.weixin_income_failed", error=str(exc))
    if len(raw_text.strip()) < 80:
        warnings.append("页面文本较短，可能尚未登录、需要验证或创作中心未加载完成")
    if is_baijiahao_content_page and baijiahao_content_state(raw_text).get("total") == 0:
        warnings.append("百家号作品管理页当前显示共0篇，可能是列表接口仍未加载或筛选条件为空")
    app_log("info", "analytics.sync_done", platform=platform, account_id=account_id, snapshot_id=snapshot_id, metrics=saved, warnings=warnings[:4])
    return {
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "account_id": account_id,
        "snapshot_id": snapshot_id,
        "source_url": payload.get("url") or creator_url,
        "page_title": payload.get("title") or "",
        "text_length": len(raw_text),
        "metrics_saved": saved,
        "income": income_result,
        "warnings": warnings,
    }


def metric_key_for(platform, account_id, article_id, title, metric_date):
    seed = "|".join([
        str(platform or ""),
        str(account_id or 0),
        str(article_id or 0),
        normalize_metric_title(title or "")[:80],
        str(metric_date or analytics_today()),
    ])
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()


def upsert_article_metrics(platform, account_id, source_url, metric_items, snapshot_id=None):
    now = analytics_now()
    saved = 0
    with get_db() as conn:
        for item in metric_items:
            metrics = item.get("metrics") or {}
            title = item.get("title") or ""
            metric_date = item.get("metric_date") or analytics_today()
            article_id = item.get("article_id")
            key = metric_key_for(platform, account_id, article_id, title, metric_date)
            raw_json = {
                "snapshot_id": snapshot_id,
                "match": item.get("match"),
                "raw_context": item.get("raw_context"),
            }
            conn.execute(
                """
                INSERT INTO article_metrics (
                    metric_key, article_id, account_id, platform, metric_date, title, source_url,
                    impressions, reads, likes, comments, shares, followers, followers_delta,
                    ctr, interaction_rate, follower_rate, raw_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(metric_key) DO UPDATE SET
                    article_id=excluded.article_id,
                    account_id=excluded.account_id,
                    title=excluded.title,
                    source_url=excluded.source_url,
                    impressions=excluded.impressions,
                    reads=excluded.reads,
                    likes=excluded.likes,
                    comments=excluded.comments,
                    shares=excluded.shares,
                    followers=excluded.followers,
                    followers_delta=excluded.followers_delta,
                    ctr=excluded.ctr,
                    interaction_rate=excluded.interaction_rate,
                    follower_rate=excluded.follower_rate,
                    raw_json=excluded.raw_json,
                    updated_at=excluded.updated_at
                """,
                (
                    key,
                    article_id,
                    account_id,
                    platform,
                    metric_date,
                    title,
                    source_url,
                    int(metrics.get("impressions") or 0),
                    int(metrics.get("reads") or 0),
                    int(metrics.get("likes") or 0),
                    int(metrics.get("comments") or 0),
                    int(metrics.get("shares") or 0),
                    int(metrics.get("followers") or 0),
                    int(metrics.get("followers_delta") or 0),
                    float(metrics.get("ctr") or 0),
                    float(metrics.get("interaction_rate") or 0),
                    float(metrics.get("follower_rate") or 0),
                    json.dumps(raw_json, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            saved += 1
        conn.commit()
    return saved


def analytics_days_clause(days, alias="m"):
    try:
        days = int(days or 30)
    except Exception:
        days = 30
    days = max(1, min(365, days))
    return days, "%s.metric_date >= date('now','localtime','-%d day')" % (alias, days - 1)


def analytics_article_match_snippets(article_id):
    if not article_id:
        return []
    with get_db() as conn:
        article = conn.execute("SELECT title, content, summary FROM articles WHERE id=?", (article_id,)).fetchone()
    if not article:
        return []

    raw_candidates = [
        article["title"] or "",
        (article["content"] or "").splitlines()[0] if article["content"] else "",
        (article["content"] or "")[:80],
        (article["summary"] or "").split(" - ")[-1] if article["summary"] else "",
    ]
    snippets = []
    for raw in raw_candidates:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if len(normalize_metric_title(text)) < 6:
            continue
        snippet = text[:48]
        if snippet and snippet not in snippets:
            snippets.append(snippet)
    return snippets[:4]


def analytics_filters(args, alias="m"):
    days, date_clause = analytics_days_clause(args.get("days", 30), alias=alias)
    where = [date_clause]
    params = []
    platform = str(args.get("platform") or "").strip()
    if platform:
        where.append("%s.platform=?" % alias)
        params.append(platform)
    article_id = str(args.get("article_id") or "").strip()
    if article_id:
        try:
            article_id = int(article_id)
        except Exception:
            article_id = 0
        if article_id > 0:
            snippets = analytics_article_match_snippets(article_id)
            if snippets:
                snippet_clauses = ["COALESCE(%s.title,'') LIKE ?" % alias for _ in snippets]
                where.append(
                    "(%s.article_id=? OR (%s.article_id IS NULL AND (%s)))" % (
                        alias,
                        alias,
                        " OR ".join(snippet_clauses),
                    )
                )
                params.append(article_id)
                params.extend(["%" + snippet + "%" for snippet in snippets])
            else:
                where.append("%s.article_id=?" % alias)
                params.append(article_id)
    return days, platform, " AND ".join(where), params


def analytics_article_where(where, alias="m"):
    clean = [
        "(%s.article_id IS NOT NULL OR COALESCE(%s.title,'') NOT LIKE '%%平台汇总')" % (alias, alias),
        "%s.metric_date GLOB '????-??-??'" % alias,
        "COALESCE(%s.title,'') NOT GLOB '*[0-9] [0-9] [0-9]*'" % alias,
        "COALESCE(%s.title,'') NOT LIKE '¥%%'" % alias,
        "COALESCE(%s.title,'') NOT LIKE '￥%%'" % alias,
        "NOT (%s.platform='baijiahao' AND COALESCE(%s.source_url,'') NOT LIKE '%%/builder/rc/content%%')" % (alias, alias),
    ]
    return where + " AND " + " AND ".join(clean)


def analytics_article_identity_sql(alias="m"):
    return "CASE WHEN %s.article_id IS NOT NULL THEN 'id:' || %s.article_id ELSE 'title:' || %s.platform || ':' || COALESCE(%s.title,'') END" % (alias, alias, alias, alias)


@app.route("/api/analytics/overview", methods=["GET"])
def analytics_overview_api():
    days, platform, where, params = analytics_filters(request.args)
    article_where = analytics_article_where(where)
    article_identity = analytics_article_identity_sql("m")
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS metric_count,
                COUNT(DISTINCT %s) AS article_count,
                COALESCE(SUM(impressions),0) AS impressions,
                COALESCE(SUM(reads),0) AS reads,
                COALESCE(SUM(likes),0) AS likes,
                COALESCE(SUM(comments),0) AS comments,
                COALESCE(SUM(shares),0) AS shares,
                COALESCE(SUM(followers_delta),0) AS followers_delta,
                COALESCE(MAX(followers),0) AS followers
            FROM article_metrics m
            WHERE %s
            """ % (article_identity, article_where),
            params,
        ).fetchone()
        follower_row = conn.execute(
            """
            SELECT COALESCE(MAX(followers),0) AS followers
            FROM article_metrics m
            WHERE %s
            """ % where,
            params,
        ).fetchone()
        snap = row_to_dict(conn.execute("SELECT MAX(created_at) AS last_sync FROM analytics_snapshots").fetchone())
    data = row_to_dict(row) or {}
    data["followers"] = max(data.get("followers") or 0, (row_to_dict(follower_row) or {}).get("followers") or 0)
    reads = data.get("reads") or 0
    impressions = data.get("impressions") or 0
    interactions = (data.get("likes") or 0) + (data.get("comments") or 0) + (data.get("shares") or 0)
    data["ctr"] = safe_rate(reads, impressions)
    data["interaction_rate"] = safe_rate(interactions, reads)
    data["follower_rate"] = safe_rate(data.get("followers_delta"), reads)
    data["days"] = days
    data["platform"] = platform
    data["last_sync"] = (snap or {}).get("last_sync")
    return jsonify(data)


# ─────────────────────────────────────────────────────────────────────────────
# 平台每日收入（微信流量主等）抓取与解析
# ─────────────────────────────────────────────────────────────────────────────
_INCOME_KIND_RANK = {"today": 3, "yesterday": 2, "cumulative": 1, "generic": 0}


def parse_income_from_text(text, platform=None):
    """从平台收益页 raw_text 中解析每日收入金额。

    优先顺序：今日 > 昨日 > 累计 > 普通「收益/收入」。
    返回 dict(amount, kind, label) 或 None。
    """
    if not text:
        return None
    label_patterns = [
        ("today", r"(?:今日|当天|本日|当日)\s*(?:预计)?\s*(?:收益|收入|变现|结算)"),
        ("yesterday", r"(?:昨日|前一天|前一日)\s*(?:预计)?\s*(?:收益|收入|变现|结算)"),
        ("cumulative", r"(?:累计|总|历史)\s*(?:收益|收入|变现|结算)"),
        ("generic", r"(?:收益|收入|变现|结算)\s*(?:\(|（)?\s*(?:元|￥|¥|RMB)?"),
    ]
    amount_re = re.compile(r"([0-9][0-9,]{0,15}(?:\.[0-9]{1,2})?)\s*(?:元|块|块钱)?")
    best = None
    for kind, label_re in label_patterns:
        for m in re.finditer(label_re, text):
            seg = text[m.end(): m.end() + 48]
            am = amount_re.search(seg)
            if am:
                try:
                    val = float(am.group(1).replace(",", ""))
                except ValueError:
                    continue
                if val <= 0:
                    continue
                if best is None or _INCOME_KIND_RANK[kind] > _INCOME_KIND_RANK[best["kind"]]:
                    best = {"amount": val, "kind": kind, "label": m.group(0).strip()}
                break
    return best


def upsert_platform_daily_income(platform, account_id, income_date, amount,
                                 currency="CNY", source=None, raw_text=None,
                                 source_snapshot_id=None):
    # 同 platform_daily_metrics：account_id=None 与 UNIQUE 索引冲突语义不符，规整为 0
    account_id = int(account_id or 0)
    now = analytics_now()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO platform_daily_income (
                platform, account_id, income_date, income, currency,
                source, raw_text, source_snapshot_id, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(platform, account_id, income_date, source) DO UPDATE SET
                income=excluded.income,
                currency=excluded.currency,
                source=excluded.source,
                raw_text=excluded.raw_text,
                source_snapshot_id=excluded.source_snapshot_id,
                created_at=excluded.created_at
            """,
            (
                platform, account_id, income_date, float(amount), currency,
                source, (raw_text or "")[:8000], source_snapshot_id, now,
            ),
        )
    return True


# ---- 收入抓取当日门闸 -------------------------------------------------------
# 收入（微信广告收益 / 百家号昨日收益）一天结算一次，没必要每小时重复抓。
# 用 app_settings 记「平台+账号当天是否已成功抓过收入」，成功后才记当天；
# 失败不记，下一轮自动重试。手动触发可带 force=True 强制重抓。
_INCOME_GATE_PREFIX = "income_sync_last"


def _income_gate_key(platform, account_id=None):
    return "%s:%s:%s" % (_INCOME_GATE_PREFIX, platform, int(account_id or 0))


def _income_synced_today(platform, account_id=None):
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?",
                               (_income_gate_key(platform, account_id),)).fetchone()
    except Exception:
        return False
    return bool(row) and (row[0] or "") == analytics_today()


def _mark_income_synced(platform, account_id=None):
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=datetime('now','localtime')",
                (_income_gate_key(platform, account_id), analytics_today()))
    except Exception as exc:
        app_log("warn", "analytics.income_gate_mark_failed", platform=platform, error=str(exc))


WEIXIN_AD_INCOME_URL = ("https://mp.weixin.qq.com/promotion/publisher/publisher_index"
                        "?token=%s&lang=zh_CN")


def sync_weixin_income(platform="weixin", account_id=None, force=False):
    """导航到公众号「收入变现→广告收入」概览页，抓取并入库每日收入。

    页面「账户收入」卡（innerText 归一化后）：
    账户收入 / 累计收入 (元) 44.38 / 创作者分成广告收入 (元) 44.38 [昨日 +0.27] /
    互选合作收入 (元) 0.00 / 带货与内容推广 (元) 0.00
    注意：「昨日 +X.XX」子标签不一定渲染（白天结算后才出现/依赖前端状态），所以：
    1) 优先直读「昨日 +X.XX」→ income_date=昨日；
    2) 否则用「累计收入」差值：今日累计 - 昨日台账累计 = 昨日收入；
    3) 每次同步都把累计值记台账（income_date=当天, source=weixin_ad_cum），
       台账行与昨日值行日期不同，不会叠进概览的昨日 SUM。
    旧的 cgi-bin/union 流量主页已下线（weixin_income_page_not_found），勿回退。
    收入一天结算一次：当天已成功抓过就直接跳过（force=True 可强制重抓，手动按钮用）。
    """
    if not force and _income_synced_today(platform, account_id):
        return {"ok": True, "platform": platform, "skipped": "income_synced_today",
                "hint": "今天已成功抓过收入，跳过（手动触发可强制重抓）"}
    app_log("info", "analytics.weixin_income_start", platform=platform, account_id=account_id)
    try:
        page = ensure_analytics_chrome_page(platform, PLATFORM_CREATOR_URLS.get(platform))
    except Exception as exc:
        return {"ok": False, "error": "chrome_not_available", "detail": str(exc),
                "hint": "请先启动带远程调试的 Chrome 并登录公众号后台"}
    token_state = {}
    token = None
    # Chrome 刚被 open_in_chrome 拉起时后台页可能还没加载完，token 提取需重试几次
    for _ in range(4):
        try:
            token_state = get_weixin_token_state(chrome_page_by_id(page.get("id")) or page)
        except Exception:
            token_state = {}
        token = token_state.get("token")
        if token:
            break
        time.sleep(2.0)
    if not token:
        return {"ok": False, "error": "weixin_token_not_found", "has_login_hint": token_state.get("has_login_hint"),
                "hint": "未在页面提取到 token，请确认 Chrome 已登录 mp.weixin.qq.com"}
    url = WEIXIN_AD_INCOME_URL % token
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": url}, timeout=12)
        nav = wait_for_page_url(page, "publisher", timeout=12)
        target = nav or page
        time.sleep(2.0)
        text = _wait_summary_text(target, "账户收入", tries=4, sleep_s=2.2)
    except Exception as exc:
        return {"ok": False, "error": "weixin_income_nav_failed", "detail": str(exc)}
    if "账户收入" not in text:
        return {"ok": False, "error": "weixin_income_page_not_found",
                "hint": "未能在广告收入概览页定位到「账户收入」卡，可能账号未开通流量主/广告收入",
                "last_url": (target.get("url") or url), "last_text_sample": (text or "")[:800]}

    norm = re.sub(r"\s+", " ", text or "")
    anchor = norm.find("账户收入")
    seg = norm[anchor:] if anchor >= 0 else norm
    m_y = re.search(r"昨日\s*\+?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", seg)
    m_cum = re.search(r"累计收入\s*[(（]元[)）]\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", seg)
    if not m_y and not m_cum:
        return {"ok": False, "error": "weixin_income_parse_failed", "text_length": len(text),
                "hint": "页面已抓取但未解析到金额，请检查广告收入页结构",
                "last_text_sample": seg[:600]}

    income_date_yesterday = _summary_metric_date()
    today = analytics_today()
    raw_store = seg[:2000]
    amount = None
    kind = None
    if m_y:
        amount = float(m_y.group(1).replace(",", ""))
        kind = "yesterday"
        upsert_platform_daily_income(platform, account_id, income_date_yesterday, amount,
                                     source="weixin_ad_yesterday", raw_text=raw_store)
    cum = float(m_cum.group(1).replace(",", "")) if m_cum else None
    if cum is not None:
        # 台账差值：页面没渲染「昨日」时，用 今日累计 - 昨日台账累计 推昨日收入
        if amount is None:
            with get_db() as conn:
                prev = conn.execute(
                    """
                    SELECT income_date, income FROM platform_daily_income
                    WHERE platform=? AND source='weixin_ad_cum' AND income_date<=?
                    ORDER BY income_date DESC LIMIT 1
                    """,
                    (platform, income_date_yesterday),
                ).fetchone()
            if prev and prev[0] == income_date_yesterday:
                diff = round(float(cum) - float(prev[1] or 0), 2)
                if diff > 0:
                    amount = diff
                    kind = "yesterday_diff"
                    upsert_platform_daily_income(platform, account_id, income_date_yesterday, amount,
                                                 source="weixin_ad_yesterday", raw_text=raw_store)
        # 累计台账：记到当天，供下一次差值（与昨日值行不同日期，不叠加进昨日 SUM）
        upsert_platform_daily_income(platform, account_id, today, cum,
                                     source="weixin_ad_cum", raw_text=raw_store)
    if amount is None:
        return {"ok": False, "error": "weixin_income_yesterday_unknown",
                "hint": "页面未渲染「昨日」且无昨日累计台账，明天起差值法可用",
                "cumulative": cum}
    app_log("info", "analytics.weixin_income_done", platform=platform,
            amount=amount, kind=kind, income_date=income_date_yesterday)
    _mark_income_synced(platform, account_id)
    return {
        "ok": True, "platform": platform, "amount": amount,
        "kind": kind, "income_date": income_date_yesterday,
        "cumulative": cum, "source_url": url,
    }


# ---- 平台「昨日」汇总指标（创作者主页核心数据卡） ----
# 头条：作品数据-整体单篇 核心数据（昨日展现/阅读/点赞/评论）
# 微信：公众号主页（昨日阅读(人)/分享/新增关注）
_SUMMARY_LABELS = {
    "impressions": ["昨日展现量", "昨日展现", "昨日推荐量", "昨日曝光量", "昨日曝光"],
    "reads": ["昨日阅读(播放)量", "昨日阅读(人)", "昨日阅读量", "昨日阅读"],
    "likes": ["昨日点赞量", "昨日点赞", "昨日在看量", "昨日在看"],
    "comments": ["昨日评论量", "昨日评论", "昨日回复量", "昨日回复"],
    "shares": ["昨日分享(人)", "昨日分享量", "昨日分享", "昨日转发量", "昨日转发"],
    "followers_delta": ["昨日新增关注(人)", "昨日新增关注", "昨日新增粉丝"],
}
_SUMMARY_NUMBER_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*[万亿kKwW]?")
# 数值必须紧跟在标签后面（中间只允许空白/冒号）；只能从头匹配。
# 旧写法是「标签后 15 个字符里搜第一个数字」，头条未结算时标签后跟的是「待更新」，
# 于是往后扫到了右侧筛选器的「7天」——评论数被写成 7（假数据）。
_SUMMARY_NUMBER_HEAD_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*([万亿kKwW])?")
# 平台把指标标成这些字样 = 该指标当天还没结算（头条：每日 14:00 前更新前一日数据）
_SUMMARY_PENDING_WORDS = ("待更新", "暂无数据", "暂无", "未更新", "计算中")


# 各平台「昨日」数据的结算时点/说明，用于概览未同步行的提示文案
PLATFORM_SUMMARY_NOTES = {
    "toutiao": "头条每日 14:00 前更新前一日数据",
}


def parse_platform_summary_from_text(text, with_pending=False):
    """从创作者主页「昨日」摘要文本解析平台级日度指标。

    兼容「标签 换行 数值」与「标签 数值」两种排布（头条核心数据卡 / 微信公众号主页）。
    数值必须紧跟标签，否则该字段不取值；标签后跟「待更新」时记入 pending。
    返回 dict(field -> int)；with_pending=True 时返回 (dict, set(pending 字段))。
    """
    if not text:
        return ({}, set()) if with_pending else {}
    norm = (text or "").replace("（", "(").replace("）", ")").replace("，", ",")
    norm = re.sub(r"[ \t]+", " ", norm)
    out = {}
    pending = set()
    for field, labels in _SUMMARY_LABELS.items():
        for label in labels:
            pos = norm.find(label)
            if pos < 0:
                continue
            tail = norm[pos + len(label): pos + len(label) + 24].lstrip(" \t\r\n:：")
            if not tail:
                continue
            if tail.startswith(_SUMMARY_PENDING_WORDS):
                pending.add(field)
                break
            m = _SUMMARY_NUMBER_HEAD_RE.match(tail)
            if not m:
                continue
            out[field] = int(parse_metric_number(m.group(1)))
            break
    return (out, pending) if with_pending else out


def upsert_platform_daily_metrics(platform, account_id, metric_date, impressions=0, reads=0,
                                  likes=0, comments=0, shares=0, followers_delta=0,
                                  source=None, raw_text=None):
    # 注意：SQLite 的 UNIQUE 索引视 NULL 互不相等，account_id=None 会让 ON CONFLICT
    # 永不命中、每次同步都插新行（表现为概览数值翻倍）。统一规整为 0。
    account_id = int(account_id or 0)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO platform_daily_metrics (
                platform, account_id, metric_date, impressions, reads, likes,
                comments, shares, followers_delta, source, raw_text, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))
            ON CONFLICT(platform, account_id, metric_date) DO UPDATE SET
                impressions=excluded.impressions,
                reads=excluded.reads,
                likes=excluded.likes,
                comments=excluded.comments,
                shares=excluded.shares,
                followers_delta=excluded.followers_delta,
                source=excluded.source,
                raw_text=excluded.raw_text,
                updated_at=datetime('now','localtime')
            """,
            (platform, account_id, metric_date, impressions or 0, reads or 0, likes or 0,
             comments or 0, shares or 0, followers_delta or 0, source, (raw_text or "")[:4000]),
        )
    return True


def _summary_metric_date():
    """平台「昨日」摘要对应的数据日期 = 今天 - 1 天。"""
    return (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")


def _wait_summary_text(target, keyword, tries=4, sleep_s=2.2):
    """轮询读取页面文本，直到出现关键字（SPA 渲染需要时间）。"""
    text = ""
    for _ in range(tries):
        time.sleep(sleep_s)
        payload = get_creator_page_text(target)
        text = (payload or {}).get("text") or ""
        if keyword in text:
            break
    return text


TOUTIAO_SUMMARY_URL = "https://mp.toutiao.com/profile_v4/analysis/works-overall/all"


def sync_toutiao_platform_summary(platform="toutiao", account_id=None):
    """抓取头条号「作品数据-整体单篇」核心数据卡（昨日展现/阅读/点赞/评论）。

    头条明确写着「每日 14:00 前更新前一日数据」：14:00 之前核心数据卡全是「待更新」，
    此时绝不能写库——以前会写出一行 全 0 + 评论数 7（7 来自右侧「7天」筛选器）的假数据，
    概览因此把头条当成「已同步」。现在改为返回 pending 且不落库，
    概览自然显示该平台「未同步」，14:00 之后定时轮再补真实数据。
    """
    app_log("info", "analytics.toutiao_summary_start", platform=platform)
    # 复用与微信相同的稳健获取链：复用已有标签页 -> 新建标签页 -> open_in_chrome 拉起浏览器
    try:
        page = ensure_analytics_chrome_page(platform, PLATFORM_CREATOR_URLS.get("toutiao"))
    except Exception as exc:
        return {"ok": False, "error": "chrome_not_available", "detail": str(exc),
                "hint": "请先启动带远程调试的 Chrome 并登录头条号后台"}
    if not page or not page.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "chrome_not_available", "hint": "未找到可复用的头条标签页"}
    last_url = ""
    text = ""
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate",
                            {"url": TOUTIAO_SUMMARY_URL}, timeout=12)
        nav = wait_for_page_url(page, "works-overall", timeout=12)
        target = nav or page
        last_url = target.get("url") or TOUTIAO_SUMMARY_URL
        text = _wait_summary_text(target, "核心数据")
    except Exception as exc:
        return {"ok": False, "error": "toutiao_nav_failed", "detail": str(exc)}
    if "展现量" not in text:
        return {"ok": False, "error": "toutiao_summary_page_not_found", "last_url": last_url,
                "last_text_sample": (text or "")[:800],
                "hint": "未能在作品数据页定位到昨日核心数据"}
    parsed, pending = parse_platform_summary_from_text(text, with_pending=True)
    core_fields = ("impressions", "reads", "likes", "comments")
    pending_core = [f for f in core_fields if f in pending]
    # 核心卡任一字段「待更新」= 这一天的昨日数据还没出，整卡不可信，不写库
    if pending_core:
        app_log("info", "analytics.toutiao_summary_pending", fields=pending_core, url=last_url)
        return {"ok": False, "error": "toutiao_summary_pending", "pending_fields": pending_core,
                "parsed": parsed, "last_url": last_url,
                "hint": "头条核心数据卡仍是「待更新」（每日 14:00 前更新前一日数据），本次不写入"}
    # 页面标签整体变成「前日」时（昨日未滚动到当下），同样视为未结算
    if not parsed:
        return {"ok": False, "error": "toutiao_summary_pending", "pending_fields": list(core_fields),
                "last_url": last_url, "last_text_sample": (text or "")[:600],
                "hint": "未解析到昨日核心数据（页面可能仍展示前日数据）"}
    metric_date = _summary_metric_date()
    upsert_platform_daily_metrics(platform, account_id, metric_date,
                                  source="toutiao_works_overall", raw_text=text, **parsed)
    app_log("info", "analytics.toutiao_summary_done", metric_date=metric_date, **parsed)
    return {"ok": True, "platform": platform, "metric_date": metric_date, "metrics": parsed}


def sync_weixin_platform_summary(platform="weixin", account_id=None):
    """抓取公众号主页「昨日阅读(人)/分享/新增关注」摘要卡。"""
    app_log("info", "analytics.weixin_summary_start", platform=platform)
    try:
        page = ensure_analytics_chrome_page(platform, PLATFORM_CREATOR_URLS.get(platform))
    except Exception as exc:
        return {"ok": False, "error": "chrome_not_available", "detail": str(exc),
                "hint": "请先启动带远程调试的 Chrome 并登录公众号后台"}
    token = None
    for _ in range(3):
        token = get_weixin_token_state(page).get("token")
        if token:
            break
        time.sleep(2.0)
    if not token:
        return {"ok": False, "error": "weixin_token_not_found",
                "hint": "未在页面提取到 token，请确认 Chrome 已登录 mp.weixin.qq.com"}
    home_url = "https://mp.weixin.qq.com/cgi-bin/home?t=home/index&lang=zh_CN&token=%s" % token
    last_url = ""
    text = ""
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": home_url}, timeout=12)
        nav = wait_for_page_url(page, "home", timeout=12)
        target = nav or page
        last_url = target.get("url") or home_url
        text = _wait_summary_text(target, "昨日阅读")
    except Exception as exc:
        return {"ok": False, "error": "weixin_nav_failed", "detail": str(exc)}
    if "昨日阅读" not in text:
        return {"ok": False, "error": "weixin_summary_page_not_found", "last_url": last_url,
                "last_text_sample": (text or "")[:800],
                "hint": "未能在公众号主页定位到昨日数据"}
    parsed, pending = parse_platform_summary_from_text(text, with_pending=True)
    # 与头条同理：微信「昨日阅读(人)」没解析到（或明确「待更新」）就不写库，
    # 否则会写出一行全 0 的假数据，概览误判成「已同步」。
    if "reads" in pending or "reads" not in parsed:
        app_log("info", "analytics.weixin_summary_pending", pending=sorted(pending))
        return {"ok": False, "error": "weixin_summary_pending", "pending_fields": sorted(pending),
                "parsed": parsed, "last_url": last_url,
                "hint": "公众号主页昨日数据未结算（或页面未加载出核心数据），本次不写入"}
    metric_date = _summary_metric_date()
    upsert_platform_daily_metrics(platform, account_id, metric_date,
                                  source="weixin_home", raw_text=text, **parsed)
    app_log("info", "analytics.weixin_summary_done", metric_date=metric_date, **parsed)
    return {"ok": True, "platform": platform, "metric_date": metric_date, "metrics": parsed}


def _find_good_baijiahao_page():
    """在已有百家号标签页里找「近期数据已渲染出真实数值」的那个，直接复用。

    背景：对共享标签页做跨站导航后，百家号首页偶发只渲染占位符（昨日 --），
    而用户/抓取自己打开的百家号页数据是全的——优先挑好页，能省一次导航也更稳。
    """
    try:
        candidates = [p for p in get_chrome_pages()
                      if p.get("type") == "page" and p.get("webSocketDebuggerUrl")
                      and "baijiahao.baidu.com/builder" in (p.get("url") or "")]
    except RuntimeError:
        return None
    for p in candidates[:4]:
        try:
            payload = get_creator_page_text(p)
            text = (payload or {}).get("text") or ""
            if "近期数据" in text and "昨日 --" not in text and "昨日--" not in text:
                return p
        except Exception:
            continue
    return None


_BAIJIAHAO_API_STAT_URL = "https://baijiahao.baidu.com/author/eco/statistics/appStatisticV3"
_BAIJIAHAO_API_INCOME_URL = "https://baijiahao.baidu.com/author/eco/income2/getincomeoverviewlist"


def _baijiahao_api_cookies(page):
    """通过 CDP 取百家号域登录 cookie（含 httpOnly 的 BDUSS/stoken）。"""
    resp = send_chrome_command(page["webSocketDebuggerUrl"], "Network.getCookies",
                               {"urls": ["https://baijiahao.baidu.com"]}, timeout=10)
    cookies = (resp.get("result") or {}).get("cookies") or []
    return "; ".join("%s=%s" % (c.get("name"), c.get("value"))
                     for c in cookies if c.get("name") and c.get("value"))


def _baijiahao_http_get_json(url, cookie, retries=2):
    """Python 端直连百家号官方接口（ProxyHandler({}) 强制直连，绕开 HTTP_PROXY 劫持）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={
        "Cookie": cookie,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
        "Referer": "https://baijiahao.baidu.com/builder/rc/home",
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    })
    last_exc = None
    for _ in range(retries + 1):
        try:
            with opener.open(req, timeout=12) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            last_exc = exc
            time.sleep(1.5)
    raise last_exc


def _baijiahao_fetch_apis(page):
    """取百家号「昨日」数据：CDP 取登录 cookie 后 Python 直连官方统计接口。

    背景：百家号首页「近期数据」卡依赖前端懒加载，后台标签页常渲染成
    「昨日 --」占位符；页面内 fetch 也受导航销毁执行上下文 / 跨站导航后
    XHR 全挂影响。而 Network.getCookies + 服务端直连只依赖登录态 cookie，
    与页面渲染状态完全解耦，最稳。
    - appStatisticV3(is_yesterday=true) → 昨日展现/阅读/点赞/评论/分享/涨粉
    - getincomeoverviewlist → 昨日收益（all_income=-1 表示无数据，视为 None）
    """
    cookie = _baijiahao_api_cookies(page)
    if "BDUSS" not in cookie:
        return {"ok": False, "error": "baijiahao_cookie_not_found",
                "hint": "页面 cookie 中没有 BDUSS，请确认已登录百家号后台"}
    now = datetime.datetime.now()
    yday = now - datetime.timedelta(days=1)
    day_compact = yday.strftime("%Y%m%d")
    midnight_y = int(datetime.datetime(yday.year, yday.month, yday.day).timestamp())

    stat_url = (_BAIJIAHAO_API_STAT_URL + "?type=all&is_yesterday=true&start_day=%s&end_day=%s&stat=0"
                % (day_compact, day_compact))
    try:
        stat = _baijiahao_http_get_json(stat_url, cookie)
    except Exception as exc:
        return {"ok": False, "error": "stat_http_failed", "detail": str(exc),
                "detail_type": type(exc).__name__}
    if stat.get("errno") != 0:
        return {"ok": False, "error": "stat_errno_%s" % stat.get("errno"), "errmsg": stat.get("errmsg")}

    total = (stat.get("data") or {}).get("total_info") or {}

    def _num(key):
        try:
            return int(round(float(total.get(key) or 0)))
        except Exception:
            return 0

    metrics = {
        "impressions": _num("disp_pv"),
        "reads": _num("view_count"),
        "likes": _num("likes_count"),
        "comments": _num("comment_count"),
        "shares": _num("share_count"),
        "followers_delta": _num("fans_add_cnt"),
    }
    raw = ("百家号接口昨日数据: 展现 %s 阅读 %s 点赞 %s 评论 %s 分享 %s 涨粉 %s (day=%s)"
           % (metrics["impressions"], metrics["reads"], metrics["likes"], metrics["comments"],
              metrics["shares"], metrics["followers_delta"], day_compact))
    income = None
    # 收益接口一天抓一次成功即可（app_settings 门闸），避免每小时重复请求
    if not _income_synced_today("baijiahao"):
        try:
            inc_url = (_BAIJIAHAO_API_INCOME_URL + "?start_date=%s&end_date=%s"
                       % (midnight_y, midnight_y + 86400))
            inc = _baijiahao_http_get_json(inc_url, cookie)
            if inc.get("errno") == 0:
                for row in (inc.get("data") or {}).get("list") or []:
                    if int(row.get("day_time") or 0) == midnight_y:
                        v = row.get("all_income")
                        if v is not None and float(v) >= 0:
                            income = float(v)
                        break
                # 接口正常且昨日行有值才算成功；无数据（未结算）则留给下一轮重试
                if income is not None:
                    _mark_income_synced("baijiahao")
        except Exception:
            pass
    return {"ok": True, "metrics": metrics, "income": income, "raw": raw}


def _find_any_baijiahao_page():
    """任意一个百家号 builder 标签页即可——cookie 取数方案不依赖页面渲染，
    「昨日 --」空壳页的登录态同样有效。"""
    try:
        for p in get_chrome_pages():
            if (p.get("type") == "page" and p.get("webSocketDebuggerUrl")
                    and "baijiahao.baidu.com/builder" in (p.get("url") or "")):
                return p
    except RuntimeError:
        return None
    return None


def sync_baijiahao_platform_summary(platform="baijiahao", account_id=None):
    """抓取百家号「昨日」数据。

    方案A（首选）：页面内 fetch 官方统计接口（appStatisticV3 / getincomeoverviewlist），
    自带登录态、不受后台标签页懒加载节流影响，能拿到阅读卡上没有的「昨日阅读」精确值。
    方案B（兜底）：解析创作者主页「近期数据」卡的 DOM 文本（点赞/粉丝/总收益的「昨日」子值）。
    页面结构（innerText 归一化后）：
    近期数据 ... 阅读(播放)量 469 对比上周 +9999% 粉丝量 0 昨日 0 点赞量 9 昨日 0
    总收益 0.11 昨日 0 分润收益 0.11 昨日 0
    注意：「点赞量/阅读量」在「最新作品」卡也出现，必须锚定「近期数据」之后再匹配。
    阅读卡没有「昨日」子值（只有对比上周），DOM 方案不落 reads，避免把近7日值错当昨日。
    """
    app_log("info", "analytics.baijiahao_summary_start", platform=platform)
    page = _find_good_baijiahao_page() or _find_any_baijiahao_page()
    created = False
    if not page:
        # 实测：对共享标签页做跨站导航后，百家号首页的个性化 XHR 全部失败，
        # 页面会渲染成「昨日 -- / 暂无数据」的空壳；而 /json/new 全新开的标签页
        # 每次都能正常出数据。所以这里不复用共享标签页，直接新建一个，读完即关。
        try:
            page = create_chrome_debug_tab(PLATFORM_CREATOR_URLS.get(platform))
            created = True
        except Exception:
            # Chrome 未启动（调试端口无监听）时，先用 ensure 链把浏览器拉起来
            # （内部含 open_in_chrome 启动浏览器）；成功后再全新开一个专属标签页。
            # 不能复用 ensure 导航过的共享标签页——跨站导航后百家号 XHR 会全挂。
            try:
                ensure_analytics_chrome_page(platform, PLATFORM_CREATOR_URLS.get(platform))
            except Exception as exc:
                return {"ok": False, "error": "chrome_not_available", "detail": str(exc),
                        "hint": "请先启动带远程调试的 Chrome 并登录百家号后台"}
            try:
                time.sleep(1.0)
                page = create_chrome_debug_tab(PLATFORM_CREATOR_URLS.get(platform))
                created = True
            except Exception:
                page = ensure_analytics_chrome_page(platform, PLATFORM_CREATOR_URLS.get(platform))
    if not page or not page.get("webSocketDebuggerUrl"):
        return {"ok": False, "error": "chrome_not_available", "hint": "未找到可用的百家号标签页"}

    def _close_if_created(delay=1.0):
        """自建标签页无论走哪个出口（成功/失败/异常）都要关，之前 nav_failed、
        page_not_found 两个出口漏关，每天 12 点一轮就会在浏览器里多积一个页。"""
        if created:
            try:
                close_chrome_page(page, reason="baijiahao_summary", delay=delay)
            except Exception:
                pass
            _analytics_created_page_ids.discard(page.get("id"))

    # 自建页登记进全局集合：即便本函数抛出未捕获异常，轮末兜底清理也能关掉它
    if created:
        _analytics_created_page_ids.add(page.get("id"))

    metric_date = _summary_metric_date()
    # ---- 方案A：页面内 fetch 官方接口 ----
    api = None
    try:
        api = _baijiahao_fetch_apis(page)
    except Exception as exc:
        app_log("warn", "analytics.baijiahao_api_fetch_failed",
                error=(api or {}).get("error"), detail=(api or {}).get("detail"),
                detail_type=(api or {}).get("detail_type"))
    if api and api.get("ok"):
        metrics = api["metrics"]
        upsert_platform_daily_metrics(platform, account_id, metric_date,
                                      source="baijiahao_api", raw_text=api.get("raw"), **metrics)
        income_stored = None
        if api.get("income") is not None:
            upsert_platform_daily_income(platform, account_id, metric_date, float(api["income"]),
                                         source="baijiahao_api_yesterday", raw_text=api.get("raw")[:2000])
            income_stored = round(float(api["income"]), 2)
        if created:
            _close_if_created(delay=1.5)
        app_log("info", "analytics.baijiahao_summary_done_api", metric_date=metric_date, **metrics)
        return {"ok": True, "platform": platform, "metric_date": metric_date,
                "metrics": metrics, "income_yesterday": income_stored, "via": "api"}

    # ---- 方案B：兜底 DOM 解析「近期数据」卡 ----
    app_log("info", "analytics.baijiahao_api_fallback_dom", api_error=(api or {}).get("error"),
            detail=(api or {}).get("detail"), detail_type=(api or {}).get("detail_type"))
    text = ""
    good = False
    try:
        for attempt in range(2):
            # 后台标签页里百度前端的懒加载(rAF/scroll)会被 Chrome 节流，数据区会一直
            # 停在「昨日 --」占位符；先把标签页带到前台再读（实测前台即出真实数值）。
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=5)
            except Exception:
                pass
            for _ in range(5):
                time.sleep(2.2)
                payload = get_creator_page_text(page)
                text = (payload or {}).get("text") or ""
                if "近期数据" in text and "昨日 --" not in text and "昨日--" not in text:
                    good = True
                    break
            if good:
                break
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate",
                                {"url": PLATFORM_CREATOR_URLS.get(platform)}, timeout=12)
    except Exception as exc:
        _close_if_created()
        return {"ok": False, "error": "baijiahao_nav_failed", "detail": str(exc)}
    if "近期数据" not in text:
        _close_if_created()
        return {"ok": False, "error": "baijiahao_summary_page_not_found",
                "last_text_sample": (text or "")[:800],
                "hint": "未能在百家号主页定位到近期数据卡，请确认已登录百家号后台"}
    norm = (text or "").replace("（", "(").replace("）", ")").replace("，", ",")
    norm = re.sub(r"\s+", " ", norm)
    anchor = norm.find("近期数据")
    seg = norm[anchor:] if anchor >= 0 else norm

    def _pair(label):
        m = re.search(re.escape(label) + r"\s+([0-9][0-9,.]*)(?:\s+昨日\s+([0-9][0-9,.]*))?", seg)
        if not m:
            return None, None
        main = parse_metric_number(m.group(1))
        yesterday = parse_metric_number(m.group(2)) if m.group(2) is not None else None
        return main, yesterday

    _, likes_y = _pair("点赞量")
    _, fans_y = _pair("粉丝量")
    _, income_y = _pair("总收益")
    parsed = {}
    if likes_y is not None:
        parsed["likes"] = int(likes_y)
    if fans_y is not None:
        parsed["followers_delta"] = int(fans_y)
    if not parsed and income_y is None:
        if created:
            _close_if_created(delay=1.0)
        return {"ok": False, "error": "baijiahao_summary_parse_failed",
                "last_text_sample": seg[:800]}
    metric_date = _summary_metric_date()
    upsert_platform_daily_metrics(platform, account_id, metric_date,
                                  source="baijiahao_home", raw_text=text[:4000], **parsed)
    income_stored = None
    if income_y is not None:
        upsert_platform_daily_income(platform, account_id, metric_date, float(income_y or 0),
                                     source="baijiahao_home_yesterday", raw_text=seg[:2000])
        income_stored = round(float(income_y or 0), 2)
    if created:
        _close_if_created(delay=1.5)
    app_log("info", "analytics.baijiahao_summary_done", metric_date=metric_date, **parsed)
    return {"ok": True, "platform": platform, "metric_date": metric_date,
            "metrics": parsed, "income_yesterday": income_stored}


def sync_platform_summary_round(platforms=None, account_id=None, force=False):
    """抓一轮平台「昨日」汇总卡（toutiao/weixin/baijiahao）+ 微信广告收入。

    手动接口（POST /api/analytics/sync_platform_summary）与每小时定时轮共用，
    保证「昨日」数据每天自动滚动更新，而不是只在手动触发时才有。
    个别平台失败不阻断其他平台，结果带 ok 字段由调用方判断。
    收入一天只抓一次成功的那次（门闸），force=True 供手动接口强制重抓。
    """
    targets = list(platforms or ["toutiao", "weixin", "baijiahao"])
    results = {}
    for pf in targets:
        try:
            if pf == "toutiao":
                results[pf] = sync_toutiao_platform_summary(account_id=account_id)
            elif pf == "weixin":
                results[pf] = sync_weixin_platform_summary(account_id=account_id)
            elif pf == "baijiahao":
                results[pf] = sync_baijiahao_platform_summary(account_id=account_id)
            else:
                results[pf] = {"ok": False, "error": "unsupported_platform"}
        except Exception as exc:
            results[pf] = {"ok": False, "error": str(exc)[:160]}
            app_log("warn", "analytics.platform_summary_failed", platform=pf, error=str(exc))
        # 失败也要留痕：这几个函数是用返回 dict 报错的（不抛异常），不记一笔
        # 日志里就只剩「start」，事后完全不知道为什么没数据（收入那条尤其明显）
        if not results[pf].get("ok"):
            app_log("warn", "analytics.platform_summary_not_ok", platform=pf,
                    error=results[pf].get("error"), hint=results[pf].get("hint"))
    # 微信广告收入（「广告收入」概览页：昨日直读优先，累计差值兜底）
    try:
        income = sync_weixin_income("weixin", account_id=account_id, force=force)
        results["weixin_income"] = income
        if not income.get("ok"):
            app_log("warn", "analytics.weixin_income_not_ok", error=income.get("error"),
                    hint=income.get("hint"), skipped=income.get("skipped"))
    except Exception as exc:
        results["weixin_income"] = {"ok": False, "error": str(exc)[:160]}
        app_log("warn", "analytics.weixin_income_failed", error=str(exc))
    return results


@app.route("/api/analytics/sync_platform_summary", methods=["POST"])
def analytics_sync_platform_summary_api():
    """触发平台「昨日」汇总抓取。payload 可选 {"platform":"toutiao"|"weixin"|"baijiahao"}，缺省三个都抓。"""
    payload = request.get_json(silent=True) or {}
    platform = (payload.get("platform") or "").strip() or None
    account_id = payload.get("account_id")
    targets = [platform] if platform else None
    try:
        results = sync_platform_summary_round(platforms=targets, account_id=account_id, force=True)
    finally:
        # 手动触发同样不残留自建抓取页
        _close_analytics_created_pages(reason="manual_summary_complete")
    judged = {k: v for k, v in results.items() if k != "weixin_income"}
    if all(r.get("ok") for r in judged.values()):
        return jsonify({"ok": True, "results": results})
    return jsonify({"ok": False, "results": results}), 207


@app.route("/api/platform/trend", methods=["GET"])
def platform_trend_api():
    """平台近 N 天（默认 7，最多 30）每日核心指标 + 收入，供总览「各平台昨日数据」点击下钻。

    缺失日期补 0（数据从 2026-09-08 开始积累，早期日期自然为 0）。
    """
    platform = (request.args.get("platform") or "").strip()
    try:
        days = min(30, max(1, int(request.args.get("days") or 7)))
    except ValueError:
        days = 7
    if not platform:
        return jsonify({"ok": False, "error": "platform_required"}), 400
    from datetime import date as _date, timedelta as _td
    today = _date.today()
    dates = [(today - _td(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    with get_db() as conn:
        metrics = {}
        for r in conn.execute(
            "SELECT metric_date, impressions, reads, likes, comments, shares, followers_delta "
            "FROM platform_daily_metrics WHERE platform=? AND metric_date>=? ORDER BY metric_date",
            (platform, dates[0]),
        ).fetchall():
            metrics[r["metric_date"]] = {
                "impressions": r["impressions"] or 0,
                "reads": r["reads"] or 0,
                "likes": r["likes"] or 0,
                "comments": r["comments"] or 0,
                "shares": r["shares"] or 0,
                "followers_delta": r["followers_delta"] or 0,
            }
        income_map = {}
        for r in conn.execute(
            "SELECT income_date, SUM(income) FROM platform_daily_income "
            "WHERE platform=? AND income_date>=? AND (source IS NULL OR source!='weixin_ad_cum') "
            "GROUP BY income_date",
            (platform, dates[0]),
        ).fetchall():
            income_map[r["income_date"]] = round(float(r[1] or 0), 2)
    series = []
    for d in dates:
        m = metrics.get(d) or {}
        series.append({
            "date": d,
            "impressions": int(m.get("impressions") or 0),
            "reads": int(m.get("reads") or 0),
            "likes": int(m.get("likes") or 0),
            "comments": int(m.get("comments") or 0),
            "shares": int(m.get("shares") or 0),
            "income": float(income_map.get(d) or 0),
        })
    return jsonify({"ok": True, "platform": platform, "days": days, "series": series})


@app.route("/api/publish/today", methods=["GET"])
def publish_today_api():
    """今日发布成功的任务列表，供总览「今日发布」卡。

    每条：标题（点击跳平台文章链接）/ 平台 / 缩略图 / 内容摘要 / 完成时间。
    链接优先级：百家号 verify_result 核实到的文章 id 终链 >
    article_platform_posts 已同步链接 > 平台作品管理页兜底。
    缩略图：material_asset_links → material_assets.public_url（cover 优先）。
    """
    today = datetime.date.today().isoformat()
    with get_db() as conn:
        rows = conn.execute(
            """SELECT q.id, q.target_platform, q.article_id, q.result_json, q.finished_at, q.created_at,
                      a.title AS art_title, a.summary AS art_summary, a.content AS art_content
               FROM hotspot_publish_queue q LEFT JOIN articles a ON a.id = q.article_id
               WHERE q.status='success' AND DATE(COALESCE(q.finished_at, q.created_at))=?
               ORDER BY COALESCE(q.finished_at, q.created_at) DESC LIMIT 30""",
            (today,),
        ).fetchall()

        def _post_link(article_id, platform):
            try:
                pr = conn.execute(
                    "SELECT url FROM article_platform_posts WHERE article_id=? AND platform=? "
                    "AND (is_draft=0 OR is_draft IS NULL) AND COALESCE(url,'')!='' "
                    "ORDER BY id DESC LIMIT 1",
                    (article_id, platform),
                ).fetchone()
                return pr["url"] if pr else ""
            except Exception:
                return ""

        items = []
        for r in rows:
            try:
                rj = json.loads(r["result_json"] or "{}")
            except Exception:
                rj = {}
            platform = r["target_platform"] or ""
            # 微头条并入头条展示/兜底链接
            display_platform = "toutiao" if platform == "toutiao_micro" else platform
            link = ""
            vr = (rj.get("verify_result") or {}).get("found") or {}
            if platform == "baijiahao" and vr.get("id"):
                link = "http://baijiahao.baidu.com/s?id=%s" % vr["id"]
            if not link and r["article_id"]:
                link = _post_link(r["article_id"], platform)
            if not link:
                link = {
                    "toutiao": "https://mp.toutiao.com/profile_v4/graphic/articles",
                    "weixin": "https://mp.weixin.qq.com/cgi-bin/appmsgpublish?sub=list",
                    "baijiahao": "https://baijiahao.baidu.com/builder/rc/content?currentPage=1&pageSize=10",
                }.get(display_platform, "")
            thumb = ""
            if r["article_id"]:
                try:
                    tr = conn.execute(
                        """SELECT ma.public_url FROM material_asset_links mal
                           JOIN material_assets ma ON ma.id = mal.asset_id
                           WHERE mal.article_id=? AND ma.kind='image' AND COALESCE(ma.public_url,'')!=''
                           ORDER BY CASE mal.role WHEN 'cover' THEN 0 ELSE 1 END, mal.sort_order
                           LIMIT 1""",
                        (r["article_id"],),
                    ).fetchone()
                    thumb = (tr["public_url"] if tr else "") or ""
                except Exception:
                    thumb = ""
            summary = r["art_summary"] or ""
            if not summary:
                text = re.sub(r"<[^>]+>", " ", r["art_content"] or "")
                text = re.sub(r"\s+", " ", text).strip()
                summary = text
            pname = PLATFORM_NAMES.get(display_platform) or display_platform
            items.append({
                "id": r["id"],
                "platform": display_platform,
                "platform_name": pname,
                "title": r["art_title"] or (rj.get("article") or {}).get("title") or "未命名",
                "url": link,
                "thumb": thumb,
                "summary": summary[:100],
                "finished_at": r["finished_at"] or r["created_at"],
            })
    return jsonify({"ok": True, "date": today, "items": items})


@app.route("/api/overview/yesterday", methods=["GET"])
def overview_yesterday_api():
    """概览页昨日五项指标：发布数量 / 阅读量 / 收入 / 点赞 / 评论。

    维度已从「今日」改为「昨日」（用户要求概览看昨日表现）。默认基准日为
    (今天 - 1 天)，也可用 ?date=YYYY-MM-DD 覆盖。

    - published_yesterday: 该日创建或更新且已发布的文章数（articles 表）。
    - reads/likes/comments: 优先 platform_daily_metrics（创作者主页「昨日」汇总卡），
      该日无平台汇总记录时回退 article_metrics 逐篇累加，metrics_source 标注来源。
    - impressions_yesterday: 仅平台汇总来源时提供（头条昨日展现量等）。
    - income_yesterday: 来自 platform_daily_income（微信流量主等每日收入）。
      优先取该日；该日无数据则回退到最近一个已结算日（微信昨日可能仍「计算中」，
      用更早 finalized 值），并通过 income_date / income_fallback 标注来源。

    跨天边界（凌晨刚过、平台尚未结算出新一日的数据）时，平台汇总自动回退到
    最近一个有数据的 metric_date 展示，metrics_date 标注实际数据日期，
    metrics_fallback=True 表示并非严格意义的「昨日」。
    """
    from datetime import date as _date, timedelta as _td
    base = (request.args.get("date") or "").strip() or (_date.today() - _td(days=1)).isoformat()
    with get_db() as conn:
        published = conn.execute(
            "SELECT COUNT(*) FROM articles WHERE status='published' "
            "AND (DATE(created_at)=? OR DATE(updated_at)=?)",
            (base, base),
        ).fetchone()[0]
        # 平台汇总查询日：base 无数据就回退到最近有数据的一天（最多往回找 14 天）
        qdate = base
        prows = conn.execute(
            "SELECT platform, impressions, reads, likes, comments, shares, followers_delta, source, updated_at "
            "FROM platform_daily_metrics WHERE metric_date=? ORDER BY platform", (base,)
        ).fetchall()
        if not prows:
            fb = conn.execute(
                "SELECT MAX(metric_date) FROM platform_daily_metrics "
                "WHERE metric_date>=? AND metric_date<?",
                (( _date.today() - _td(days=14)).isoformat(), base),
            ).fetchone()
            if fb and fb[0]:
                qdate = fb[0]
                prows = conn.execute(
                    "SELECT platform, impressions, reads, likes, comments, shares, followers_delta, source, updated_at "
                    "FROM platform_daily_metrics WHERE metric_date=? ORDER BY platform", (qdate,)
                ).fetchall()
        row = conn.execute(
            "SELECT COALESCE(SUM(reads),0), COALESCE(SUM(likes),0), COALESCE(SUM(comments),0) "
            "FROM article_metrics WHERE metric_date=?", (qdate,)
        ).fetchone()
        # 平台「昨日」汇总（创作者主页核心数据卡）优先于逐篇累加：
        # 微信主页给的是去重阅读人数，比逐篇相加更接近真实口径。
        agg = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(impressions),0), COALESCE(SUM(reads),0), "
            "COALESCE(SUM(likes),0), COALESCE(SUM(comments),0), COALESCE(SUM(shares),0) "
            "FROM platform_daily_metrics WHERE metric_date=?", (qdate,)
        ).fetchone()
        if agg[0]:
            reads, likes, comments = agg[2], agg[3], agg[4]
            impressions_yesterday = agg[1]
            metrics_source = "platform_summary"
        else:
            reads, likes, comments = row[0], row[1], row[2]
            impressions_yesterday = 0
            metrics_source = "per_article"
        inc = conn.execute(
            "SELECT income_date, COALESCE(SUM(income),0) AS income "
            "FROM platform_daily_income WHERE income_date=? "
            "AND (source IS NULL OR source!='weixin_ad_cum') ", (base,)
        ).fetchone()
        income_yesterday = inc[1] or 0
        income_date = inc[0]
        income_fallback = False
        if not income_yesterday:
            # 回退到最近一个已结算日「那天」的收入（必须按日分组取最新一天，
            # 不能把历史所有天加总）
            fb = conn.execute(
                "SELECT income_date, COALESCE(SUM(income),0) AS income "
                "FROM platform_daily_income WHERE income_date < ? "
                "AND (source IS NULL OR source!='weixin_ad_cum') "
                "GROUP BY income_date ORDER BY income_date DESC LIMIT 1", (base,)
            ).fetchone()
            if fb and fb[1]:
                income_yesterday = fb[1]
                income_date = fb[0]
                income_fallback = True
        # 收入口径必须与顶部「昨日收入」卡一致：都取 base(昨日)，**不能跟着 qdate 走**。
        # 2026-09-26 踩到的坑：收入同步在 08:30 就把「9/25 的收入」写进 platform_daily_income，
        # 而平台指标汇总要等 12:00 才写成 metric_date=9/25 → 上午这段 metrics 会回退到 9/24，
        # 表格收入列若跟着 qdate 取，就比卡片整整早一天（卡 ¥0.04 / 表 ¥0.13），看着像「两个数对不上」。
        income_meta = {}
        try:
            for r in conn.execute(
                "SELECT platform, COALESCE(SUM(income),0) AS income FROM platform_daily_income "
                "WHERE income_date=? AND (source IS NULL OR source!='weixin_ad_cum') "
                "GROUP BY platform", (base,)
            ).fetchall():
                income_meta[r["platform"]] = {"income": round(float(r["income"] or 0), 2),
                                              "date": base, "fallback": False}
            # 某平台昨日收入还没结算 → 回退到它自己最近一个已结算日，但**必须把日期一起带出去**，
            # 让前端标出来，绝不静默把别的日期的数当成昨日。
            latest = {}
            for r in conn.execute(
                "SELECT platform, income_date, COALESCE(SUM(income),0) AS income "
                "FROM platform_daily_income "
                "WHERE income_date < ? AND (source IS NULL OR source!='weixin_ad_cum') "
                "GROUP BY platform, income_date", (base,)
            ).fetchall():
                pf = r["platform"]
                if pf in income_meta:
                    continue
                prev = latest.get(pf)
                if prev is not None and prev["date"] >= r["income_date"]:
                    continue
                latest[pf] = {"income": round(float(r["income"] or 0), 2),
                              "date": r["income_date"], "fallback": True}
            for pf, meta in latest.items():
                income_meta.setdefault(pf, meta)
        except Exception as exc:
            app_log("warn", "overview.income_map_failed", error=str(exc)[:200])
            income_meta = {}
        # 昨日各平台发布成功数：热点发布队列 status=success，按完成日（无则创建日）归日
        pub_map = {}
        for r in conn.execute(
            "SELECT target_platform, COUNT(*) FROM hotspot_publish_queue "
            "WHERE status='success' AND DATE(COALESCE(finished_at, created_at))=? "
            "GROUP BY target_platform", (base,)
        ).fetchall():
            pf = r["target_platform"] or ""
            pf = "toutiao" if pf == "toutiao_micro" else pf
            pub_map[pf] = pub_map.get(pf, 0) + r[1]
        def _row_dict(platform, src=None, synced=True):
            try:
                pname = PLATFORM_NAMES.get(platform) or platform
            except Exception:
                pname = platform
            src = src if src is not None else {}
            return {
                "platform": platform,
                "platform_name": pname,
                "impressions": src.get("impressions") or 0,
                "reads": src.get("reads") or 0,
                "likes": src.get("likes") or 0,
                "comments": src.get("comments") or 0,
                "shares": src.get("shares") or 0,
                "followers_delta": src.get("followers_delta") or 0,
                # 收入：昨日取不到就给 None（前端显示 '-'），别拿 0 或别的日期的数冒充
                "income": (income_meta.get(platform) or {}).get("income"),
                "income_date": (income_meta.get(platform) or {}).get("date"),
                "income_fallback": (income_meta.get(platform) or {}).get("fallback", False),
                "published": pub_map.get(platform, 0),
                "source": src.get("source"),
                "updated_at": src.get("updated_at"),
                "synced": synced,
                # 未同步时给前端一个解释性提示（各平台结算时点不同）
                "note": None if synced else PLATFORM_SUMMARY_NOTES.get(platform),
            }

        # 目标平台固定列出：该平台昨日没抓到汇总卡时也要占一行并标注「未同步」，
        # 否则整行消失，用户根本看不出数据缺口（头条长期缺行就是这么被忽略的）。
        target_order = ["baijiahao", "weixin", "toutiao"]
        fetched = {r["platform"]: dict(r) for r in prows}
        platforms = [_row_dict(p, fetched.get(p), synced=p in fetched) for p in target_order]
        # 表里出现了清单外的平台也照常展示，不丢数据
        platforms += [
            _row_dict(p, r) for p, r in fetched.items() if p not in target_order
        ]
    return jsonify({
        "date": base,
        "metrics_date": qdate,
        "metrics_fallback": qdate != base,
        "published_yesterday": published or 0,
        "reads_yesterday": reads or 0,
        "likes_yesterday": likes or 0,
        "comments_yesterday": comments or 0,
        "impressions_yesterday": impressions_yesterday or 0,
        "metrics_source": metrics_source,
        "platforms": platforms,
        "income_yesterday": round(float(income_yesterday), 2),
        "income_date": income_date,
        "income_fallback": income_fallback,
    })


@app.route("/api/overview/today", methods=["GET"])
def overview_today_api():
    """兼容旧地址：概览维度已改为「昨日」，这里直接复用昨日逻辑。

    保留该路由仅为向后兼容，新前端请使用 /api/overview/yesterday。
    """
    return overview_yesterday_api()


@app.route("/api/analytics/platforms", methods=["GET"])
def analytics_platforms_api():
    days, _, where, params = analytics_filters(request.args)
    article_where = analytics_article_where(where)
    article_identity = analytics_article_identity_sql("m")
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                m.platform,
                COUNT(*) AS metric_count,
                COUNT(DISTINCT %s) AS article_count,
                COALESCE(SUM(m.impressions),0) AS impressions,
                COALESCE(SUM(m.reads),0) AS reads,
                COALESCE(SUM(m.likes),0) AS likes,
                COALESCE(SUM(m.comments),0) AS comments,
                COALESCE(SUM(m.shares),0) AS shares,
                COALESCE(SUM(m.followers_delta),0) AS followers_delta,
                COALESCE(MAX(m.followers),0) AS followers,
                MAX(m.updated_at) AS updated_at
            FROM article_metrics m
            WHERE %s
            GROUP BY m.platform
            ORDER BY reads DESC, impressions DESC
            """ % (article_identity, article_where),
            params,
        ).fetchall()
        follower_rows = conn.execute(
            """
            SELECT m.platform, COALESCE(MAX(m.followers),0) AS followers
            FROM article_metrics m
            WHERE %s
            GROUP BY m.platform
            """ % where,
            params,
        ).fetchall()
    followers_by_platform = {r["platform"]: r["followers"] for r in follower_rows}
    items = []
    for row in rows:
        item = row_to_dict(row)
        item["platform_name"] = PLATFORM_NAMES.get(item["platform"], item["platform"])
        item["followers"] = max(item.get("followers") or 0, followers_by_platform.get(item["platform"]) or 0)
        item["ctr"] = safe_rate(item.get("reads"), item.get("impressions"))
        interactions = (item.get("likes") or 0) + (item.get("comments") or 0) + (item.get("shares") or 0)
        item["interaction_rate"] = safe_rate(interactions, item.get("reads"))
        item["follower_rate"] = safe_rate(item.get("followers_delta"), item.get("reads"))
        items.append(item)
    return jsonify({"items": items, "days": days})


@app.route("/api/analytics/articles", methods=["GET"])
def analytics_articles_api():
    days, platform, where, params = analytics_filters(request.args)
    where = analytics_article_where(where)
    article_identity = analytics_article_identity_sql("m")
    limit = max(1, min(200, int(request.args.get("limit", 80))))
    try:
        focused_article_id = int(str(request.args.get("article_id") or "0").strip() or 0)
    except Exception:
        focused_article_id = 0
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                m.article_id,
                COALESCE(a.title, m.title) AS title,
                m.platform,
                m.account_id,
                COALESCE(ac.username, '') AS account_username,
                COALESCE(SUM(m.impressions),0) AS impressions,
                COALESCE(SUM(m.reads),0) AS reads,
                COALESCE(SUM(m.likes),0) AS likes,
                COALESCE(SUM(m.comments),0) AS comments,
                COALESCE(SUM(m.shares),0) AS shares,
                COALESCE(SUM(m.followers_delta),0) AS followers_delta,
                COALESCE(MAX(m.followers),0) AS followers,
                MAX(m.metric_date) AS metric_date,
                MAX(m.updated_at) AS updated_at
            FROM article_metrics m
            LEFT JOIN articles a ON a.id=m.article_id
            LEFT JOIN accounts ac ON ac.id=m.account_id
            WHERE %s
            GROUP BY %s, m.platform, m.account_id
            ORDER BY reads DESC, impressions DESC, likes DESC
            LIMIT ?
            """ % (where, article_identity),
            params + [limit],
        ).fetchall()
    items = []
    for row in rows:
        item = row_to_dict(row)
        if focused_article_id and not item.get("article_id"):
            item["matched_article_id"] = focused_article_id
        item["platform_name"] = PLATFORM_NAMES.get(item["platform"], item["platform"])
        item["ctr"] = safe_rate(item.get("reads"), item.get("impressions"))
        interactions = (item.get("likes") or 0) + (item.get("comments") or 0) + (item.get("shares") or 0)
        item["interaction_rate"] = safe_rate(interactions, item.get("reads"))
        item["follower_rate"] = safe_rate(item.get("followers_delta"), item.get("reads"))
        items.append(item)
    return jsonify({"items": items, "days": days, "platform": platform})


@app.route("/api/analytics/trends", methods=["GET"])
def analytics_trends_api():
    days, platform, where, params = analytics_filters(request.args)
    where = analytics_article_where(where)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                m.metric_date AS date,
                COALESCE(SUM(m.impressions),0) AS impressions,
                COALESCE(SUM(m.reads),0) AS reads,
                COALESCE(SUM(m.likes),0) AS likes,
                COALESCE(SUM(m.comments),0) AS comments,
                COALESCE(SUM(m.shares),0) AS shares,
                COALESCE(SUM(m.followers_delta),0) AS followers_delta
            FROM article_metrics m
            WHERE %s
            GROUP BY m.metric_date
            ORDER BY m.metric_date ASC
            """ % where,
            params,
        ).fetchall()
    items = []
    for row in rows:
        item = row_to_dict(row)
        interactions = (item.get("likes") or 0) + (item.get("comments") or 0) + (item.get("shares") or 0)
        item["ctr"] = safe_rate(item.get("reads"), item.get("impressions"))
        item["interaction_rate"] = safe_rate(interactions, item.get("reads"))
        items.append(item)
    return jsonify({"items": items, "days": days, "platform": platform})


@app.route("/api/analytics/snapshots", methods=["GET"])
def analytics_snapshots_api():
    platform = str(request.args.get("platform") or "").strip()
    limit = max(1, min(50, int(request.args.get("limit", 12))))
    params = []
    where = ""
    if platform:
        where = "WHERE s.platform=?"
        params.append(platform)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.platform, s.account_id, s.source_url, s.page_title,
                   length(COALESCE(s.raw_text,'')) AS raw_text_length,
                   s.raw_json, s.created_at,
                   ac.username AS account_username
            FROM analytics_snapshots s
            LEFT JOIN accounts ac ON ac.id=s.account_id
            %s
            ORDER BY s.created_at DESC
            LIMIT ?
            """ % where,
            params + [limit],
        ).fetchall()
    items = []
    for row in rows:
        item = row_to_dict(row)
        item["platform_name"] = PLATFORM_NAMES.get(item["platform"], item["platform"])
        try:
            item["raw_json"] = json.loads(item.get("raw_json") or "{}")
        except Exception:
            item["raw_json"] = {}
        items.append(item)
    return jsonify({"items": items})


@app.route("/api/analytics/sync", methods=["POST"])
def analytics_sync_api():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip()
    account_id = data.get("account_id")
    targets = []
    with get_db() as conn:
        if account_id:
            row = conn.execute("SELECT id, platform FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not row:
                return jsonify({"detail": "账号不存在"}), 404
            targets.append({"account_id": row["id"], "platform": row["platform"]})
        elif platform:
            rows = conn.execute("SELECT id, platform FROM accounts WHERE platform=? ORDER BY id", (platform,)).fetchall()
            if rows:
                targets = [{"account_id": r["id"], "platform": r["platform"]} for r in rows]
            else:
                targets = [{"account_id": None, "platform": platform}]
        else:
            rows = conn.execute(
                "SELECT id, platform FROM accounts WHERE platform IN (%s) ORDER BY platform, id" % ",".join(["?"] * len(ANALYTICS_PLATFORMS)),
                ANALYTICS_PLATFORMS,
            ).fetchall()
            targets = [{"account_id": r["id"], "platform": r["platform"]} for r in rows]
            if not targets:
                targets = [{"account_id": None, "platform": p} for p in ANALYTICS_PLATFORMS[:3]]

    if not targets:
        return jsonify({"detail": "没有可同步的平台或账号"}), 400
    if len(targets) > 6:
        targets = targets[:6]

    results = []
    errors = []
    total_saved = 0
    try:
        for target in targets:
            p = target["platform"]
            if p == "toutiao_micro":
                p = "toutiao"
            try:
                result = snapshot_creator_center(p, account_id=target.get("account_id"))
                total_saved += int(result.get("metrics_saved") or 0)
                results.append(result)
            except Exception as exc:
                app_log("error", "analytics.sync_failed", platform=p, account_id=target.get("account_id"), error=str(exc))
                errors.append({
                    "platform": p,
                    "platform_name": PLATFORM_NAMES.get(p, p),
                    "account_id": target.get("account_id"),
                    "error": str(exc),
                })
    finally:
        # 手动同步完同样关掉自建抓取页，不留悬空标签页
        _close_analytics_created_pages(reason="manual_sync_complete")

    status = 207 if errors and results else (500 if errors and not results else 200)
    # 手动同步也算「最近一次同步」，界面上的「指标同步于 …」才不会只盯着后台定时轮
    if results:
        ANALYTICS_AUTO["last_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ANALYTICS_AUTO["last_saved"] = total_saved
        ANALYTICS_AUTO["errors"] = errors
        return jsonify({
            "ok": not errors,
            "metrics_saved": total_saved,
            "results": results,
            "errors": errors,
        }), status


@app.route("/api/analytics/sync_income", methods=["POST"])
def analytics_sync_income_api():
    """手动触发平台每日收入抓取（当前支持微信公众号流量主）。

    需满足：带远程调试的 Chrome 已启动，且已登录 mp.weixin.qq.com。
    无 Chrome / 未登录时返回 ok=False 与可读 hint，不报错。
    """
    data = request.get_json() or {}
    platform = str(data.get("platform") or "weixin").strip() or "weixin"
    account_id = data.get("account_id")
    if platform != "weixin":
        return jsonify({"ok": False, "error": "unsupported_platform",
                        "hint": "目前仅支持微信公众号(weixin)流量主收益抓取"}), 400
    try:
        result = sync_weixin_income(platform, account_id=account_id, force=True)
    except Exception as exc:
        app_log("error", "analytics.sync_income_failed", error=str(exc))
        return jsonify({"ok": False, "error": "exception", "detail": str(exc)}), 500
    finally:
        # 手动触发同样不残留自建抓取页
        _close_analytics_created_pages(reason="manual_income_complete")
    status = 200 if result.get("ok") else 207
    return jsonify(result), status


# ══════════════════════════════════════════════════════════════════════════════
# 指标后台自动同步
# ══════════════════════════════════════════════════════════════════════════════
# 文章管理里那列「数据」原来只有点按钮才更新。这里加个后台循环定期抓一遍，
# 界面上就默认有数据了。注意这活儿要用专用 Chrome 打创作者页（会把窗口带到前台），
# 按用户要求改成：每日只在 12:00 后跑一轮（各平台「昨日」数据上午才结算完，12 点抓最稳），
# 其余时间一律不跑，避免平台页面频繁弹到前台。当天 12 点后没跑过（如服务重启错过），
# 下一个检查点自动补跑。手动按钮不受影响（force 绕过门闸）。
#   · 启动后先等一会儿，别和热榜预热、定时任务抢浏览器
#   · 同一时刻只跑一轮（_analytics_auto_lock）
#   · 抓不到就记一笔继续，不重试到死——反正下一轮还会来
ANALYTICS_AUTO_SYNC_HOUR = 12        # 每天 12:00 后才允许自动抓
ANALYTICS_AUTO_CHECK_SECONDS = 1800  # 每 30 分钟醒一次检查门闸，12:00~12:30 间触发当日首轮
ANALYTICS_AUTO_FIRST_DELAY = 240
ANALYTICS_AUTO_SYNC_HOURS = 24       # 仅作状态展示用（API 返回给前端）
ANALYTICS_AUTO = {"running": False, "last_at": "", "last_saved": 0, "errors": []}
_analytics_auto_lock = threading.Lock()
_DAILY_SYNC_GATE_KEY = "analytics_daily_sync_last"


def _daily_auto_sync_done():
    """当天 12 点后是否已成功跑过自动同步轮。"""
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?",
                               (_DAILY_SYNC_GATE_KEY,)).fetchone()
    except Exception:
        return False
    return bool(row) and (row[0] or "") == analytics_today()


def _daily_auto_sync_due():
    """到点判断：已过今天 ANALYTICS_AUTO_SYNC_HOUR 点且当天还没跑过。"""
    return datetime.datetime.now().hour >= ANALYTICS_AUTO_SYNC_HOUR and not _daily_auto_sync_done()


def _mark_daily_auto_sync_done():
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=datetime('now','localtime')",
                (_DAILY_SYNC_GATE_KEY, analytics_today()))
    except Exception as exc:
        app_log("warn", "analytics.daily_gate_mark_failed", error=str(exc))


# ── 发布成功后的「顺手」指标同步 ───────────────────────────────────────────────
# 刚发出去的文章，指标要等下一轮自动同步（次日 12:00）才看得到，用户会觉得「数据没及时同步」。
# 所以发布成功后延迟两分钟抓一轮该平台指标：延迟是给发布浏览器流程留收尾时间，
# 别两个流程抢同一个 Chrome。多次发布会合并成一轮，不叠加线程。
# 只抓刚发布平台的作品指标，不附带「昨日」汇总卡/收入——那属于每日 12 点的活儿，
# 顺手同步不该把三个平台的页面都拉起来弹窗。
_pp_sync_lock = threading.Lock()
_pp_sync_pending = set()
_pp_sync_scheduled = False


def schedule_post_publish_metrics_sync(platform=None, delay=120):
    """
    发布成功后安排一轮指标同步（后台线程、可合并去抖）。

    参数:
        platform: 目标平台；toutiao_micro 归并为 toutiao。为空则只并入待跑集合（少见）。
        delay: 延迟秒数，默认 120。

    返回值:
        None。
    """
    global _pp_sync_scheduled
    p = "toutiao" if platform == "toutiao_micro" else platform
    with _pp_sync_lock:
        if p:
            _pp_sync_pending.add(p)
        if _pp_sync_scheduled:
            return
        _pp_sync_scheduled = True

    def _run():
        global _pp_sync_scheduled
        time.sleep(max(5, int(delay)))
        with _pp_sync_lock:
            platforms = sorted(_pp_sync_pending)
            _pp_sync_pending.clear()
            _pp_sync_scheduled = False
        if not platforms:
            return
        if _analytics_auto_lock.locked():
            # 已有一轮在跑（每日定时轮或上一次发布触发的），不硬挤；反正跑完数据也就新了
            app_log("info", "analytics.post_publish_sync_skip_busy", platforms=platforms)
            return
        with _analytics_auto_lock:
            ANALYTICS_AUTO["running"] = True
            try:
                run_analytics_snapshot_round(platforms, with_summary=False)
                app_log("info", "analytics.post_publish_sync_done", platforms=platforms)
            except Exception as exc:
                app_log("warn", "analytics.post_publish_sync_failed", platforms=platforms, error=str(exc))
            finally:
                ANALYTICS_AUTO["running"] = False

    threading.Thread(target=_run, daemon=True).start()


def run_analytics_snapshot_round(platforms=None, with_summary=True):
    """抓一轮创作者中心指标。platforms 为空就按 ANALYTICS_PLATFORMS 全跑。

    with_summary=False 供发布后顺手同步用：只抓指定平台作品指标，
    不跑「昨日」汇总卡与收入（那是每日 12 点定时轮的活儿）。
    """
    targets = []
    for p in (platforms or ANALYTICS_PLATFORMS):
        p = "toutiao" if p == "toutiao_micro" else p
        if p not in targets:
            targets.append(p)
    saved = 0
    errors = []
    try:
        for platform in targets:
            try:
                result = snapshot_creator_center(platform)
                saved += int(result.get("metrics_saved") or 0)
            except Exception as exc:
                errors.append({"platform": platform, "error": str(exc)[:160]})
                app_log("warn", "analytics.auto_sync_failed", platform=platform, error=str(exc))
        # 平台「昨日」汇总卡 + 微信广告收入随每日定时轮刷新（with_summary=False 时跳过）
        if with_summary:
            try:
                summary_results = sync_platform_summary_round()
                summary_failed = [pf for pf, r in summary_results.items() if not r.get("ok")]
                if summary_failed:
                    errors.append({"platform_summary": summary_failed})
            except Exception as exc:
                errors.append({"platform_summary": str(exc)[:160]})
                app_log("warn", "analytics.auto_sync_summary_failed", error=str(exc))
    finally:
        # 本轮自建的抓取标签页全部关闭：共享页复用只省轮内的导航，轮与轮之间
        # 间隔一天，留着只会让用户看到「页面开完不关」，一天积几个。
        _close_analytics_created_pages(reason="snapshot_round_complete")
    ANALYTICS_AUTO["last_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ANALYTICS_AUTO["last_saved"] = saved
    ANALYTICS_AUTO["errors"] = errors
    app_log("info", "analytics.auto_sync_done", saved=saved, failed=len(errors), with_summary=with_summary)
    return {"ok": not errors, "metrics_saved": saved, "errors": errors,
            "at": ANALYTICS_AUTO["last_at"]}


def _analytics_auto_loop():
    time.sleep(ANALYTICS_AUTO_FIRST_DELAY)
    while True:
        if _daily_auto_sync_due() and not _analytics_auto_lock.locked():
            with _analytics_auto_lock:
                ANALYTICS_AUTO["running"] = True
                try:
                    run_analytics_snapshot_round()
                    # 跑完（含个别平台失败）就记门闸：失败重试到死只会一直弹页面，
                    # 缺的数据次日 12 点会自动补，手动按钮随时可 force 补。
                    _mark_daily_auto_sync_done()
                except Exception as exc:
                    app_log("error", "analytics.auto_sync_error", error=str(exc))
                finally:
                    ANALYTICS_AUTO["running"] = False
        time.sleep(ANALYTICS_AUTO_CHECK_SECONDS)


def start_analytics_auto_sync():
    threading.Thread(target=_analytics_auto_loop, daemon=True).start()
    app_log("info", "analytics.auto_sync_started",
            daily_hour=ANALYTICS_AUTO_SYNC_HOUR, check_seconds=ANALYTICS_AUTO_CHECK_SECONDS,
            first_delay=ANALYTICS_AUTO_FIRST_DELAY)


@app.route("/api/analytics/auto-sync", methods=["GET"])
def analytics_auto_sync_status_api():
    """后台指标同步的状态（界面上显示「指标同步于 …」用）。"""
    return jsonify({"ok": True, "every_hours": ANALYTICS_AUTO_SYNC_HOURS,
                    "daily_hour": ANALYTICS_AUTO_SYNC_HOUR,
                    "daily_done": _daily_auto_sync_done(), **ANALYTICS_AUTO})


# ══════════════════════════════════════════════════════════════════════════════
# 任务 API
# ══════════════════════════════════════════════════════════════════════════════
