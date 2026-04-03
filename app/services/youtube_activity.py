from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


LOCAL_SYNC_EVENT_TYPES = {"subscription_added", "subscription_removed"}
YOUTUBE_ACTIVITY_EVENT_TYPES = {"like", "comment"}

CHANNEL_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("교육", ("edu", "study", "영어", "수학", "과학", "교육", "코딩", "tutorial", "강의")),
    ("키즈", ("kids", "kid", "어린이", "유아", "동요", "장난감", "뽀로로")),
    ("게임", ("game", "gaming", "롤", "배그", "minecraft", "마크", "genshin")),
    ("경제/투자", ("주식", "투자", "경제", "finance", "stock", "etf", "coin", "코인")),
    ("뉴스/시사", ("news", "뉴스", "시사", "정치", "속보", "기자")),
    ("엔터테인먼트", ("예능", "entertainment", "music", "뮤직", "아이돌", "드라마", "쇼츠")),
    ("IT/테크", ("tech", "it", "개발", "프로그래밍", "ai", "클라우드", "데이터")),
    ("라이프", ("요리", "vlog", "브이로그", "헬스", "운동", "여행", "리뷰")),
]


def parse_rfc3339_to_utc_naive(value: str | None) -> datetime:
    if not value:
        return datetime.utcnow()
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def compute_subscription_delta(
    previous_ids: set[str], current_ids: set[str]
) -> tuple[set[str], set[str]]:
    added = current_ids - previous_ids
    removed = previous_ids - current_ids
    return added, removed


def map_youtube_activity(item: dict[str, Any]) -> dict[str, Any] | None:
    snippet = item.get("snippet", {})
    event_type = snippet.get("type")
    if event_type not in YOUTUBE_ACTIVITY_EVENT_TYPES:
        return None

    occurred_at = parse_rfc3339_to_utc_naive(snippet.get("publishedAt"))
    return {
        "id": f"yt:{item.get('id', '')}",
        "type": event_type,
        "source": "youtube_api",
        "occurred_at": occurred_at,
        "channel_title": snippet.get("channelTitle"),
        "item_title": snippet.get("title"),
    }


def infer_channel_category(title: str | None, description: str | None) -> str:
    haystack = f"{title or ''} {description or ''}".lower()
    if not haystack.strip():
        return "기타"

    for category, keywords in CHANNEL_CATEGORY_RULES:
        if any(keyword in haystack for keyword in keywords):
            return category

    return "기타"
