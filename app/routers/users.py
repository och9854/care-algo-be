from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select
from app.core.auth import get_current_clerk_id
from app.core.database import get_session
from app.models.user import User
from app.schemas.user import UserUpsert, UserRead

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRead)
async def get_me(
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found. Call POST /users/me first.")
    return user


@router.post("/me", response_model=UserRead)
async def upsert_me(
    body: UserUpsert,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    """FE calls this on first login to register/sync user profile."""
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if user:
        user.email = body.email
        user.name = body.name
    else:
        user = User(clerk_id=clerk_id, email=body.email, name=body.name)
        session.add(user)
    session.commit()
    session.refresh(user)
    return user
