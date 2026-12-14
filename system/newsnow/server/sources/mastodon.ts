import type { NewsItem } from "@shared/types"

interface MastoStatus {
  id: string
  url: string
  uri: string
  content: string
  created_at: string
  language?: string
  replies_count: number
  reblogs_count: number
  favourites_count: number
  account: {
    acct: string
    display_name: string
  }
}

interface MastoTag {
  name: string
  url: string
  history: Array<{ accounts: string, uses: string }>
}

interface MastoLink {
  url: string
  title: string
  description?: string
  provider_name?: string
  history?: Array<{ accounts: string }>
}

/**
 * Mastodon Trending 抓取
 *
 * 直接调用 mastodon.social 公开实例的 trends 接口：
 *   - statuses：当前最热的公开嘟文
 *   - tags：当前最热的话题标签
 *   - links：当前最多被引用的外部链接（更接近"新闻热榜"）
 *
 * 三个子源都不需要身份认证，速率限制宽松。
 *
 * @param kind 子源类型："statuses" / "tags" / "links"
 * @returns 标准 NewsItem 列表
 * @throws 当 mastodon.social 不可达或返回非 200 时
 */
function trending(kind: "statuses" | "tags" | "links") {
  return defineSource(async () => {
    const url = `https://mastodon.social/api/v1/trends/${kind}?limit=30`
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 15000)
    let res: Response
    try {
      res = await fetch(url, {
        signal: ctrl.signal,
        headers: {
          "User-Agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/124.0",
          "Accept": "application/json",
        },
      })
    } finally {
      clearTimeout(t)
    }
    if (!res.ok) throw new Error(`mastodon ${kind} ${res.status}`)

    if (kind === "statuses") {
      const data = await res.json() as MastoStatus[]
      return data.map<NewsItem>((s) => {
        const text = s.content.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()
        const title = text.length > 140 ? `${text.slice(0, 140)}…` : text || `@${s.account.acct}`
        return {
          id: s.id,
          title,
          url: s.url,
          pubDate: s.created_at,
          extra: {
            info: `@${s.account.acct} · ↻ ${s.reblogs_count} · ★ ${s.favourites_count}`,
          },
        }
      })
    }

    if (kind === "tags") {
      const data = await res.json() as MastoTag[]
      return data.map<NewsItem>((tag) => {
        const recent = tag.history?.[0]
        const uses = recent ? `📈 ${recent.uses} · 👥 ${recent.accounts}` : ""
        return {
          id: tag.name,
          title: `#${tag.name}`,
          url: tag.url,
          extra: uses ? { info: uses } : undefined,
        }
      })
    }

    // links
    const data = await res.json() as MastoLink[]
    return data.map<NewsItem>((l) => {
      const recent = l.history?.[0]
      return {
        id: l.url,
        title: l.title || l.url,
        url: l.url,
        extra: {
          info: [l.provider_name, recent ? `👥 ${recent.accounts}` : ""].filter(Boolean).join(" · "),
          hover: l.description,
        },
      }
    })
  })
}

export default defineSource({
  "mastodon": trending("statuses"),
  "mastodon-statuses": trending("statuses"),
  "mastodon-tags": trending("tags"),
  "mastodon-links": trending("links"),
})
