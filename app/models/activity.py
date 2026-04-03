from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from sqlmodel import Field, SQLModel


class ActivityType(str, Enum):
    subscription_added = "subscription_added"
    subscription_removed = "subscription_removed"
    like = "like"
    comment = "comment"


class ActivityEvent(SQLModel, table=True):
    __tablename__ = "activity_events"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", index=True)
    event_type: ActivityType = Field(index=True)
    source: str = Field(default="local_sync", index=True)
    youtube_event_id: Optional[str] = Field(default=None, index=True)
    channel_id: Optional[UUID] = Field(default=None, foreign_key="channels.id")
    youtube_channel_id: Optional[str] = Field(default=None, index=True)
    channel_title: Optional[str] = None
    item_title: Optional[str] = None
    occurred_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    raw_payload: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class CurrentSubscriptionSnapshot(SQLModel, table=True):
    __tablename__ = "current_subscription_snapshots"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", index=True)
    channel_id: UUID = Field(foreign_key="channels.id", index=True)
    youtube_channel_id: str = Field(index=True)
    captured_at: datetime = Field(default_factory=datetime.utcnow)
