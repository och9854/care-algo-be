from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select
from urllib.parse import urlencode
from datetime import datetime, timedelta
import httpx

from app.core.config import settings
from app.core.database import get_session
from app.models.child import Child, YoutubeConnection

router = APIRouter(prefix="/auth", tags=["auth"])

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

YOUTUBE_SCOPES = " ".join([
    "openid",
    "email",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
])


@router.get("/youtube/connect")
async def youtube_connect(invite_token: str = Query(...)):
    """자녀가 초대 링크에서 YouTube OAuth 연결 시작."""
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": YOUTUBE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": invite_token,
    }
    return RedirectResponse(f"{GOOGLE_AUTH_URL}?{urlencode(params)}")


@router.get("/youtube/callback")
async def youtube_callback(
    code: str = Query(...),
    state: str = Query(...),  # invite_token
    session: Session = Depends(get_session),
):
    """Google OAuth 콜백 — 토큰 교환 후 YoutubeConnection 저장."""
    child = session.exec(
        select(Child).where(Child.invite_token == state)
    ).first()
    if not child:
        raise HTTPException(status_code=400, detail="Invalid state token")

    async with httpx.AsyncClient() as client:
        # 코드 → 토큰 교환
        token_resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": settings.GOOGLE_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )
        token_resp.raise_for_status()
        tokens = token_resp.json()

        # Google 이메일 조회
        userinfo_resp = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        userinfo_resp.raise_for_status()
        userinfo = userinfo_resp.json()

    expires_in = tokens.get("expires_in", 3600)
    token_expiry = datetime.utcnow() + timedelta(seconds=expires_in)

    existing = session.exec(
        select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
    ).first()

    if existing:
        existing.google_email = userinfo["email"]
        existing.access_token = tokens["access_token"]
        if tokens.get("refresh_token"):
            existing.refresh_token = tokens["refresh_token"]
        existing.token_expiry = token_expiry
    else:
        session.add(YoutubeConnection(
            child_id=child.id,
            google_email=userinfo["email"],
            access_token=tokens["access_token"],
            refresh_token=tokens.get("refresh_token", ""),
            token_expiry=token_expiry,
        ))

    child.invite_accepted = True
    session.commit()

    return RedirectResponse(f"{settings.FRONTEND_URL}/invite/success")
