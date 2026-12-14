import * as cheerio from "cheerio"
import type { NewsItem } from "@shared/types"

/**
 * 通过 trends24.in 抓取 Twitter/X 实时趋势
 *
 * 因 X 官方免费 API 不再开放 trends 端点，这里使用第三方聚合站 trends24.in。
 * 该站点会按国家/地区聚合最近的 Twitter 趋势 HTML 列表。
 *
 * @param region trends24 路径段，例如 "" (全球) 或 "united-states" / "china" / "japan"
 * @returns 趋势话题列表
 * @throws 当 trends24.in 不可达或页面结构变化时可能返回空数组
 */
function trending(region = "") {
  return defineSource(async () => {
    const baseURL = "https://trends24.in"
    const url = region ? `${baseURL}/${region}/` : `${baseURL}/`
    const html = await myFetch(url, {
      headers: {
        "User-Agent":
          "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
      },
    }) as string

    const $ = cheerio.load(html)
    const news: NewsItem[] = []
    const seen = new Set<string>()

    // trends24 用多个时间段列表展示趋势，取最近一个时间段（第一个 ol.trend-card__list）
    $(".trend-card__list").first().find("li a").each((_, el) => {
      const $a = $(el)
      const title = $a.text().trim()
      if (!title || seen.has(title)) return
      seen.add(title)
      const href = $a.attr("href") ?? `https://x.com/search?q=${encodeURIComponent(title)}`
      const tweets = $a.parent().find(".tweet-count").text().trim()
      news.push({
        id: title,
        title,
        url: href,
        extra: tweets ? { info: tweets } : undefined,
      })
    })

    return news
  })
}

export default defineSource({
  "xtrending": trending(""),
  "xtrending-global": trending(""),
  "xtrending-us": trending("united-states"),
  "xtrending-jp": trending("japan"),
})
