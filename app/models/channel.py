from sqlmodel import SQLModel, Field
from sqlalchemy import BigInteger, Column
from datetime import datetime
from uuid import UUID, uuid4
from typing import Optional
from enum import Enum


class ChannelStatus(str, Enum):
    active = "active"      # 모니터링 중 (기본값)
    blocked = "blocked"    # 부모가 차단
    approved = "approved"  # 부모가 승인 (안심 채널)


class Channel(SQLModel, table=True):
    """YouTube 채널 메타데이터 (공유 테이블)"""
    __tablename__ = "channels"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    youtube_channel_id: str = Field(unique=True, index=True)
    title: str
    thumbnail_url: Optional[str] = None
    description: Optional[str] = None
    view_count: Optional[int] = Field(
        default=None, sa_column=Column(BigInteger, nullable=True)
    )
    country: Optional[str] = None
    kids: Optional[bool] = None
    meta_fetched_at: Optional[datetime] = None
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ChildChannel(SQLModel, table=True):
    """자녀-채널 구독 관계 + 부모 결정"""
    __tablename__ = "child_channels"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", index=True)
    channel_id: UUID = Field(foreign_key="channels.id", index=True)
    youtube_subscription_id: Optional[str] = Field(default=None, index=True)
    status: ChannelStatus = Field(default=ChannelStatus.active)
    subscribed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
