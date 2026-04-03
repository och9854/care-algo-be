from pydantic import BaseModel
from uuid import UUID
from datetime import datetime
from typing import Optional


class ChildCreate(BaseModel):
    name: str


class ChildRead(BaseModel):
    id: UUID
    parent_id: UUID
    name: str
    invite_token: str
    invite_accepted: bool
    access_role: str = "parent"
    created_at: datetime

    model_config = {"from_attributes": True}


class InviteAccept(BaseModel):
    token: str
