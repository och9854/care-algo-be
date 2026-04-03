from pydantic import BaseModel
from uuid import UUID
from datetime import datetime


class UserUpsert(BaseModel):
    email: str
    name: str


class UserRead(BaseModel):
    id: UUID
    clerk_id: str
    email: str
    name: str
    created_at: datetime

    model_config = {"from_attributes": True}
