from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional
import datetime

from database import get_db, PublishTask, Article, Account

router = APIRouter()


class TaskCreate(BaseModel):
    article_id: int
    account_ids: list[int]
    scheduled_time: Optional[datetime.datetime] = None
    risk_level: str = "balanced"


class TaskOut(BaseModel):
    id: int
    article_id: int
    account_id: int
    article_title: Optional[str] = None
    account_platform: Optional[str] = None
    account_username: Optional[str] = None
    scheduled_time: Optional[datetime.datetime]
    actual_time: Optional[datetime.datetime]
    status: str
    result_url: Optional[str]
    error_msg: Optional[str]
    retry_count: int
    risk_level: str
    created_at: datetime.datetime

    model_config = {"from_attributes": True}


PLATFORM_NAMES = {
    "xiaohongshu": "小红书", "toutiao": "今日头条", "zhihu": "知乎",
    "bilibili": "B站", "baijiahao": "百家号", "weixin": "微信公众号",
    "penguin": "企鹅号", "wangyi": "网易号", "dayu": "大鱼号",
}


@router.get("", response_model=list[TaskOut])
async def list_tasks(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(PublishTask, Article.title, Account.platform, Account.username)
        .join(Article, PublishTask.article_id == Article.id, isouter=True)
        .join(Account, PublishTask.account_id == Account.id, isouter=True)
        .order_by(PublishTask.created_at.desc())
    )
    rows = result.all()
    tasks = []
    for task, article_title, platform, username in rows:
        d = {k: v for k, v in task.__dict__.items() if k != "_sa_instance_state"}
        d["article_title"] = article_title
        d["account_platform"] = PLATFORM_NAMES.get(platform, platform) if platform else None
        d["account_username"] = username
        tasks.append(TaskOut(**d))
    return tasks


@router.post("")
async def create_tasks(data: TaskCreate, db: AsyncSession = Depends(get_db)):
    """为一篇文章创建多个账号的发帖任务"""
    # 校验文章存在
    article = await db.get(Article, data.article_id)
    if not article:
        raise HTTPException(404, "文章不存在")

    created = []
    for account_id in data.account_ids:
        account = await db.get(Account, account_id)
        if not account:
            continue
        task = PublishTask(
            article_id=data.article_id,
            account_id=account_id,
            scheduled_time=data.scheduled_time,
            risk_level=data.risk_level,
            status="pending",
        )
        db.add(task)
        created.append(account_id)

    await db.commit()
    return {"ok": True, "created": len(created)}


@router.patch("/{task_id}/status")
async def update_task_status(
    task_id: int,
    status: str,
    result_url: Optional[str] = None,
    error_msg: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    task = await db.get(PublishTask, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    task.status = status
    if result_url:
        task.result_url = result_url
    if error_msg:
        task.error_msg = error_msg
    if status == "success":
        task.actual_time = datetime.datetime.now()
    await db.commit()
    return {"ok": True}


@router.delete("/{task_id}")
async def delete_task(task_id: int, db: AsyncSession = Depends(get_db)):
    task = await db.get(PublishTask, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    await db.delete(task)
    await db.commit()
    return {"ok": True}
