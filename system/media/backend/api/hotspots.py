from fastapi import APIRouter, Depends, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
from pydantic import BaseModel
import httpx
import asyncio
import datetime

from database import get_db, Hotspot

router = APIRouter()


class HotspotOut(BaseModel):
    id: int
    title: str
    platform: str
    heat_score: int | None
    url: str | None
    fetched_at: datetime.datetime

    model_config = {"from_attributes": True}


@router.get("", response_model=list[HotspotOut])
async def list_hotspots(platform: str = "", limit: int = 50, db: AsyncSession = Depends(get_db)):
    query = select(Hotspot).order_by(desc(Hotspot.fetched_at))
    if platform:
        query = query.where(Hotspot.platform == platform)
    query = query.limit(limit)
    result = await db.execute(query)
    return result.scalars().all()


@router.post("/fetch")
async def fetch_hotspots(background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """触发一次热点抓取（后台异步执行）"""
    background_tasks.add_task(_do_fetch, db)
    return {"ok": True, "msg": "热点抓取已启动"}


async def _fetch_weibo() -> list[dict]:
    """抓取微博热搜"""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://weibo.com/ajax/side/hotSearch",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"},
            )
            data = resp.json()
            items = data.get("data", {}).get("realtime", [])
            return [
                {
                    "title": item.get("note", item.get("word", "")),
                    "platform": "weibo",
                    "heat_score": item.get("num", 0),
                    "url": f"https://s.weibo.com/weibo?q={item.get('word', '')}",
                }
                for item in items[:20]
                if item.get("note") or item.get("word")
            ]
    except Exception:
        return []


async def _fetch_zhihu() -> list[dict]:
    """抓取知乎热榜"""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=20",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0",
                    "x-api-version": "3.0.91",
                },
            )
            data = resp.json()
            items = data.get("data", [])
            return [
                {
                    "title": item.get("target", {}).get("title", ""),
                    "platform": "zhihu",
                    "heat_score": int(item.get("detail_text", "0 万").replace(" 万", "").replace(",", "") or 0),
                    "url": f"https://www.zhihu.com/question/{item.get('target', {}).get('id', '')}",
                }
                for item in items
                if item.get("target", {}).get("title")
            ]
    except Exception:
        return []


async def _do_fetch(db: AsyncSession):
    results = await asyncio.gather(_fetch_weibo(), _fetch_zhihu())
    all_items = [item for sublist in results for item in sublist]
    async with db.begin():
        for item in all_items:
            hotspot = Hotspot(**item)
            db.add(hotspot)
