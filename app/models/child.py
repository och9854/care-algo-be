from sqlmodel import SQLModel, Field
from datetime import datetime
from uuid import UUID, uuid4
from typing import Optional


class Child(SQLModel, table=True):
    __tablename__ = "children"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    parent_id: UUID = Field(foreign_key="users.id", index=True)
    name: str
    invite_token: str = Field(default_factory=lambda: uuid4().hex, unique=True)
    invite_accepted: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class YoutubeConnection(SQLModel, table=True):
    __tablename__ = "youtube_connections"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", unique=True, index=True)
    google_email: str
    access_token: str
    refresh_token: str
    token_expiry: datetime
    last_synced_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ChildGuardian(SQLModel, table=True):
    __tablename__ = "child_guardians"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", index=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    granted_by_user_id: UUID = Field(foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class GuardianInvite(SQLModel, table=True):
    __tablename__ = "guardian_invites"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    child_id: UUID = Field(foreign_key="children.id", index=True)
    invited_by_user_id: UUID = Field(foreign_key="users.id", index=True)
    email: str = Field(index=True)
    token: str = Field(default_factory=lambda: uuid4().hex, unique=True, index=True)
    accepted: bool = Field(default=False, index=True)
    accepted_by_user_id: Optional[UUID] = Field(default=None, foreign_key="users.id")
    accepted_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
