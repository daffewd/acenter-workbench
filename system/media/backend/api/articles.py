from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional
import datetime

from database import get_db, Article

router = APIRouter()


class ArticleCreate(BaseModel):
    title: str
    content: Optional[str] = None
    summary: Optional[str] = None


class ArticleOut(BaseModel):
    id: int
    title: str
    content: Optional[str]
    summary: Optional[str]
    status: str
    created_at: datetime.datetime
    updated_at: datetime.datetime

    model_config = {"from_attributes": True}


@router.get("", response_model=list[ArticleOut])
async def list_articles(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Article).order_by(Article.created_at.desc()))
    return result.scalars().all()


@router.post("", response_model=ArticleOut)
async def create_article(data: ArticleCreate, db: AsyncSession = Depends(get_db)):
    article = Article(**data.model_dump())
    db.add(article)
    await db.commit()
    await db.refresh(article)
    return article


@router.put("/{article_id}", response_model=ArticleOut)
async def update_article(article_id: int, data: ArticleCreate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Article).where(Article.id == article_id))
    article = result.scalar_one_or_none()
    if not article:
        raise HTTPException(404, "文章不存在")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(article, k, v)
    article.updated_at = datetime.datetime.now()
    await db.commit()
    await db.refresh(article)
    return article


@router.delete("/{article_id}")
async def delete_article(article_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Article).where(Article.id == article_id))
    article = result.scalar_one_or_none()
    if not article:
        raise HTTPException(404, "文章不存在")
    await db.delete(article)
    await db.commit()
    return {"ok": True}
