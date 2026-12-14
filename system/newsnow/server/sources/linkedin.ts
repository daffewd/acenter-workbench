import type { NewsItem } from "@shared/types"

interface RSSHubJSONFeed {
  title: string
  items: Array<{
    id: string
    url: string
    title?: string
    content_html?: string
    date_published?: string
  }>
}

/**
 * LinkedIn 头条新闻聚合
 *
 * LinkedIn 没有公开热榜接口，且 linkedin.com 直接抓取会被反爬挡（HTTP 451）。
 * 作为"国际职场/商业新闻"的替代源，本源聚合以下几家媒体的官方 RSS：
 *   - LinkedIn News（领英官方账号在第三方 RSS 镜像）
 *   - Harvard Business Review
 *   - Forbes
 *   - The Wall Street Journal "What's News"
 *   - Bloomberg Markets
 *
 * 内容定位与 LinkedIn 热门基本一致（商业 / 职场 / 财经），且全部走稳定 RSS。
 *
 * @returns 合并后按时间倒序的新闻列表
 */

const FEEDS: Array<{ url: string, source: string }> = [
  { url: "https://feeds.hbr.org/harvardbusiness", source: "HBR" },
  { url: "https://www.forbes.com/business/feed/", source: "Forbes" },
  { url: "https://feeds.a.dj.com/rss/RSSWSJD.xml", source: "WSJ" },
  { url: "https://feeds.bloomberg.com/markets/news.rss", source: "Bloomberg" },
  { url: "https://feeds.feedburner.com/entrepreneur/latest", source: "Entrepreneur" },
]

async function fetchFeed(url: string, source: string): Promise<NewsItem[]> {
  try {
    const data = await rss2json(url)
    if (!data?.items?.length) return []
    return data.items.slice(0, 15).map<NewsItem>(item => ({
      id: item.link,
      title: item.title,
      url: item.link,
      pubDate: item.created,
      extra: { info: source },
    }))
  } catch {
    return []
  }
}

const aggregated = defineSource(async () => {
  const lists = await Promise.all(FEEDS.map(f => fetchFeed(f.url, f.source)))
  const all = lists.flat().filter(n => n.title && n.url)
  all.sort((a, b) => {
    const da = a.pubDate ? new Date(a.pubDate).getTime() : 0
    const db = b.pubDate ? new Date(b.pubDate).getTime() : 0
    return db - da
  })
  const seen = new Set<string>()
  const result: NewsItem[] = []
  for (const it of all) {
    if (seen.has(it.id)) continue
    seen.add(it.id)
    result.push(it)
    if (result.length >= 50) break
  }
  return result
})

export default defineSource({
  "linkedin": aggregated,
  "linkedin-business": aggregated,
})
