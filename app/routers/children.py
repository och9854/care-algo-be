from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.auth import get_current_clerk_id
from app.core.database import get_session
from app.models.activity import ActivityEvent, CurrentSubscriptionSnapshot
from app.models.channel import ChildChannel
from app.models.child import Child, ChildGuardian, GuardianInvite
from app.models.user import User
from app.models.child import YoutubeConnection
from app.schemas.child import ChildCreate, ChildRead, InviteAccept

router = APIRouter(prefix="/children", tags=["children"])


class GuardianInviteCreate(BaseModel):
    email: str


class GuardianInviteRead(BaseModel):
    id: str
    email: str
    token: str
    accepted: bool
    created_at: datetime


class GuardianRead(BaseModel):
    user_id: str
    name: str
    email: str
    added_at: datetime


class GuardianInviteAccept(BaseModel):
    token: str
    email: str
    name: str


def _get_user(clerk_id: str, session: Session) -> User:
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not registered")
    return user


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Invalid email")
    return email


def _can_access_child(user: User, child_id: UUID, session: Session) -> bool:
    owned = session.exec(
        select(Child).where(Child.id == child_id, Child.parent_id == user.id)
    ).first()
    if owned:
        return True
    relation = session.exec(
        select(ChildGuardian).where(
            ChildGuardian.child_id == child_id,
            ChildGuardian.user_id == user.id,
        )
    ).first()
    return relation is not None


def _get_child_for_actor(child_id: str, user: User, session: Session) -> Child:
    child_uuid = UUID(child_id)
    if not _can_access_child(user, child_uuid, session):
        raise HTTPException(status_code=404, detail="Child not found")

    child = session.exec(select(Child).where(Child.id == child_uuid)).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")
    return child


@router.get("", response_model=list[ChildRead])
async def list_children(
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)

    owned = session.exec(select(Child).where(Child.parent_id == user.id)).all()
    guardian_links = session.exec(
        select(ChildGuardian).where(ChildGuardian.user_id == user.id)
    ).all()
    guardian_child_ids = [link.child_id for link in guardian_links]

    guarded: list[Child] = []
    if guardian_child_ids:
        guarded = session.exec(select(Child).where(Child.id.in_(guardian_child_ids))).all()

    by_id: dict[UUID, ChildRead] = {}
    for child in owned:
        by_id[child.id] = ChildRead(
            id=child.id,
            parent_id=child.parent_id,
            name=child.name,
            invite_token=child.invite_token,
            invite_accepted=child.invite_accepted,
            access_role="parent",
            created_at=child.created_at,
        )

    for child in guarded:
        if child.id in by_id:
            continue
        by_id[child.id] = ChildRead(
            id=child.id,
            parent_id=child.parent_id,
            name=child.name,
            invite_token=child.invite_token,
            invite_accepted=child.invite_accepted,
            access_role="guardian",
            created_at=child.created_at,
        )

    return list(by_id.values())


@router.post("", response_model=ChildRead, status_code=201)
async def create_child(
    body: ChildCreate,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = Child(parent_id=user.id, name=body.name)
    session.add(child)
    session.commit()
    session.refresh(child)
    return ChildRead(
        id=child.id,
        parent_id=child.parent_id,
        name=child.name,
        invite_token=child.invite_token,
        invite_accepted=child.invite_accepted,
        access_role="parent",
        created_at=child.created_at,
    )


@router.get("/{child_id}", response_model=ChildRead)
async def get_child(
    child_id: str,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = _get_child_for_actor(child_id, user, session)
    access_role = "parent" if child.parent_id == user.id else "guardian"
    return ChildRead(
        id=child.id,
        parent_id=child.parent_id,
        name=child.name,
        invite_token=child.invite_token,
        invite_accepted=child.invite_accepted,
        access_role=access_role,
        created_at=child.created_at,
    )


@router.delete("/{child_id}")
async def delete_child(
    child_id: str,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = session.exec(
        select(Child).where(Child.id == UUID(child_id), Child.parent_id == user.id)
    ).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")

    # Child-scoped rows cleanup
    session.exec(
        delete(ActivityEvent).where(ActivityEvent.child_id == child.id)
    )
    session.exec(
        delete(CurrentSubscriptionSnapshot).where(
            CurrentSubscriptionSnapshot.child_id == child.id
        )
    )
    session.exec(
        delete(ChildChannel).where(ChildChannel.child_id == child.id)
    )
    session.exec(
        delete(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
    )
    session.exec(
        delete(ChildGuardian).where(ChildGuardian.child_id == child.id)
    )
    session.exec(
        delete(GuardianInvite).where(GuardianInvite.child_id == child.id)
    )
    session.delete(child)
    session.commit()
    return {"deleted": True, "child_id": child_id}


@router.post("/{child_id}/guardian-invites", response_model=GuardianInviteRead, status_code=201)
async def create_guardian_invite(
    child_id: str,
    body: GuardianInviteCreate,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = session.exec(
        select(Child).where(Child.id == UUID(child_id), Child.parent_id == user.id)
    ).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")

    email = _normalize_email(body.email)
    invite = GuardianInvite(
        child_id=child.id,
        invited_by_user_id=user.id,
        email=email,
    )
    session.add(invite)
    session.commit()
    session.refresh(invite)
    return GuardianInviteRead(
        id=str(invite.id),
        email=invite.email,
        token=invite.token,
        accepted=invite.accepted,
        created_at=invite.created_at,
    )


@router.get("/{child_id}/guardian-invites", response_model=list[GuardianInviteRead])
async def list_guardian_invites(
    child_id: str,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = session.exec(
        select(Child).where(Child.id == UUID(child_id), Child.parent_id == user.id)
    ).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")

    invites = session.exec(
        select(GuardianInvite)
        .where(GuardianInvite.child_id == child.id)
        .order_by(GuardianInvite.created_at.desc())
    ).all()
    return [
        GuardianInviteRead(
            id=str(inv.id),
            email=inv.email,
            token=inv.token,
            accepted=inv.accepted,
            created_at=inv.created_at,
        )
        for inv in invites
    ]


@router.get("/{child_id}/guardians", response_model=list[GuardianRead])
async def list_guardians(
    child_id: str,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = _get_user(clerk_id, session)
    child = _get_child_for_actor(child_id, user, session)

    links = session.exec(select(ChildGuardian).where(ChildGuardian.child_id == child.id)).all()
    guardians: list[GuardianRead] = []
    for link in links:
        account = session.exec(select(User).where(User.id == link.user_id)).first()
        if not account:
            continue
        guardians.append(
            GuardianRead(
                user_id=str(account.id),
                name=account.name,
                email=account.email,
                added_at=link.created_at,
            )
        )
    return guardians


@router.post("/guardian-invites/accept", response_model=ChildRead)
async def accept_guardian_invite(
    body: GuardianInviteAccept,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    invite = session.exec(
        select(GuardianInvite).where(GuardianInvite.token == body.token)
    ).first()
    if not invite:
        raise HTTPException(status_code=404, detail="Invalid invite token")
    if invite.accepted:
        raise HTTPException(status_code=400, detail="Invite already accepted")
    email = _normalize_email(body.email)
    if invite.email.lower() != email:
        raise HTTPException(status_code=403, detail="Invite email mismatch")

    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        # 이메일로 기존 계정이 있으면 연결, 없으면 생성
        user = session.exec(select(User).where(User.email == email)).first()
        if user:
            user.clerk_id = clerk_id
            user.name = body.name
        else:
            user = User(clerk_id=clerk_id, email=email, name=body.name)
            session.add(user)
        session.flush()

    existing = session.exec(
        select(ChildGuardian).where(
            ChildGuardian.child_id == invite.child_id,
            ChildGuardian.user_id == user.id,
        )
    ).first()
    if not existing:
        session.add(
            ChildGuardian(
                child_id=invite.child_id,
                user_id=user.id,
                granted_by_user_id=invite.invited_by_user_id,
            )
        )

    invite.accepted = True
    invite.accepted_by_user_id = user.id
    invite.accepted_at = datetime.utcnow()

    child = session.exec(select(Child).where(Child.id == invite.child_id)).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")

    session.commit()
    return ChildRead(
        id=child.id,
        parent_id=child.parent_id,
        name=child.name,
        invite_token=child.invite_token,
        invite_accepted=child.invite_accepted,
        access_role="guardian",
        created_at=child.created_at,
    )


@router.post("/accept-invite", response_model=ChildRead)
async def accept_invite(
    body: InviteAccept,
    session: Session = Depends(get_session),
):
    """자녀가 초대 링크를 통해 본인 프로필을 활성화."""
    child = session.exec(select(Child).where(Child.invite_token == body.token)).first()
    if not child:
        raise HTTPException(status_code=404, detail="Invalid invite token")
    if child.invite_accepted:
        raise HTTPException(status_code=400, detail="Invite already accepted")
    child.invite_accepted = True
    session.commit()
    session.refresh(child)
    return ChildRead(
        id=child.id,
        parent_id=child.parent_id,
        name=child.name,
        invite_token=child.invite_token,
        invite_accepted=child.invite_accepted,
        access_role="parent",
        created_at=child.created_at,
    )
