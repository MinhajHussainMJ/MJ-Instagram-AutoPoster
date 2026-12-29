import unittest
from datetime import date, datetime, time, timezone

from app.scheduling import (
    PAKISTAN_TZ,
    PostStatus,
    QueuePost,
    next_scheduled_at,
    remaining_posts,
    scheduled_at_utc,
    select_next_post,
)


class SchedulingTests(unittest.TestCase):
    def test_default_karachi_time_converts_to_utc(self):
        local_time = next_scheduled_at(date(2026, 12, 30), time(8), 0)

        self.assertEqual(
            scheduled_at_utc(local_time),
            datetime(2026, 12, 30, 3, tzinfo=timezone.utc),
        )

    def test_custom_interval_and_end_date(self):
        second_post = next_scheduled_at(
            date(2026, 12, 30), time(9, 15), 1, interval_days=3
        )
        after_end = next_scheduled_at(
            date(2026, 12, 30), time(9, 15), 2,
            interval_days=3,
            end_date=date(2027, 1, 3),
        )

        self.assertEqual(second_post, datetime(2027, 1, 2, 9, 15, tzinfo=PAKISTAN_TZ))
        self.assertIsNone(after_end)

    def test_remaining_count_never_goes_below_zero(self):
        self.assertEqual(remaining_posts(20, 8), 12)
        self.assertEqual(remaining_posts(20, 25), 0)

    def test_queue_selects_earliest_eligible_and_respects_limit(self):
        now = datetime(2026, 12, 30, 3, tzinfo=timezone.utc)
        posts = [
            QueuePost("later", datetime(2026, 12, 30, 4, tzinfo=timezone.utc), PostStatus.SCHEDULED),
            QueuePost("published", datetime(2026, 12, 30, 1, tzinfo=timezone.utc), PostStatus.PUBLISHED),
            QueuePost("first", datetime(2026, 12, 30, 2, tzinfo=timezone.utc), PostStatus.PENDING),
        ]

        self.assertEqual(select_next_post(posts, now, 2, 1).id, "first")
        self.assertIsNone(select_next_post(posts, now, 2, 2))

    def test_naive_datetimes_are_rejected(self):
        with self.assertRaises(ValueError):
            scheduled_at_utc(datetime(2026, 12, 30, 8))


if __name__ == "__main__":
    unittest.main()