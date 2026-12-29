from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo


PAKISTAN_TZ = ZoneInfo("Asia/Karachi")


class PostStatus(StrEnum):
    PENDING = "pending"
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"


@dataclass(frozen=True)
class QueuePost:
    id: str
    scheduled_at: datetime
    status: PostStatus


def remaining_posts(total_posts: int, published_posts: int) -> int:
    if total_posts < 0 or published_posts < 0:
        raise ValueError("Post counts cannot be negative")
    return max(0, total_posts - published_posts)


def next_scheduled_at(
    first_date: date,
    publishing_time: time,
    posts_published: int,
    interval_days: int = 1,
    end_date: date | None = None,
) -> datetime | None:
    if posts_published < 0:
        raise ValueError("posts_published cannot be negative")
    if interval_days < 1:
        raise ValueError("interval_days must be at least 1")

    next_date = first_date + timedelta(days=posts_published * interval_days)
    if end_date is not None and next_date > end_date:
        return None
    return datetime.combine(next_date, publishing_time, PAKISTAN_TZ)


def scheduled_at_utc(local_scheduled_at: datetime) -> datetime:
    if local_scheduled_at.tzinfo is None:
        raise ValueError("Scheduled datetime must include a timezone")
    return local_scheduled_at.astimezone(timezone.utc)


def select_next_post(
    posts: list[QueuePost],
    now: datetime,
    total_posts: int,
    published_posts: int,
) -> QueuePost | None:
    if now.tzinfo is None:
        raise ValueError("now must include a timezone")
    if remaining_posts(total_posts, published_posts) == 0:
        return None

    eligible = (
        post
        for post in posts
        if post.status in (PostStatus.PENDING, PostStatus.SCHEDULED)
        and post.scheduled_at <= now
    )
    return min(eligible, key=lambda post: (post.scheduled_at, post.id), default=None)