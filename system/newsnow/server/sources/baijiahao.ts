import type { NewsItem } from "@shared/types"

interface BaiduWidgetRes {
  errno: number
  data: {
    LocalNews: {
      data: {
        cityid: number
        name: string
        rows: {
          pic?: { url: string, title: string, time?: string }
          first?: Array<{ url: string, title: string, time?: string }>
          second?: Array<{ url: string, title: string, time?: string }>
        }
      }
    }
  }
}

/**
 * 百家号热文（数据源：百度新闻 LocalNews widget）
 *
 * 百家号本身没有独立的热榜对外接口；其内容入口主要在 `news.baidu.com`
 * 的本地新闻 widget。该接口返回的 `LocalNews` 中第一部分（pic + first）
 * 几乎全部为 baijiahao 链接，是接近"百家号热文"的最优公开数据。
 *
 * @returns 百家号热文列表（含发布时间），地区由出口 IP 决定
 * @throws 当百度接口返回非 200 或结构异常时
 */
const hot = defineSource(async () => {
  const url = "https://news.baidu.com/widget?id=LocalNews&ajax=json"
  const ctrl = new AbortController()
  const t = setTimeout(() => ctrl.abort(), 15000)
  let res: Response
  try {
    res = await fetch(url, {
      signal: ctrl.signal,
      headers: {
        "User-Agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/124.0",
        "Accept": "application/json",
        "Referer": "https://news.baidu.com/",
      },
    })
  } finally {
    clearTimeout(t)
  }
  if (!res.ok) throw new Error(`baijiahao ${res.status}`)
  const data = await res.json() as BaiduWidgetRes
  const rows = data?.data?.LocalNews?.data?.rows
  if (!rows) return []
  const city = data.data.LocalNews.data.name

  const items: Array<{ url: string, title: string, time?: string }> = []
  if (rows.pic) items.push(rows.pic)
  if (rows.first) items.push(...rows.first)
  if (rows.second) items.push(...rows.second)

  return items
    .filter(it => it.url.includes("baijiahao.baidu.com"))
    .map<NewsItem>(it => ({
      id: it.url,
      title: it.title,
      url: it.url,
      extra: {
        info: [city, it.time].filter(Boolean).join(" · "),
      },
    }))
})

export default defineSource({
  "baijiahao": hot,
  "baijiahao-hot": hot,
})
