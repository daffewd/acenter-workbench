import type { NewsItem } from "@shared/types"

interface ExtraInfo {
  views?: number
  challengeId?: string
  challengeName?: string
}

interface CardItem {
  id: string
  type: number // 1 = music, 3 = hashtag
  title: string
  subTitle: string
  description?: string
  link: string
  extraInfo?: ExtraInfo
}

interface DiscoverBlock {
  exploreList: Array<{ cardItem: CardItem }>
}

interface DiscoverRes {
  statusCode: number
  body: DiscoverBlock[]
}

/**
 * TikTok 发现页热门话题/音乐
 *
 * 直接调用 TikTok 公开的 discover 端点（无需登录、无需 token）。
 * 接口返回两个 block：
 *   - block 0：热门话题（hashtag）
 *   - block 1：热门音乐（music）
 *
 * 本源默认输出两个子源：tag（话题）/ music（音乐）。
 *
 * @param kind 子源类型："tag" 输出热门话题，"music" 输出热门音乐
 * @returns NewsItem 列表，title 为话题/曲名，url 跳转 TikTok
 * @throws 当 TikTok 端点返回非 200 或结构异常时
 */
function discover(kind: "tag" | "music") {
  return defineSource(async () => {
    const url = "https://www.tiktok.com/node/share/discover?noUser=1&count=30"
    const ctrl = new AbortController()
    const t = setTimeout(() => ctrl.abort(), 15000)
    let res: Response
    try {
      res = await fetch(url, {
        signal: ctrl.signal,
        headers: {
          "User-Agent":
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
          "Accept": "application/json",
          "Referer": "https://www.tiktok.com/discover",
        },
      })
    } finally {
      clearTimeout(t)
    }
    if (!res.ok) throw new Error(`tiktok discover ${res.status}`)

    const data = await res.json() as DiscoverRes
    const blocks = data?.body ?? []
    const wantedType = kind === "tag" ? 3 : 1
    const targetBlock = blocks.find(b => b.exploreList?.[0]?.cardItem?.type === wantedType)
    const list = targetBlock?.exploreList ?? []

    return list.map<NewsItem>(({ cardItem: c }) => ({
      id: c.id,
      title: c.title,
      url: `https://www.tiktok.com${c.link}`,
      extra: {
        info: c.subTitle,
        hover: c.description,
      },
    }))
  })
}

export default defineSource({
  "tiktok": discover("tag"),
  "tiktok-tag": discover("tag"),
  "tiktok-music": discover("music"),
})
