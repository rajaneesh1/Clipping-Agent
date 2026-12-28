"""Unit tests for Phase 5 OAuth 2.0 state/nonce guards, approval gates, and schedule CRUD."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from backend import database
from backend.config import settings
from backend.services.publishing_service import (
    build_authorization_url,
    build_shorts_metadata,
    consume_oauth_state,
    create_oauth_state,
    enforce_publish_authorization,
    propose_schedule_slots,
    publish_instagram_reel,
)


class PublishingServiceTests(unittest.TestCase):
    def test_oauth_state_is_single_use_and_nonce_bound(self) -> None:
        state, nonce = create_oauth_state("youtube")
        self.assertFalse(consume_oauth_state("instagram", state, nonce))
        # Wrong platform consumed the entry; mint a fresh one
        state, nonce = create_oauth_state("youtube")
        self.assertFalse(consume_oauth_state("youtube", state, "wrong_nonce"))
        # Re-mint after failed attempt
        state, nonce = create_oauth_state("youtube")
        self.assertTrue(consume_oauth_state("youtube", state, nonce))
        # Single-use: second consume must fail
        self.assertFalse(consume_oauth_state("youtube", state, nonce))

    def test_build_authorization_url_uses_env_and_official_hosts(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "YOUTUBE_CLIENT_ID": "yt_test_id",
                "YOUTUBE_CLIENT_SECRET": "yt_test_secret",
                "INSTAGRAM_APP_ID": "ig_test_id",
                "INSTAGRAM_APP_SECRET": "ig_test_secret",
                "APP_URL": "https://clipagent.example.run.app",
            },
            clear=False,
        ):
            yt_url, yt_nonce = build_authorization_url("youtube")
            self.assertTrue(yt_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?"))
            self.assertIn("yt_test_id", yt_url)
            self.assertIn("auth%2Fcallback%2Fyoutube", yt_url)
            self.assertTrue(len(yt_nonce) >= 32)

            ig_url, ig_nonce = build_authorization_url("instagram")
            self.assertTrue(ig_url.startswith("https://www.instagram.com/oauth/authorize?"))
            self.assertIn("ig_test_id", ig_url)
            self.assertIn("auth%2Fcallback%2Finstagram", ig_url)
            self.assertTrue(len(ig_nonce) >= 32)

    def test_approval_gate_blocks_unapproved_uploads(self) -> None:
        unapproved = {"approved_by_user": False}
        approved = {"approved_by_user": True}

        # Review mode blocks unapproved even if prior uploads exist
        with self.assertRaises(PermissionError):
            enforce_publish_authorization(
                schedule=unapproved,
                app_settings={"publishing_mode": "review", "require_first_upload_approval": False},
                has_prior_published=True,
            )

        # Automatic mode still blocks first upload when require_first_upload_approval is True
        with self.assertRaises(PermissionError):
            enforce_publish_authorization(
                schedule=unapproved,
                app_settings={"publishing_mode": "automatic", "require_first_upload_approval": True},
                has_prior_published=False,
            )

        # Explicit approval passes both gates
        enforce_publish_authorization(
            schedule=approved,
            app_settings={"publishing_mode": "review", "require_first_upload_approval": True},
            has_prior_published=False,
        )

        # Subsequent uploads allowed in automatic mode after first upload
        enforce_publish_authorization(
            schedule=unapproved,
            app_settings={"publishing_mode": "automatic", "require_first_upload_approval": True},
            has_prior_published=True,
        )

    def test_shorts_metadata_and_instagram_https_guard(self) -> None:
        meta = build_shorts_metadata(
            {
                "title": "Insane Podcast Moment",
                "description": "Quick takeaway from the show.",
                "hashtags": ["#podcast", "#hinglish"],
            }
        )
        self.assertIn("#Shorts", meta["title"])
        self.assertIn("#podcast", meta["description"])
        self.assertEqual(meta["tags"], ["podcast", "hinglish"])

        with self.assertRaises(RuntimeError):
            publish_instagram_reel(
                clip={"title": "Test", "description": "Desc", "hashtags": []},
                account={"account_id": "123", "access_token": "tok"},
                public_video_url="http://127.0.0.1:8000/api/clips/c1/stream",
            )

    def test_propose_schedule_slots_avoids_duplicates(self) -> None:
        base = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
        clips = [{"id": "clip_a"}, {"id": "clip_b"}]
        existing = [{"clip_id": "clip_a", "platform": "youtube_shorts", "status": "approved"}]
        proposals = propose_schedule_slots(
            clips=clips,
            platforms=["youtube_shorts", "instagram_reels"],
            existing_schedules=existing,
            start_from=base,
        )
        pairs = {(p["clip_id"], p["platform"]) for p in proposals}
        self.assertNotIn(("clip_a", "youtube_shorts"), pairs)
        self.assertIn(("clip_a", "instagram_reels"), pairs)
        self.assertIn(("clip_b", "youtube_shorts"), pairs)
        self.assertIn(("clip_b", "instagram_reels"), pairs)


class PublishingDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._orig_data = settings.data_dir
        self._orig_db = settings.db_path
        object.__setattr__(settings, "data_dir", self.tmp_path)
        object.__setattr__(settings, "db_path", self.tmp_path / "pub_test.db")
        database.init_db()

    def tearDown(self) -> None:
        object.__setattr__(settings, "data_dir", self._orig_data)
        object.__setattr__(settings, "db_path", self._orig_db)
        self._tmp.cleanup()

    def test_oauth_account_public_listing_strips_tokens(self) -> None:
        database.upsert_oauth_account(
            platform="youtube",
            account_id="UC12345",
            account_name="ClipAgent Channel",
            scopes="youtube.upload",
            access_token="super_secret_access",
            refresh_token="super_secret_refresh",
            token_expires_at="2027-01-01T00:00:00+00:00",
        )
        public = database.list_public_oauth_accounts()
        self.assertIn("youtube", public)
        self.assertEqual(public["youtube"]["account_name"], "ClipAgent Channel")
        self.assertNotIn("access_token", public["youtube"])
        self.assertNotIn("refresh_token", public["youtube"])

        internal = database.get_oauth_account("youtube")
        assert internal is not None
        self.assertEqual(internal["access_token"], "super_secret_access")

        self.assertTrue(database.delete_oauth_account("youtube"))
        self.assertIsNone(database.get_oauth_account("youtube"))

    def test_schedule_crud_and_prior_upload_flag(self) -> None:
        vid = database.create_video(source_type="local", title="Schedule Video")
        clips = database.replace_video_clips(
            vid["id"],
            [
                {
                    "title": "Short #1",
                    "hook_text": "Hook",
                    "description": "Desc",
                    "hashtags": ["#shorts"],
                    "start_seconds": 0.0,
                    "end_seconds": 15.0,
                    "duration_seconds": 15.0,
                    "engagement_score": 90.0,
                }
            ],
            analysis_engine="test",
            content_style="talking_head",
            language_mode="hinglish",
        )
        cid = clips[0]["id"]
        self.assertFalse(database.has_prior_published_upload())

        sched = database.create_publish_schedule(
            clip_id=cid,
            platform="youtube_shorts",
            scheduled_for="2027-01-05T13:30:00+00:00",
            approved_by_user=False,
        )
        self.assertEqual(sched["status"], "awaiting_approval")
        self.assertFalse(sched["approved_by_user"])

        updated = database.update_publish_schedule(
            sched["id"], approved_by_user=True, status="published", remote_post_id="abc123XYZ"
        )
        assert updated is not None
        self.assertEqual(updated["status"], "published")
        self.assertTrue(database.has_prior_published_upload())
        self.assertTrue(database.delete_publish_schedule(sched["id"]))
        self.assertIsNone(database.get_publish_schedule(sched["id"]))


if __name__ == "__main__":
    unittest.main()
