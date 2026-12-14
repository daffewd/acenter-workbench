import * as cheerio from "cheerio"
import type { NewsItem } from "@shared/types"

/**
 * 微信公众号 24 小时热文
 *
 * 微信生态对外完全封闭，没有任何官方公开热榜。本源走第三方聚合站
 * tophub.today 的"微信 24h 热文榜"页面，解析其表格。
 *
 * 数据更新频率：每小时左右。
 *
 * @returns 24 小时内热门公众号文章，title 为文章标题，url 跳转 mp.weixin.qq.com
 * @throws 当 tophub.today 不可达或页面结构变化导致解析失败
 */
const hot = defineSource(async () => {
  const url = "https://tophub.today/n/WnBe01o371"
  const ctrl = new AbortController()
  const t = setTimeout(() => ctrl.abort(), 15000)
  let res: Response
  try {
    res = await fetch(url, {
      signal: ctrl.signal,
      headers: {
        "User-Agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/124.0",
        "Accept": "text/html",
      },
    })
  } finally {
    clearTimeout(t)
  }
  if (!res.ok) throw new Error(`weixin ${res.status}`)
  const html = await res.text()
  const $ = cheerio.load(html)

  const items: NewsItem[] = []
  $("table tr").each((_, tr) => {
    const $a = $(tr).find("a").first()
    const url = $a.attr("href")
    const title = $a.text().replace(/\s+/g, " ").trim()
    if (!url || !title || !url.includes("mp.weixin.qq.com")) return
    const hot = $(tr).find("td").last().text().replace(/\s+/g, " ").trim()
    items.push({
      id: url,
      title,
      url,
      extra: hot ? { info: hot } : undefined,
    })
  })
  return items
})

export default defineSource({
  "weixin": hot,
  "weixin-hot": hot,
})
