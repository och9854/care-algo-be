import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.services.youtube_activity import (
    compute_subscription_delta,
    infer_channel_category,
    map_youtube_activity,
    parse_rfc3339_to_utc_naive,
)


def test_compute_subscription_delta():
    prev_ids = {"a", "b", "c"}
    current_ids = {"b", "c", "d"}

    added, removed = compute_subscription_delta(prev_ids, current_ids)

    assert added == {"d"}
    assert removed == {"a"}


def test_parse_rfc3339_to_utc_naive():
    dt = parse_rfc3339_to_utc_naive("2026-04-02T12:34:56Z")
    assert dt.tzinfo is None
    assert dt.year == 2026
    assert dt.minute == 34


def test_map_youtube_activity_like_event():
    item = {
        "id": "abc123",
        "snippet": {
            "type": "like",
            "publishedAt": "2026-04-02T12:34:56Z",
            "channelTitle": "Kid Account",
            "title": "Liked a video",
        },
    }

    mapped = map_youtube_activity(item)

    assert mapped is not None
    assert mapped["id"] == "yt:abc123"
    assert mapped["type"] == "like"
    assert mapped["channel_title"] == "Kid Account"


def test_map_youtube_activity_ignores_other_types():
    item = {
        "id": "xyz",
        "snippet": {
            "type": "upload",
            "publishedAt": "2026-04-02T12:34:56Z",
        },
    }

    mapped = map_youtube_activity(item)
    assert mapped is None


def test_infer_channel_category_education():
    category = infer_channel_category("영어 공부 채널", "오픽 강의 및 학습")
    assert category == "교육"


def test_infer_channel_category_fallback():
    category = infer_channel_category("Random Brand", "just a misc channel")
    assert category == "기타"
