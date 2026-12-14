import type { NewsItem } from "@shared/types"

interface XhsItem {
  item_key: string
  title: string
  view_num: string
  tag: string
  www_url: string
}

interface RebangRes {
  code: number
  data: {
    list: string // JSON string
  }
}

/**
 * 小红书热点榜
 *
 * 小红书官方接口需登录态/签名，公开接入困难。本源走聚合站 rebang.today 的公开 API：
 *   https://api.rebang.today/v1/items?tab=xiaohongshu&sub_tab=hot-search
 * 它每分钟刷新一次小红书热搜。
 *
 * @returns 小红书热点列表，title 为热搜词，url 跳转小红书搜索页
 * @throws 当 rebang.today API 不可用或返回非 200 时
 */
const hot = defineSource(async () => {
  const url = "https://api.rebang.today/v1/items?tab=xiaohongshu&sub_tab=hot-search&page=1&version=1"
  const ctrl = new AbortController()
  const t = setTimeout(() => ctrl.abort(), 15000)
  let res: Response
  try {
    res = await fetch(url, {
      signal: ctrl.signal,
      headers: {
        "User-Agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/124.0",
        "Accept": "application/json",
        "Referer": "https://rebang.today/",
        "Origin": "https://rebang.today",
      },
    })
  } finally {
    clearTimeout(t)
  }
  if (!res.ok) throw new Error(`xhs ${res.status}`)
  const json = await res.json() as RebangRes
  const list = JSON.parse(json.data.list) as XhsItem[]
  return list.map<NewsItem>(it => ({
    id: it.item_key,
    title: it.title,
    url: it.www_url,
    extra: {
      info: [it.tag === "热" ? "🔥 热" : it.tag, it.view_num].filter(Boolean).join(" · "),
    },
  }))
})

export default defineSource({
  "xiaohongshu": hot,
  "xiaohongshu-hot": hot,
})
