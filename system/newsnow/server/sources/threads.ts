import type { NewsItem } from "@shared/types"

/**
 * Threads（Meta 短文本平台）热门账号聚合源
 *
 * Threads 没有公开的"全网热门"接口，因此本源订阅一组高粉账号，把他们的最新帖按时间合并。
 * 数据通过 RSSHub 公共实例（rsshub.rssforever.com）获取 `/threads/:user` 路由的 JSON Feed。
 *
 * 维护账号列表参考：Meta 官方账号、主流科技 / 媒体账号。
 *
 * @returns 合并后的 Threads 帖子列表，按发布时间倒序
 * @throws 当 RSSHub 公共实例全部不可达时返回空数组，避免阻塞前端
 */

const USERS = [
  "zuck",
  "mosseri",
  "instagram",
  "meta",
  "threads",
  "natgeo",
  "nasa",
  "bbcnews",
  "theverge",
  "techcrunch",
]

interface RSSHubJSONFeed {
  title: string
  home_page_url: string
  items: Array<{
    id: string
    url: string
    title?: string
    content_html?: string
    date_published?: string
    authors?: Array<{ name?: string }>
  }>
}

async function fetchUser(user: string): Promise<NewsItem[]> {
  const url = `https://rsshub.rssforever.com/threads/${user}?format=json&limit=5`
  try {
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 20000)
    let res: Response
    try {
      res = await fetch(url, {
        signal: ctrl.signal,
        headers: {
          "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0",
          "Accept": "application/json",
        },
      })
    } finally {
      clearTimeout(t)
    }
    if (!res.ok) {
      console.warn(`[threads] ${user} HTTP ${res.status}`)
      return []
    }
    const json = await res.json() as RSSHubJSONFeed
    return (json.items ?? []).map<NewsItem>((it) => {
      const text = (it.title ?? it.content_html ?? "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()
      return {
        id: it.id || it.url,
        title: text.length > 140 ? `${text.slice(0, 140)}…` : text || `@${user}`,
        url: it.url,
        pubDate: it.date_published,
        extra: { info: `@${user}` },
      }
    })
  } catch (e) {
    console.warn(`[threads] ${user} fail:`, (e as Error).message)
    return []
  }
}

const popular = defineSource(async () => {
  const lists = await Promise.all(USERS.map(fetchUser))
  const all = lists.flat().filter(n => n.title && n.url)
  all.sort((a, b) => {
    const da = a.pubDate ? new Date(a.pubDate).getTime() : 0
    const db = b.pubDate ? new Date(b.pubDate).getTime() : 0
    return db - da
  })
  // 去重 + 截断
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
  "threads": popular,
  "threads-popular": popular,
})
