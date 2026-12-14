from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional
import datetime

from database import get_db, Account

router = APIRouter()

PLATFORMS = [
    "xiaohongshu", "toutiao", "zhihu", "bilibili",
    "baijiahao", "weixin", "penguin", "wangyi", "dayu"
]

PLATFORM_NAMES = {
    "xiaohongshu": "小红书",
    "toutiao": "今日头条",
    "zhihu": "知乎",
    "bilibili": "B站",
    "baijiahao": "百家号",
    "weixin": "微信公众号",
    "penguin": "企鹅号",
    "wangyi": "网易号",
    "dayu": "大鱼号",
}


class AccountCreate(BaseModel):
    platform: str
    nickname: Optional[str] = None
    username: str


class AccountOut(BaseModel):
    id: int
    platform: str
    platform_name: str
    nickname: Optional[str]
    username: str
    status: str
    last_login: Optional[datetime.datetime]
    created_at: datetime.datetime

    model_config = {"from_attributes": True}


@router.get("", response_model=list[AccountOut])
async def list_accounts(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Account).order_by(Account.created_at.desc()))
    accounts = result.scalars().all()
    return [
        AccountOut(
            **{k: v for k, v in account.__dict__.items() if k != "_sa_instance_state"},
            platform_name=PLATFORM_NAMES.get(account.platform, account.platform),
        )
        for account in accounts
    ]


@router.post("", response_model=AccountOut)
async def create_account(data: AccountCreate, db: AsyncSession = Depends(get_db)):
    if data.platform not in PLATFORMS:
        raise HTTPException(400, f"不支持的平台: {data.platform}")
    account = Account(
        platform=data.platform,
        nickname=data.nickname,
        username=data.username,
        status="active",
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return AccountOut(
        **{k: v for k, v in account.__dict__.items() if k != "_sa_instance_state"},
        platform_name=PLATFORM_NAMES.get(account.platform, account.platform),
    )


@router.delete("/{account_id}")
async def delete_account(account_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Account).where(Account.id == account_id))
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(404, "账号不存在")
    await db.delete(account)
    await db.commit()
    return {"ok": True}


@router.get("/platforms")
async def list_platforms():
    return [{"value": k, "label": v} for k, v in PLATFORM_NAMES.items()]
