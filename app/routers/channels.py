from datetime import datetime, timedelta
import json
import logging
import time
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.auth import get_current_clerk_id
from app.core.config import settings
from app.core.database import get_session
from app.models.activity import ActivityEvent, ActivityType, CurrentSubscriptionSnapshot
from app.models.channel import Channel, ChannelStatus, ChildChannel
from app.models.child import Child, ChildGuardian, YoutubeConnection
from app.models.user import User
from app.services.youtube_activity import (
    compute_subscription_delta,
    infer_channel_category,
    map_youtube_activity,
    parse_rfc3339_to_utc_naive,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/children", tags=["channels"])

YOUTUBE_SUBSCRIPTIONS_URL = "https://www.googleapis.com/youtube/v3/subscriptions"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_ACTIVITIES_URL = "https://www.googleapis.com/youtube/v3/activities"
YOUTUBE_PLAYLISTS_URL = "https://www.googleapis.com/youtube/v3/playlists"
YOUTUBE_SUBSCRIPTIONS_DELETE_URL = "https://www.googleapis.com/youtube/v3/subscriptions"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
CHANNEL_SYNC_TTL_SECONDS = 300
CHANNEL_META_TTL_HOURS = 24


async def _get_valid_token(conn: YoutubeConnection, session: Session) -> str:
    """토큰 만료 5분 전이면 refresh."""
    if conn.token_expiry > datetime.utcnow() + timedelta(minutes=5):
        return conn.access_token

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "refresh_token": conn.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        data = resp.json()

    conn.access_token = data["access_token"]
    conn.token_expiry = datetime.utcnow() + timedelta(seconds=data.get("expires_in", 3600))
    session.commit()
    return conn.access_token


def _get_child_for_actor(child_id: str, user: User, session: Session) -> Child:
    child_uuid = UUID(child_id)
    child = session.exec(select(Child).where(Child.id == child_uuid)).first()
    if not child:
        raise HTTPException(status_code=404, detail="Child not found")
    if child.parent_id != user.id:
        relation = session.exec(
            select(ChildGuardian).where(
                ChildGuardian.child_id == child.id,
                ChildGuardian.user_id == user.id,
            )
        ).first()
        if not relation:
            raise HTTPException(status_code=404, detail="Child not found")
    return child


async def _fetch_subscription_items(
    access_token: str, max_channels: int
) -> tuple[list[dict], bool]:
    items: list[dict] = []
    page_token = None
    page_count = 0
    truncated = False
    t0 = time.perf_counter()

    async with httpx.AsyncClient() as client:
        while True:
            params: dict = {"part": "snippet", "mine": "true", "maxResults": 50}
            if page_token:
                params["pageToken"] = page_token

            t_page = time.perf_counter()
            resp = await client.get(
                YOUTUBE_SUBSCRIPTIONS_URL,
                params=params,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            page_count += 1
            logger.info(
                f"[channels] page {page_count} took {time.perf_counter() - t_page:.2f}s ({len(resp.content)} bytes)"
            )

            if resp.status_code == 401:
                raise HTTPException(status_code=401, detail="YouTube 토큰이 만료되었습니다")
            resp.raise_for_status()
            data = resp.json()
            items.extend(data.get("items", []))
            if len(items) >= max_channels:
                items = items[:max_channels]
                truncated = True
                break
            page_token = data.get("nextPageToken")
            if not page_token:
                break

    logger.info(
        f"[channels] YouTube API total: {time.perf_counter() - t0:.2f}s, {len(items)} channels, {page_count} pages"
    )
    return items, truncated


async def _find_subscription_id_for_channel(
    access_token: str, youtube_channel_id: str
) -> str | None:
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            YOUTUBE_SUBSCRIPTIONS_URL,
            params={
                "part": "id,snippet",
                "mine": "true",
                "forChannelId": youtube_channel_id,
                "maxResults": 1,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if resp.status_code != 200:
            return None
        items = resp.json().get("items", [])
        if not items:
            return None
        return items[0].get("id")


def _chunked(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


async def _fetch_channels_metadata(
    access_token: str, youtube_channel_ids: list[str]
) -> dict[str, dict]:
    if not youtube_channel_ids:
        return {}

    result: dict[str, dict] = {}
    async with httpx.AsyncClient() as client:
        for chunk in _chunked(youtube_channel_ids, 50):
            resp = await client.get(
                YOUTUBE_CHANNELS_URL,
                params={
                    "part": "snippet,statistics,status",
                    "id": ",".join(chunk),
                    "maxResults": 50,
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if resp.status_code == 401:
                raise HTTPException(status_code=401, detail="YouTube 토큰이 만료되었습니다")
            if resp.status_code != 200:
                continue
            for item in resp.json().get("items", []):
                snippet = item.get("snippet", {})
                statistics = item.get("statistics", {})
                status = item.get("status", {})
                yt_id = item.get("id")
                if not yt_id:
                    continue
                result[yt_id] = {
                    "view_count": int(statistics.get("viewCount", 0))
                    if str(statistics.get("viewCount", "")).isdigit()
                    else None,
                    "country": snippet.get("country"),
                    "kids": status.get("madeForKids"),
                }
    return result


async def _hydrate_channel_metadata_if_needed(
    *,
    session: Session,
    access_token: str,
    channels: list[Channel],
):
    now = datetime.utcnow()
    stale_cutoff = now - timedelta(hours=CHANNEL_META_TTL_HOURS)
    targets = [
        ch
        for ch in channels
        if ch.meta_fetched_at is None or ch.meta_fetched_at < stale_cutoff
    ]
    if not targets:
        return

    meta_by_id = await _fetch_channels_metadata(
        access_token, [ch.youtube_channel_id for ch in targets]
    )
    changed = False
    for channel in targets:
        meta = meta_by_id.get(channel.youtube_channel_id)
        if not meta:
            continue
        channel.view_count = meta.get("view_count")
        channel.country = meta.get("country")
        channel.kids = meta.get("kids")
        channel.meta_fetched_at = now
        changed = True

    if changed:
        session.commit()


def _record_subscription_delta_events(
    *,
    session: Session,
    child: Child,
    added_ids: set[str],
    removed_ids: set[str],
    channel_by_youtube_id: dict[str, Channel],
):
    now = datetime.utcnow()

    for yt_id in added_ids:
        channel = channel_by_youtube_id.get(yt_id)
        session.add(
            ActivityEvent(
                child_id=child.id,
                event_type=ActivityType.subscription_added,
                source="local_sync",
                channel_id=channel.id if channel else None,
                youtube_channel_id=yt_id,
                channel_title=channel.title if channel else None,
                occurred_at=now,
            )
        )

    for yt_id in removed_ids:
        channel = channel_by_youtube_id.get(yt_id)
        if not channel:
            channel = session.exec(
                select(Channel).where(Channel.youtube_channel_id == yt_id)
            ).first()
        session.add(
            ActivityEvent(
                child_id=child.id,
                event_type=ActivityType.subscription_removed,
                source="local_sync",
                channel_id=channel.id if channel else None,
                youtube_channel_id=yt_id,
                channel_title=channel.title if channel else None,
                occurred_at=now,
            )
        )


def _load_channels_from_db(session: Session, child: Child, limit: int) -> list[dict]:
    rows = session.exec(
        select(CurrentSubscriptionSnapshot, ChildChannel, Channel)
        .join(
            ChildChannel,
            (CurrentSubscriptionSnapshot.child_id == ChildChannel.child_id)
            & (CurrentSubscriptionSnapshot.channel_id == ChildChannel.channel_id),
        )
        .join(Channel, CurrentSubscriptionSnapshot.channel_id == Channel.id)
        .where(CurrentSubscriptionSnapshot.child_id == child.id)
        .order_by(
            ChildChannel.subscribed_at.desc(),
            ChildChannel.created_at.desc(),
            CurrentSubscriptionSnapshot.captured_at.desc(),
        )
        .limit(limit)
    ).all()
    return [
        {
            "id": str(channel.id),
            "youtube_channel_id": channel.youtube_channel_id,
            "title": channel.title,
            "thumbnail_url": channel.thumbnail_url,
            "status": child_channel.status,
            "subscribed_at": (
                child_channel.subscribed_at.isoformat() + "Z"
                if child_channel.subscribed_at
                else None
            ),
            "channel_url": f"https://www.youtube.com/channel/{channel.youtube_channel_id}",
            "description": channel.description or "",
            "category": infer_channel_category(channel.title, channel.description),
        }
        for _, child_channel, channel in rows
    ]


@router.get("/{child_id}/channels")
async def list_channels(
    child_id: str,
    max_channels: int = Query(default=300, ge=1, le=300),
    force_sync: bool = Query(default=False),
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    """자녀의 YouTube 구독 채널 목록 — YouTube API 동기화 후 반환."""
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)

    conn = session.exec(
        select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="YouTube 계정이 연결되지 않았습니다")

    if not force_sync and conn.last_synced_at is not None:
        age = (datetime.utcnow() - conn.last_synced_at).total_seconds()
        if age < CHANNEL_SYNC_TTL_SECONDS:
            return _load_channels_from_db(session, child, max_channels)

    access_token = await _get_valid_token(conn, session)
    items, truncated = await _fetch_subscription_items(
        access_token, max_channels=max_channels
    )

    previous_snapshot_rows = session.exec(
        select(CurrentSubscriptionSnapshot).where(
            CurrentSubscriptionSnapshot.child_id == child.id
        )
    ).all()
    previous_ids = {row.youtube_channel_id for row in previous_snapshot_rows}

    current_ids: set[str] = set()
    current_order: list[str] = []
    snippet_by_youtube_id: dict[str, dict] = {}
    subscription_id_by_youtube_id: dict[str, str] = {}
    for item in items:
        snippet = item["snippet"]
        yt_id = snippet["resourceId"]["channelId"]
        if yt_id not in current_ids:
            current_order.append(yt_id)
            current_ids.add(yt_id)
        snippet_by_youtube_id[yt_id] = snippet
        raw_subscription_id = item.get("id")
        if raw_subscription_id:
            subscription_id_by_youtube_id[yt_id] = raw_subscription_id

    existing_channels = []
    if current_ids:
        existing_channels = session.exec(
            select(Channel).where(Channel.youtube_channel_id.in_(list(current_ids)))
        ).all()

    channel_by_youtube_id: dict[str, Channel] = {
        ch.youtube_channel_id: ch for ch in existing_channels
    }
    new_channel_ids: list[str] = []
    now = datetime.utcnow()
    for yt_id in current_order:
        snippet = snippet_by_youtube_id[yt_id]
        channel = channel_by_youtube_id.get(yt_id)
        if not channel:
            channel = Channel(
                youtube_channel_id=yt_id,
                title=snippet["title"],
                thumbnail_url=snippet.get("thumbnails", {}).get("default", {}).get("url"),
                description=snippet.get("description", ""),
            )
            session.add(channel)
            new_channel_ids.append(yt_id)
        else:
            channel.title = snippet["title"]
            channel.thumbnail_url = snippet.get("thumbnails", {}).get("default", {}).get("url")
            channel.description = snippet.get("description", "")
            channel.updated_at = now

        channel_by_youtube_id[yt_id] = channel

    if new_channel_ids:
        session.flush()

    channel_ids = [ch.id for ch in channel_by_youtube_id.values()]
    existing_child_channels = []
    if channel_ids:
        existing_child_channels = session.exec(
            select(ChildChannel).where(
                ChildChannel.child_id == child.id,
                ChildChannel.channel_id.in_(channel_ids),
            )
        ).all()
    child_channel_by_channel_id = {
        cc.channel_id: cc for cc in existing_child_channels
    }

    result = []
    for yt_id in current_order:
        snippet = snippet_by_youtube_id[yt_id]
        youtube_subscription_id = subscription_id_by_youtube_id.get(yt_id)
        channel = channel_by_youtube_id[yt_id]
        child_channel = child_channel_by_channel_id.get(channel.id)
        if not child_channel:
            raw_date = snippet.get("publishedAt", "")
            subscribed_at = parse_rfc3339_to_utc_naive(raw_date)
            child_channel = ChildChannel(
                child_id=child.id,
                channel_id=channel.id,
                youtube_subscription_id=youtube_subscription_id,
                subscribed_at=subscribed_at,
            )
            session.add(child_channel)
            child_channel_by_channel_id[channel.id] = child_channel
        elif youtube_subscription_id:
            child_channel.youtube_subscription_id = youtube_subscription_id

        result.append(
            {
                "id": str(channel.id),
                "youtube_channel_id": channel.youtube_channel_id,
                "title": channel.title,
                "thumbnail_url": channel.thumbnail_url,
                "status": child_channel.status,
                "subscribed_at": (
                    child_channel.subscribed_at.isoformat() + "Z"
                    if child_channel.subscribed_at
                    else None
                ),
                "channel_url": f"https://www.youtube.com/channel/{channel.youtube_channel_id}",
                "description": channel.description or "",
                "category": infer_channel_category(channel.title, channel.description),
            }
        )

    result.sort(
        key=lambda x: x["subscribed_at"] or "",
        reverse=True,
    )

    is_baseline = conn.last_synced_at is None or len(previous_ids) == 0
    if truncated or is_baseline:
        # Partial dataset(상위 N개)만 본 경우에는 delta 추론 정확성이 깨지므로 이벤트 생성 생략.
        added_ids, removed_ids = set(), set()
    else:
        added_ids, removed_ids = compute_subscription_delta(previous_ids, current_ids)

    if removed_ids:
        removed_channels = session.exec(
            select(Channel).where(Channel.youtube_channel_id.in_(list(removed_ids)))
        ).all()
        for ch in removed_channels:
            channel_by_youtube_id[ch.youtube_channel_id] = ch

    # baseline/partial에서는 이벤트를 만들지 않는다.
    if conn.last_synced_at is not None and (added_ids or removed_ids):
        _record_subscription_delta_events(
            session=session,
            child=child,
            added_ids=added_ids,
            removed_ids=removed_ids,
            channel_by_youtube_id=channel_by_youtube_id,
        )

    session.exec(
        delete(CurrentSubscriptionSnapshot).where(
            CurrentSubscriptionSnapshot.child_id == child.id
        )
    )
    for yt_id in current_ids:
        channel = channel_by_youtube_id[yt_id]
        session.add(
            CurrentSubscriptionSnapshot(
                child_id=child.id,
                channel_id=channel.id,
                youtube_channel_id=yt_id,
            )
        )

    conn.last_synced_at = datetime.utcnow()
    session.commit()
    return result


class StatusUpdate(BaseModel):
    status: ChannelStatus


class BulkStatusUpdate(BaseModel):
    channel_ids: list[str]
    status: ChannelStatus


class PolicyChannelRead(BaseModel):
    id: str
    youtube_channel_id: str
    title: str
    thumbnail_url: str | None = None
    status: ChannelStatus
    subscribed_at: str | None = None
    channel_url: str
    description: str
    category: str
    current_subscribed: bool


class FullChannelRead(BaseModel):
    id: str
    youtube_channel_id: str
    title: str
    thumbnail_url: str | None = None
    status: ChannelStatus
    subscribed_at: str | None = None
    created_at: str
    channel_url: str
    description: str
    category: str
    current_subscribed: bool
    views: int | None = None
    country: str | None = None
    kids: bool | None = None


@router.get("/{child_id}/all-channels", response_model=list[FullChannelRead])
async def list_all_channels(
    child_id: str,
    status: ChannelStatus | None = Query(default=None),
    q: str | None = Query(default=None),
    only_current: bool = Query(default=False),
    include_meta: bool = Query(default=False),
    limit: int = Query(default=500, ge=1, le=2000),
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)

    stmt = (
        select(ChildChannel, Channel, CurrentSubscriptionSnapshot)
        .join(Channel, ChildChannel.channel_id == Channel.id)
        .outerjoin(
            CurrentSubscriptionSnapshot,
            (CurrentSubscriptionSnapshot.child_id == child.id)
            & (CurrentSubscriptionSnapshot.channel_id == ChildChannel.channel_id),
        )
        .where(ChildChannel.child_id == child.id)
    )
    if status is not None:
        stmt = stmt.where(ChildChannel.status == status)
    if q:
        q_like = f"%{q.strip()}%"
        stmt = stmt.where((Channel.title.ilike(q_like)) | (Channel.description.ilike(q_like)))
    if only_current:
        stmt = stmt.where(CurrentSubscriptionSnapshot.id.is_not(None))

    rows = session.exec(
        stmt.order_by(ChildChannel.subscribed_at.desc(), ChildChannel.created_at.desc()).limit(limit)
    ).all()
    if include_meta and rows:
        conn = session.exec(
            select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
        ).first()
        if conn:
            access_token = await _get_valid_token(conn, session)
            await _hydrate_channel_metadata_if_needed(
                session=session,
                access_token=access_token,
                channels=[channel for _, channel, _ in rows],
            )
            rows = session.exec(
                stmt.order_by(ChildChannel.subscribed_at.desc(), ChildChannel.created_at.desc()).limit(limit)
            ).all()

    result: list[FullChannelRead] = []
    for child_channel, channel, snapshot in rows:
        result.append(
            FullChannelRead(
                id=str(channel.id),
                youtube_channel_id=channel.youtube_channel_id,
                title=channel.title,
                thumbnail_url=channel.thumbnail_url,
                status=child_channel.status,
                subscribed_at=(
                    child_channel.subscribed_at.isoformat() + "Z"
                    if child_channel.subscribed_at
                    else None
                ),
                created_at=child_channel.created_at.isoformat() + "Z",
                channel_url=f"https://www.youtube.com/channel/{channel.youtube_channel_id}",
                description=channel.description or "",
                category=infer_channel_category(channel.title, channel.description),
                current_subscribed=snapshot is not None,
                views=channel.view_count,
                country=channel.country,
                kids=channel.kids,
            )
        )

    return result


@router.get("/{child_id}/policy-channels", response_model=list[PolicyChannelRead])
async def list_policy_channels(
    child_id: str,
    status: ChannelStatus = Query(...),
    limit: int = Query(default=300, ge=1, le=1000),
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)

    rows = session.exec(
        select(ChildChannel, Channel, CurrentSubscriptionSnapshot)
        .join(Channel, ChildChannel.channel_id == Channel.id)
        .outerjoin(
            CurrentSubscriptionSnapshot,
            (CurrentSubscriptionSnapshot.child_id == child.id)
            & (CurrentSubscriptionSnapshot.channel_id == ChildChannel.channel_id),
        )
        .where(
            ChildChannel.child_id == child.id,
            ChildChannel.status == status,
        )
        .order_by(ChildChannel.subscribed_at.desc(), ChildChannel.created_at.desc())
        .limit(limit)
    ).all()

    result: list[PolicyChannelRead] = []
    for child_channel, channel, snapshot in rows:
        result.append(
            PolicyChannelRead(
                id=str(channel.id),
                youtube_channel_id=channel.youtube_channel_id,
                title=channel.title,
                thumbnail_url=channel.thumbnail_url,
                status=child_channel.status,
                subscribed_at=(
                    child_channel.subscribed_at.isoformat() + "Z"
                    if child_channel.subscribed_at
                    else None
                ),
                channel_url=f"https://www.youtube.com/channel/{channel.youtube_channel_id}",
                description=channel.description or "",
                category=infer_channel_category(channel.title, channel.description),
                current_subscribed=snapshot is not None,
            )
        )

    return result


@router.post("/{child_id}/channels/{channel_id}/block-and-unsubscribe")
async def block_and_unsubscribe_channel(
    child_id: str,
    channel_id: str,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)
    conn = session.exec(
        select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="YouTube 계정이 연결되지 않았습니다")

    child_channel = session.exec(
        select(ChildChannel).where(
            ChildChannel.child_id == child.id,
            ChildChannel.channel_id == UUID(channel_id),
        )
    ).first()
    if not child_channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    channel = session.exec(
        select(Channel).where(Channel.id == UUID(channel_id))
    ).first()
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    access_token = await _get_valid_token(conn, session)
    subscription_id = child_channel.youtube_subscription_id
    if not subscription_id:
        subscription_id = await _find_subscription_id_for_channel(
            access_token, channel.youtube_channel_id
        )
        if subscription_id:
            child_channel.youtube_subscription_id = subscription_id
            session.flush()
    if not subscription_id:
        raise HTTPException(
            status_code=409,
            detail="현재 구독중인 채널을 찾을 수 없습니다. 이미 해지되었을 수 있습니다.",
        )

    async with httpx.AsyncClient() as client:
        resp = await client.delete(
            YOUTUBE_SUBSCRIPTIONS_DELETE_URL,
            params={"id": subscription_id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        if resp.status_code == 404:
            latest_subscription_id = await _find_subscription_id_for_channel(
                access_token, channel.youtube_channel_id
            )
            if latest_subscription_id:
                child_channel.youtube_subscription_id = latest_subscription_id
                session.flush()
                resp = await client.delete(
                    YOUTUBE_SUBSCRIPTIONS_DELETE_URL,
                    params={"id": latest_subscription_id},
                    headers={"Authorization": f"Bearer {access_token}"},
                )

    if resp.status_code in (200, 204, 404):
        child_channel.status = ChannelStatus.blocked
        child_channel.youtube_subscription_id = None
        session.exec(
            delete(CurrentSubscriptionSnapshot).where(
                CurrentSubscriptionSnapshot.child_id == child.id,
                CurrentSubscriptionSnapshot.channel_id == child_channel.channel_id,
            )
        )
        session.commit()
        return {
            "id": str(child_channel.channel_id),
            "status": child_channel.status,
            "unsubscribed": resp.status_code in (200, 204),
        }

    if resp.status_code in (401, 403):
        raise HTTPException(
            status_code=403,
            detail=(
                "구독 해지 권한이 없습니다. 자녀가 초대 링크를 다시 열어 "
                "YouTube 권한을 재연결해주세요."
            ),
        )

    raise HTTPException(status_code=502, detail="YouTube 구독 해지 중 오류가 발생했습니다")


@router.post("/{child_id}/channels/status/bulk")
async def bulk_update_channel_status(
    child_id: str,
    body: BulkStatusUpdate,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)
    if not body.channel_ids:
        return {"updated": 0}

    channel_uuid_ids = [UUID(cid) for cid in body.channel_ids]
    child_channels = session.exec(
        select(ChildChannel).where(
            ChildChannel.child_id == child.id,
            ChildChannel.channel_id.in_(channel_uuid_ids),
        )
    ).all()

    for child_channel in child_channels:
        child_channel.status = body.status

    session.commit()
    return {"updated": len(child_channels), "status": body.status}


class ActivityRead(BaseModel):
    id: str
    type: str
    source: str
    occurred_at: str
    channel_title: str | None = None
    item_title: str | None = None


class PlaylistRead(BaseModel):
    id: str
    youtube_playlist_id: str
    title: str
    description: str
    item_count: int
    privacy_status: str
    thumbnail_url: str | None = None
    playlist_url: str


def _serialize_activity(
    *,
    event_id: str,
    event_type: str,
    source: str,
    occurred_at: datetime,
    channel_title: str | None,
    item_title: str | None,
) -> ActivityRead:
    return ActivityRead(
        id=event_id,
        type=event_type,
        source=source,
        occurred_at=occurred_at.isoformat() + "Z",
        channel_title=channel_title,
        item_title=item_title,
    )


@router.get("/{child_id}/activities", response_model=list[ActivityRead])
async def list_activities(
    child_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    include_remote: bool = Query(default=True),
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)

    local_events = session.exec(
        select(ActivityEvent)
        .where(ActivityEvent.child_id == child.id)
        .order_by(ActivityEvent.occurred_at.desc())
        .limit(limit)
    ).all()

    merged: list[ActivityRead] = [
        _serialize_activity(
            event_id=str(ev.id),
            event_type=ev.event_type.value,
            source=ev.source,
            occurred_at=ev.occurred_at,
            channel_title=ev.channel_title,
            item_title=ev.item_title,
        )
        for ev in local_events
    ]

    if include_remote:
        conn = session.exec(
            select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
        ).first()
        if conn:
            access_token = await _get_valid_token(conn, session)
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    YOUTUBE_ACTIVITIES_URL,
                    params={
                        "part": "snippet,contentDetails",
                        "mine": "true",
                        "maxResults": min(limit, 50),
                    },
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if resp.status_code == 200:
                    for item in resp.json().get("items", []):
                        mapped = map_youtube_activity(item)
                        if not mapped:
                            continue
                        merged.append(
                            _serialize_activity(
                                event_id=mapped["id"],
                                event_type=mapped["type"],
                                source=mapped["source"],
                                occurred_at=mapped["occurred_at"],
                                channel_title=mapped.get("channel_title"),
                                item_title=mapped.get("item_title"),
                            )
                        )
                        existing = session.exec(
                            select(ActivityEvent).where(
                                ActivityEvent.child_id == child.id,
                                ActivityEvent.youtube_event_id == mapped["id"],
                            )
                        ).first()
                        if not existing:
                            session.add(
                                ActivityEvent(
                                    child_id=child.id,
                                    event_type=ActivityType(mapped["type"]),
                                    source="youtube_api",
                                    youtube_event_id=mapped["id"],
                                    channel_title=mapped.get("channel_title"),
                                    item_title=mapped.get("item_title"),
                                    occurred_at=mapped["occurred_at"],
                                    raw_payload=json.dumps(item, ensure_ascii=False),
                                )
                            )
                    session.commit()

    merged.sort(key=lambda x: x.occurred_at, reverse=True)
    return merged[:limit]


@router.get("/{child_id}/playlists", response_model=list[PlaylistRead])
async def list_playlists(
    child_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)
    conn = session.exec(
        select(YoutubeConnection).where(YoutubeConnection.child_id == child.id)
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="YouTube 계정이 연결되지 않았습니다")

    access_token = await _get_valid_token(conn, session)

    items: list[dict] = []
    page_token = None
    async with httpx.AsyncClient() as client:
        while True:
            resp = await client.get(
                YOUTUBE_PLAYLISTS_URL,
                params={
                    "part": "snippet,contentDetails,status",
                    "mine": "true",
                    "maxResults": 50,
                    **({"pageToken": page_token} if page_token else {}),
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if resp.status_code == 401:
                raise HTTPException(status_code=401, detail="YouTube 토큰이 만료되었습니다")
            resp.raise_for_status()
            data = resp.json()
            items.extend(data.get("items", []))
            if len(items) >= limit:
                items = items[:limit]
                break
            page_token = data.get("nextPageToken")
            if not page_token:
                break

    result: list[PlaylistRead] = []
    for item in items:
        snippet = item.get("snippet", {})
        content_details = item.get("contentDetails", {})
        status = item.get("status", {})
        playlist_id = item.get("id", "")
        thumb = (
            snippet.get("thumbnails", {}).get("medium", {}).get("url")
            or snippet.get("thumbnails", {}).get("default", {}).get("url")
        )
        result.append(
            PlaylistRead(
                id=playlist_id,
                youtube_playlist_id=playlist_id,
                title=snippet.get("title", "(제목 없음)"),
                description=snippet.get("description", ""),
                item_count=int(content_details.get("itemCount", 0)),
                privacy_status=status.get("privacyStatus", "unknown"),
                thumbnail_url=thumb,
                playlist_url=f"https://www.youtube.com/playlist?list={playlist_id}",
            )
        )
    return result


@router.patch("/{child_id}/channels/{channel_id}/status")
async def update_channel_status(
    child_id: str,
    channel_id: str,
    body: StatusUpdate,
    clerk_id: str = Depends(get_current_clerk_id),
    session: Session = Depends(get_session),
):
    """부모가 채널 상태 변경 (active / blocked / approved)."""
    user = session.exec(select(User).where(User.clerk_id == clerk_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    child = _get_child_for_actor(child_id, user, session)

    child_channel = session.exec(
        select(ChildChannel).where(
            ChildChannel.child_id == child.id,
            ChildChannel.channel_id == UUID(channel_id),
        )
    ).first()
    if not child_channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    child_channel.status = body.status
    session.commit()
    session.refresh(child_channel)
    return {"id": str(child_channel.channel_id), "status": child_channel.status}
