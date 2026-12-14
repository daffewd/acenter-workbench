import { XMLParser } from "fast-xml-parser"
import type { NewsItem } from "@shared/types"

interface AtomEntry {
  id: string
  title: string
  link?: { "@_href"?: string } | { "@_href"?: string }[]
  author?: { name?: string }
  updated?: string
}

interface AtomFeed {
  feed: { entry: AtomEntry[] | AtomEntry }
}

/**
 * Reddit r/popular 热门帖子
 *
 * 使用 Reddit 的 Atom RSS 接口，并通过原生 fetch（带浏览器 UA + Referer）避开反爬。
 * 直接用 ofetch (`myFetch`) 会触发 403，原因是 Reddit 对默认 UA 严格拦截；
 * 这里手动构造请求并用 fast-xml-parser 解析。
 *
 * @returns 热门帖子列表；失败时返回空数组，不影响其他源
 */
const popular = defineSource(async () => {
  try {
    const res = await fetch("https://www.reddit.com/r/popular/.rss?limit=50", {
      headers: {
        "User-Agent":
          "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "application/atom+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.reddit.com/",
      },
    })
    if (!res.ok) return []
    const xml = await res.text()
    const parsed = new XMLParser({ ignoreAttributes: false }).parse(xml) as AtomFeed
    const rawEntries = parsed?.feed?.entry
    const entries: AtomEntry[] = Array.isArray(rawEntries) ? rawEntries : rawEntries ? [rawEntries] : []

    return entries.map<NewsItem>((e) => {
      const link = Array.isArray(e.link) ? e.link[0] : e.link
      const href = link?.["@_href"] ?? `https://www.reddit.com${e.id}`
      return {
        id: e.id,
        title: typeof e.title === "string" ? e.title : String(e.title ?? ""),
        url: href,
        extra: e.author?.name ? { info: e.author.name } : undefined,
      }
    })
  } catch {
    return []
  }
})

export default defineSource({
  "reddit": popular,
  "reddit-popular": popular,
})
