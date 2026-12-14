import { XMLParser } from "fast-xml-parser"
import type { NewsItem } from "@shared/types"

interface RSSItem {
  title: string
  link: string
  pubDate?: string
  "ht:approx_traffic"?: string
  "ht:news_item"?: NewsItemNode | NewsItemNode[]
}

interface NewsItemNode {
  "ht:news_item_title"?: string
  "ht:news_item_url"?: string
  "ht:news_item_source"?: string
}

interface RSSDoc {
  rss: { channel: { item: RSSItem[] | RSSItem } }
}

/**
 * Google Trends 每日搜索热榜
 *
 * 数据源使用 trends.google.com.hk 的 RSS（trends.google.com 在中国大陆 DNS 不可达），
 * 返回各地区当日热搜词及其代表新闻条目。
 *
 * @param geo ISO 3166-1 两位国家代码，例如 "US" / "HK" / "JP"
 * @returns 热搜词列表，每个 item 的 title 为搜索词，url 跳转 Google 搜索
 * @throws 当 trends.google.com.hk 不可达或 RSS 结构变化导致解析失败
 */
function trends(geo: string) {
  return defineSource(async () => {
    const url = `https://trends.google.com.hk/trending/rss?geo=${geo}`
    // 直接使用原生 fetch，避免 myFetch 受 --use-env-proxy 影响导致超时
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 20000)
    let xml: string
    try {
      const res = await fetch(url, {
        signal: ctrl.signal,
        headers: {
          "User-Agent":
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
          "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
        },
      })
      if (!res.ok) throw new Error(`google trends ${res.status}`)
      xml = await res.text()
    } finally {
      clearTimeout(t)
    }
    const parsed = new XMLParser({ ignoreAttributes: false }).parse(xml) as RSSDoc
    const raw = parsed?.rss?.channel?.item
    const items: RSSItem[] = Array.isArray(raw) ? raw : raw ? [raw] : []

    return items.map<NewsItem>((it) => {
      const title = String(it.title ?? "").trim()
      const traffic = it["ht:approx_traffic"]
      const firstNews = Array.isArray(it["ht:news_item"]) ? it["ht:news_item"][0] : it["ht:news_item"]
      const newsUrl = firstNews?.["ht:news_item_url"]
      const newsSource = firstNews?.["ht:news_item_source"]
      const info = [traffic ? `🔥 ${traffic}` : "", newsSource].filter(Boolean).join(" · ")
      return {
        id: `${geo}-${title}`,
        title,
        url: newsUrl ?? `https://www.google.com/search?q=${encodeURIComponent(title)}`,
        extra: info ? { info } : undefined,
      }
    })
  })
}

export default defineSource({
  "googletrends": trends("US"),
  "googletrends-us": trends("US"),
  "googletrends-hk": trends("HK"),
  "googletrends-jp": trends("JP"),
  "googletrends-gb": trends("GB"),
})
