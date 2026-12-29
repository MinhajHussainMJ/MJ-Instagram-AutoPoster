import io
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from PIL import Image

from app.domain import parse_captions, prepare_jpeg, retry_delay_seconds, token_needs_refresh, validate_queue_order
from app.instagram import InstagramAccount, InstagramError, MetaGraphClient


class DomainTests(unittest.TestCase):
    def test_multiple_images_convert_to_jpeg(self):
        sources = []
        for color in ("red", "blue", "green"):
            output = io.BytesIO()
            Image.new("RGB", (12, 12), color).save(output, format="PNG")
            sources.append(output.getvalue())
        converted = [prepare_jpeg(image, 1024 * 1024) for image in sources]
        self.assertEqual(len(converted), 3)
        for image_data in converted:
            with Image.open(io.BytesIO(image_data)) as image:
                self.assertEqual(image.format, "JPEG")

    def test_caption_values_are_kept_one_per_image(self):
        self.assertEqual(parse_captions('["first caption", "", "third"]', 3), ["first caption", "", "third"])
        with self.assertRaises(ValueError):
            parse_captions('["only one"]', 2)

    def test_queue_order_requires_exactly_once_members(self):
        self.assertTrue(validate_queue_order(["a", "b", "c"], ["c", "a", "b"]))
        self.assertFalse(validate_queue_order(["a", "b"], ["a", "a"]))
        self.assertFalse(validate_queue_order(["a", "b"], ["a"]))

    def test_retry_backoff_is_exponential_and_bounded(self):
        self.assertEqual(retry_delay_seconds(1), 300)
        self.assertEqual(retry_delay_seconds(3), 1200)
        self.assertEqual(retry_delay_seconds(9), 21600)

    def test_token_refresh_window(self):
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        self.assertTrue(token_needs_refresh(now + timedelta(days=2), now))
        self.assertFalse(token_needs_refresh(now + timedelta(days=20), now))
        self.assertFalse(token_needs_refresh(None, now))

    def test_atomic_claim_migration_prevents_duplicate_claims(self):
        migration = Path(__file__).parents[1] / "migrations/0001_initial.sql"
        sql = migration.read_text(encoding="utf-8").lower()
        claim = (Path(__file__).parents[1] / "app/main.py").read_text(encoding="utf-8").lower()
        self.assertIn("begin immediate", claim)
        self.assertIn("set status = 'publishing'", claim)
        self.assertIn("instagram_media_id varchar(64) unique", sql)


class MetaPublishingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.graph = MetaGraphClient("app", "secret")
        self.account = InstagramAccount("ig-user", "business", "page", "page-token", None)

    async def test_successful_publish_verifies_and_returns_media_id(self):
        self.graph._request = AsyncMock(side_effect=[
            {"id": "container"},
            {"status_code": "FINISHED"},
            {"id": "media-123"},
            {"id": "media-123", "permalink": "https://instagram.com/p/example", "timestamp": "2026-12-29T03:00:00+0000"},
        ])
        result = await self.graph.publish(self.account, "https://storage/image.jpg", "caption")
        self.assertEqual(result["media_id"], "media-123")
        self.assertEqual(self.graph._request.await_count, 4)

    async def test_container_failure_stops_before_publish(self):
        self.graph._request = AsyncMock(side_effect=[{"id": "container"}, {"status_code": "ERROR", "status": "Image rejected"}])
        with self.assertRaises(InstagramError) as raised:
            await self.graph.publish(self.account, "https://storage/image.jpg", "caption")
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(self.graph._request.await_count, 2)

    async def test_publish_timeout_is_marked_ambiguous(self):
        self.graph._request = AsyncMock(side_effect=[
            {"id": "container"},
            {"status_code": "FINISHED"},
            InstagramError("request timed out", retryable=True),
        ])
        with self.assertRaises(InstagramError) as raised:
            await self.graph.publish(self.account, "https://storage/image.jpg", "caption")
        self.assertTrue(raised.exception.ambiguous)


if __name__ == "__main__":
    unittest.main()