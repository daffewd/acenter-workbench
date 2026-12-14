import process from "node:process"
import type { NewsItem } from "@shared/types"

interface YTRes {
  items: Array<{
    id: string
    snippet: {
      title: string
      channelTitle: string
    }
    statistics?: {
      viewCount?: string
      likeCount?: string
    }
  }>
}

/**
 * YouTube Trending 热门视频抓取
 *
 * 通过 YouTube Data API v3 `videos?chart=mostPopular` 端点获取，
 * 需要在 .env.server 中配置 `YOUTUBE_API_KEY`。免费配额 10000 units/day，
 * 单次请求约消耗 1~3 units。
 *
 * @param regionCode ISO 3166-1 两位国家码，默认 US
 * @returns 热门视频列表
 * @throws 当 YOUTUBE_API_KEY 未配置或 Google API 返回错误时抛出
 */
function trending(regionCode: string) {
  return defineSource(async () => {
    const apiKey = process.env.YOUTUBE_API_KEY
    if (!apiKey) {
      throw new Error("Missing YOUTUBE_API_KEY in .env.server")
    }

    const url = `https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics&chart=mostPopular&maxResults=30&regionCode=${regionCode}&key=${apiKey}`
    const res = await myFetch(url) as YTRes

    return (res.items ?? []).map<NewsItem>((v) => {
      const views = v.statistics?.viewCount
      const likes = v.statistics?.likeCount
      const info = [
        views ? `▶ ${Number(views).toLocaleString()}` : "",
        likes ? `👍 ${Number(likes).toLocaleString()}` : "",
        v.snippet.channelTitle,
      ].filter(Boolean).join(" · ")
      return {
        id: v.id,
        title: v.snippet.title,
        url: `https://www.youtube.com/watch?v=${v.id}`,
        extra: { info },
      }
    })
  })
}

export default defineSource({
  "youtube": trending("US"),
  "youtube-us": trending("US"),
  "youtube-jp": trending("JP"),
  "youtube-hk": trending("HK"),
})
