import io
import json
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault("JWT_SECRET", "local-test-jwt-secret")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.setdefault("OAUTH_STATE_SECRET", "local-test-oauth-secret")
os.environ.setdefault("CRON_SECRET", "local-test-cron-secret")
os.environ.setdefault("DATA_DIR", str(Path(tempfile.gettempdir()) / "mj-autoposter-api-tests"))
os.environ.setdefault("PUBLIC_API_URL", "http://localhost:8000")

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import main
from app.database import Base, InstagramAccount as InstagramAccountRow, Post, PublishingSettings, User, get_db
from app.instagram import InstagramError
from app.scheduling import PAKISTAN_TZ, PostStatus
from app.security import current_user, encrypt_token


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.media = self.root / "media"
        self.media.mkdir()
        self.db_engine = create_engine(
            f"sqlite:///{(self.root / 'test.db').as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        Base.metadata.create_all(self.db_engine)
        self.TestSession = sessionmaker(bind=self.db_engine, autoflush=False, expire_on_commit=False)
        with self.TestSession() as db:
            self.user = User(id="owner", email="owner@example.com", password_hash="unused")
            self.config = PublishingSettings(
                user_id=self.user.id,
                first_date=datetime.now(PAKISTAN_TZ).date() + timedelta(days=1),
            )
            db.add_all([self.user, self.config])
            db.commit()
        self.user = User(id="owner", email="owner@example.com", password_hash="unused")

        def override_db():
            with self.TestSession() as db:
                yield db

        main.app.dependency_overrides[get_db] = override_db
        main.app.dependency_overrides[current_user] = lambda: self.user
        self.engine_patch = patch.object(main, "engine", self.db_engine)
        self.session_patch = patch.object(main, "SessionLocal", self.TestSession)
        self.media_patch = patch.object(main, "media_path", self.media)
        self.engine_patch.start()
        self.session_patch.start()
        self.media_patch.start()
        self.client = TestClient(main.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        main.app.dependency_overrides.clear()
        self.media_patch.stop()
        self.session_patch.stop()
        self.engine_patch.stop()
        self.db_engine.dispose()
        self.temporary.cleanup()

    @staticmethod
    def image_bytes(color):
        output = io.BytesIO()
        Image.new("RGB", (12, 12), color).save(output, format="PNG")
        return output.getvalue()

    def test_multiple_uploads_keep_individual_captions_and_do_not_publish(self):
        files = [
            ("files", ("one.png", self.image_bytes("red"), "image/png")),
            ("files", ("two.png", self.image_bytes("blue"), "image/png")),
        ]
        response = self.client.post(
            "/api/posts/upload",
            data={"captions": json.dumps(["caption one", "caption two"])},
            files=files,
            headers={"Authorization": "Bearer local-test"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        self.assertEqual([row["caption"] for row in result], ["caption one", "caption two"])
        self.assertTrue(all(row["status"] == "pending" for row in result))
        self.assertTrue(all(Path(row["image_url"].split("/media/", 1)[1]).suffix == ".jpg" for row in result))
        with self.TestSession() as db:
            saved = db.scalars(select(Post).order_by(Post.queue_position)).all()
            self.assertEqual(len(saved), 2)
            self.assertTrue(all((self.media / row.storage_path).exists() for row in saved))

    def test_caption_edit_is_saved(self):
        post = self.add_post(status=PostStatus.SCHEDULED)
        response = self.client.patch(
            f"/api/posts/{post.id}",
            json={"caption": "edited caption"},
            headers={"Authorization": "Bearer local-test"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        with self.TestSession() as db:
            saved = db.get(Post, post.id)
            self.assertEqual(saved.caption, "edited caption")

    def test_localhost_alias_cors_preflight(self):
        response = self.client.options(
            "/api/auth/register",
            headers={
                "Origin": "http://127.0.0.1:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://127.0.0.1:3000")

    def test_queue_reorder_updates_persisted_positions(self):
        first = self.add_post(status=PostStatus.SCHEDULED, position=1)
        second = self.add_post(status=PostStatus.SCHEDULED, position=2)
        response = self.client.put(
            "/api/posts/order",
            json={"post_ids": [second.id, first.id]},
            headers={"Authorization": "Bearer local-test"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        with self.TestSession() as db:
            self.assertEqual(db.get(Post, second.id).queue_position, 1)
            self.assertEqual(db.get(Post, first.id).queue_position, 2)

    def test_database_claim_is_atomic_and_does_not_claim_same_post_twice(self):
        self.add_due_schedule(total_posts=1)
        post = self.add_post(status=PostStatus.SCHEDULED, scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        first_claim = main._claim_next_post(datetime.now(timezone.utc))
        second_claim = main._claim_next_post(datetime.now(timezone.utc))
        self.assertEqual(first_claim["id"], post.id)
        self.assertIsNone(second_claim)
        with self.TestSession() as db:
            self.assertEqual(db.get(Post, post.id).status, PostStatus.PUBLISHING)

    def test_empty_queue_claims_nothing(self):
        self.add_due_schedule(total_posts=1)
        self.assertIsNone(main._claim_next_post(datetime.now(timezone.utc)))
        with self.TestSession() as db:
            self.assertFalse(db.get(PublishingSettings, "owner").enabled)

    def test_successful_publishing_saves_media_id_and_stops_at_limit(self):
        self.add_due_schedule(total_posts=1)
        post = self.add_post(status=PostStatus.SCHEDULED, scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        graph = type("FakeGraph", (), {"publish": AsyncMock(return_value={"media_id": "ig-media-1"})})()
        with patch.object(main, "_graph_client", return_value=graph), patch.object(main.settings, "instagram_test_mode", False):
            response = self.client.post("/internal/cron/publish", headers={"X-Cron-Secret": "local-test-cron-secret"})
        self.assertEqual(response.status_code, 200, response.text)
        with self.TestSession() as db:
            saved = db.get(Post, post.id)
            config = db.get(PublishingSettings, "owner")
            self.assertEqual(saved.status, PostStatus.PUBLISHED, saved.error_details)
            self.assertEqual(saved.instagram_media_id, "ig-media-1")
            self.assertEqual(config.published_count, 1)
            self.assertFalse(config.enabled)

    def test_temporary_publish_failure_is_retryable_and_manual_retry_works(self):
        self.add_due_schedule(total_posts=2)
        post = self.add_post(status=PostStatus.SCHEDULED, scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        graph = type("FakeGraph", (), {"publish": AsyncMock(side_effect=InstagramError("temporary", retryable=True))})()
        with patch.object(main, "_graph_client", return_value=graph), patch.object(main.settings, "instagram_test_mode", False):
            response = self.client.post("/internal/cron/publish", headers={"X-Cron-Secret": "local-test-cron-secret"})
        self.assertEqual(response.json()["result"], "failed")
        with self.TestSession() as db:
            failed = db.get(Post, post.id)
            self.assertEqual(failed.status, PostStatus.FAILED)
            self.assertFalse(failed.retry_blocked, failed.error_details)
            self.assertIsNotNone(failed.next_retry_at)
        retry = self.client.post(
            f"/api/posts/{post.id}/retry",
            headers={"Authorization": "Bearer local-test"},
        )
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["status"], PostStatus.SCHEDULED)

    def test_permanent_meta_failure_stops_automatic_retry_but_allows_manual_retry(self):
        self.add_due_schedule(total_posts=2)
        post = self.add_post(status=PostStatus.SCHEDULED, scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        graph = type("FakeGraph", (), {"publish": AsyncMock(side_effect=InstagramError("permission denied"))})()
        with patch.object(main, "_graph_client", return_value=graph), patch.object(main.settings, "instagram_test_mode", False):
            response = self.client.post("/internal/cron/publish", headers={"X-Cron-Secret": "local-test-cron-secret"})
        self.assertEqual(response.json()["result"], "failed")
        with self.TestSession() as db:
            failed = db.get(Post, post.id)
            self.assertFalse(failed.retry_blocked)
            self.assertIsNone(failed.next_retry_at)
        self.assertIsNone(main._claim_next_post(datetime.now(timezone.utc)))
        retry = self.client.post(f"/api/posts/{post.id}/retry", headers={"Authorization": "Bearer local-test"})
        self.assertEqual(retry.status_code, 200, retry.text)

    def test_dry_run_releases_claim_without_marking_published(self):
        self.add_due_schedule(total_posts=1)
        post = self.add_post(status=PostStatus.SCHEDULED, scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        with patch.object(main.settings, "instagram_test_mode", True):
            response = self.client.post("/internal/cron/publish", headers={"X-Cron-Secret": "local-test-cron-secret"})
        self.assertEqual(response.json()["result"], "dry_run")
        with self.TestSession() as db:
            self.assertEqual(db.get(Post, post.id).status, PostStatus.SCHEDULED)
            self.assertEqual(db.get(PublishingSettings, "owner").published_count, 0)

    def add_due_schedule(self, total_posts):
        now = datetime.now(timezone.utc)
        with self.TestSession() as db:
            config = db.get(PublishingSettings, "owner")
            config.enabled = True
            config.total_posts = total_posts
            config.first_date = datetime.now(PAKISTAN_TZ).date()
            config.next_run_at = now - timedelta(minutes=1)
            config.publishing_time = time(8, 0)
            db.add(InstagramAccountRow(
                user_id="owner",
                instagram_user_id="ig-user",
                username="test-business",
                page_id="page-id",
                encrypted_access_token=encrypt_token("page-token"),
                encrypted_user_access_token=encrypt_token("user-token"),
                token_expires_at=None,
            ))
            db.commit()

    def add_post(self, status, position=1, scheduled_at=None):
        row = Post(
            id=str(uuid4()),
            user_id="owner",
            storage_path=f"owner/{uuid4()}.jpg",
            image_url="https://storage.example/image.jpg",
            caption="caption",
            queue_position=position,
            scheduled_at=scheduled_at or datetime.now(timezone.utc) + timedelta(days=1),
            status=status,
        )
        with self.TestSession() as db:
            db.add(row)
            db.commit()
        return row


if __name__ == "__main__":
    unittest.main()
