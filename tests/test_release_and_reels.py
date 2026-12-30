from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bot_guard  # noqa: E402
import compose_post  # noqa: E402
import publish_ig  # noqa: E402
import queue_post  # noqa: E402
import release_media  # noqa: E402


def _mock_resp(
    status_code: int = 200,
    json_data: dict | None = None,
    headers: dict[str, str] | None = None,
    content: bytes = b"",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.content = content
    resp.iter_content.return_value = iter([content]) if content else iter([])
    resp.text = json.dumps(json_data) if json_data is not None else ""
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


class TestReelsAndReleaseValidation(unittest.TestCase):
    def test_validate_public_image_url_accepts_release_octet_stream_jpeg(self) -> None:
        head_octet = _mock_resp(
            200,
            headers={"Content-Type": "application/octet-stream", "Content-Length": "4096"},
        )
        range_jpeg = _mock_resp(206, content=b"\xff\xd8\xff\xe0\x00\x10JFIF")
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=range_jpeg
        ):
            url = "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/p1.jpg"
            self.assertEqual(publish_ig.validate_public_image_url(url, retries=1), url)

        # PNG bytes behind application/octet-stream must still be rejected.
        range_png = _mock_resp(206, content=b"\x89PNG\r\n\x1a\n")
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=range_png
        ):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url("https://example.com/fake.jpg", retries=1)
            self.assertIn("JPEG magic bytes", str(ctx.exception))

    def test_validate_public_video_url_checks_type_magic_and_size(self) -> None:
        head_mp4 = _mock_resp(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": str(25 * 1024 * 1024)},
        )
        with patch("publish_ig.requests.head", return_value=head_mp4):
            url = "https://example.com/reel.mp4"
            self.assertEqual(publish_ig.validate_public_video_url(url, retries=1), url)

        head_octet = _mock_resp(
            200,
            headers={"Content-Type": "application/octet-stream", "Content-Length": "500000"},
        )
        range_mp4 = _mock_resp(206, content=b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=range_mp4
        ):
            rel_url = "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/r1.mp4"
            self.assertEqual(publish_ig.validate_public_video_url(rel_url, retries=1), rel_url)

        # Reject invalid magic behind octet-stream
        range_html = _mock_resp(206, content=b"<!DOCTYPE html><html>")
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=range_html
        ):
            with self.assertRaises(ValueError):
                publish_ig.validate_public_video_url("https://example.com/not-video.mp4", retries=1)

        # Reject > 300 MB
        head_huge = _mock_resp(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": str(301 * 1024 * 1024)},
        )
        with patch("publish_ig.requests.head", return_value=head_huge):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_video_url("https://example.com/huge.mp4", retries=1)
            self.assertIn("300 MB", str(ctx.exception))

    def test_publish_reel_end_to_end_with_cover_and_first_comment(self) -> None:
        head_mp4 = _mock_resp(200, headers={"Content-Type": "video/mp4", "Content-Length": "1048576"})
        head_jpg = _mock_resp(200, headers={"Content-Type": "image/jpeg", "Content-Length": "50000"})
        create_ok = _mock_resp(200, json_data={"id": "reel_creation_1"})
        status_prog = _mock_resp(200, json_data={"status_code": "IN_PROGRESS"})
        status_done = _mock_resp(200, json_data={"status_code": "FINISHED"})
        pub_ok = _mock_resp(200, json_data={"id": "reel_media_1"})
        cmt_ok = _mock_resp(200, json_data={"id": "reel_cmt_1"})

        with patch.dict(os.environ, {"IG_USER_ID": "99", "IG_ACCESS_TOKEN": "EAAGtok"}, clear=True), \
                patch("publish_ig.requests.head", side_effect=[head_mp4, head_jpg]), \
                patch("publish_ig.requests.get", side_effect=[status_prog, status_done]), \
                patch("publish_ig.requests.post", side_effect=[create_ok, pub_ok, cmt_ok]) as mock_post, \
                patch("publish_ig.time.sleep"):
            res = publish_ig.publish_reel(
                video_url="https://github.com/krsna2004/IG-Automation/releases/download/media-staging/demo.mp4",
                caption="Reel caption #TheKisanStore",
                share_to_feed=True,
                cover_url="https://github.com/krsna2004/IG-Automation/releases/download/media-staging/demo-cover.jpg",
                first_comment="Visit The Kisan Store!",
            )

        self.assertEqual(res["media_id"], "reel_media_1")
        self.assertEqual(res["media_type"], "REELS")
        self.assertEqual(res["first_comment_status"], "posted")
        sent_create = mock_post.call_args_list[0].kwargs["data"]
        self.assertEqual(sent_create["media_type"], "REELS")
        self.assertEqual(sent_create["share_to_feed"], "true")
        self.assertIn("cover_url", sent_create)
        self.assertNotIn("alt_text", sent_create)

    def test_prepare_and_mark_posted_for_reel_infers_release_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            video_url = "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-05-pump.mp4"
            topics_path.write_text(
                json.dumps(
                    {
                        "brand": "The Kisan Store",
                        "topics": [
                            {
                                "id": "2027-01-05-pump",
                                "scheduled_date": "2026-12-29",
                                "media_type": "REELS",
                                "title": "Pump Demo",
                                "caption": "Check out The Kisan Store #TheKisanStore",
                                "video_url": video_url,
                                "status": "pending",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            prep = publish_ig.prepare_topic(
                topics_path=topics_path,
                media_dir=root / "media",
                repo="krsna2004/IG-Automation",
                ref="main",
                repo_root=root,
            )
            self.assertTrue(prep["has_pending"])
            self.assertEqual(prep["media_type"], "REELS")
            self.assertEqual(prep["video_url"], video_url)
            self.assertFalse(prep["needs_asset_push"])

            posted = publish_ig.mark_topic_posted(
                topics_path=topics_path,
                topic_id="2027-01-05-pump",
                post_id="777111",
                image_url="",
                caption="Check out The Kisan Store #TheKisanStore",
                media_type="REELS",
                video_url=video_url,
            )
            self.assertEqual(posted["status"], "posted")
            self.assertEqual(posted["release_tag"], "media-staging")
            self.assertEqual(posted["release_asset"], "2027-01-05-pump.mp4")
            self.assertFalse(posted["media_cleaned"])


class TestReleaseStagingAndAutoDelete(unittest.TestCase):
    def test_stage_topic_to_release_swaps_to_url_and_removes_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            post_img = root / "media" / "posts" / "2027-01-02-oil.jpg"
            compose_post.compose_post_image(post_img, "Genuine Oil Check", category="TRACTOR CARE")
            topics_path = root / "topics.json"
            topics_path.write_text(
                json.dumps(
                    {
                        "brand": "The Kisan Store",
                        "topics": [
                            {
                                "id": "2027-01-02-oil",
                                "scheduled_date": "2027-01-02",
                                "title": "Genuine Oil Check",
                                "image_path": "media/posts/2027-01-02-oil.jpg",
                                "image_url": "",
                                "status": "pending",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            fake_upload = {
                "repo": "krsna2004/IG-Automation",
                "release_tag": "media-staging",
                "asset_name": "2027-01-02-oil.jpg",
                "download_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-02-oil.jpg",
                "size_bytes": post_img.stat().st_size,
            }
            with patch("release_media.upload_asset", return_value=fake_upload) as mock_up:
                res = release_media.stage_topic_to_release(
                    topics_file=topics_path,
                    repo="krsna2004/IG-Automation",
                    repo_root=root,
                    remove_local=True,
                )

            mock_up.assert_called_once()
            self.assertTrue(res["staged"])
            self.assertTrue(res["removed_local"])
            self.assertFalse(post_img.exists())

            updated = json.loads(topics_path.read_text(encoding="utf-8"))["topics"][0]
            self.assertEqual(updated["image_path"], "")
            self.assertEqual(updated["image_url"], fake_upload["download_url"])
            self.assertEqual(updated["release_tag"], "media-staging")
            self.assertEqual(updated["release_asset"], "2027-01-02-oil.jpg")
            self.assertFalse(updated["media_cleaned"])

    def test_cleanup_expired_assets_respects_7_day_retention_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            ledger_path.parent.mkdir(parents=True)

            topics_payload = {
                "brand": "The Kisan Store",
                "topics": [
                    {
                        "id": "old-reel",
                        "media_type": "REELS",
                        "status": "posted",
                        "post_id": "101",
                        "published_at": "2026-12-20T04:35:00Z",
                        "video_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/old-reel.mp4",
                        "cover_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/old-reel-cover.jpg",
                        "release_tag": "media-staging",
                        "release_asset": "old-reel.mp4",
                        "cover_release_asset": "old-reel-cover.jpg",
                        "media_cleaned": False,
                    },
                    {
                        "id": "recent-post",
                        "media_type": "IMAGE",
                        "status": "posted",
                        "post_id": "102",
                        "published_at": "2026-12-27T04:35:00Z",
                        "image_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/recent-post.jpg",
                        "release_tag": "media-staging",
                        "release_asset": "recent-post.jpg",
                        "media_cleaned": False,
                    },
                    {
                        "id": "pending-reel",
                        "media_type": "REELS",
                        "status": "pending",
                        "post_id": None,
                        "published_at": None,
                        "video_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/pending-reel.mp4",
                    },
                    {
                        "id": "already-cleaned",
                        "media_type": "IMAGE",
                        "status": "posted",
                        "post_id": "100",
                        "published_at": "2026-12-01T04:35:00Z",
                        "image_url": "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/already.jpg",
                        "media_cleaned": True,
                    },
                ],
            }
            topics_path.write_text(json.dumps(topics_payload), encoding="utf-8")
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [
                            {"id": "old-reel", "status": "posted", "post_id": "101"},
                            {"id": "recent-post", "status": "posted", "post_id": "102"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            now = datetime(2026, 12, 30, 5, 0, 0, tzinfo=timezone.utc)

            # Dry run deletes nothing and writes nothing.
            with patch("release_media.delete_asset") as mock_del:
                dry = release_media.cleanup_expired_assets(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo="krsna2004/IG-Automation",
                    retention_days=7,
                    now_utc=now,
                    dry_run=True,
                )
            mock_del.assert_not_called()
            self.assertEqual(dry["cleaned_count"], 1)
            self.assertEqual(dry["skipped_recent"], ["recent-post"])
            self.assertFalse(dry["topics_modified"])

            # Real run deletes old-reel.mp4 and old-reel-cover.jpg ONLY.
            with patch("release_media.delete_asset", return_value="deleted") as mock_del:
                res = release_media.cleanup_expired_assets(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo="krsna2004/IG-Automation",
                    retention_days=7,
                    now_utc=now,
                    dry_run=False,
                )

            self.assertEqual(res["cleaned_count"], 1)
            self.assertTrue(res["topics_modified"])
            self.assertEqual(res["errors"], [])
            deleted_names = [call.args[0] for call in mock_del.call_args_list]
            self.assertEqual(deleted_names, ["old-reel.mp4", "old-reel-cover.jpg"])

            updated_topics = json.loads(topics_path.read_text(encoding="utf-8"))["topics"]
            self.assertTrue(updated_topics[0]["media_cleaned"])
            self.assertEqual(updated_topics[0]["media_cleaned_at"], "2026-12-30T05:00:00Z")
            self.assertFalse(updated_topics[1]["media_cleaned"])

            updated_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))["posts"]
            self.assertTrue(updated_ledger[0]["media_cleaned"])
            self.assertNotIn("media_cleaned", updated_ledger[1])

    def test_queue_post_and_bot_guard_support_reels_and_release_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            topics_path.write_text(json.dumps({"brand": "The Kisan Store", "topics": []}), encoding="utf-8")

            reel_url = "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-06-pump.mp4"
            cover_url = "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-06-pump-cover.jpg"
            rec = queue_post.queue_post(
                post_id="2027-01-06-pump",
                scheduled_date="2027-01-06",
                media_type="REELS",
                pillar="store_products",
                title="Submersible Pump Demo",
                category="STORE DEMO",
                caption="Visit The Kisan Store in Bharatpur! #TheKisanStore #Bharatpur",
                first_comment="The Kisan Store | +91 96675 40112 | thekisanstore.in",
                video_url=reel_url,
                cover_url=cover_url,
                visual_source="reel_video",
                topics_file=topics_path,
                ledger_file=ledger_path,
                repo_root=root,
            )
            self.assertEqual(rec["media_type"], "REELS")
            self.assertEqual(rec["release_asset"], "2027-01-06-pump.mp4")
            self.assertEqual(rec["cover_release_asset"], "2027-01-06-pump-cover.jpg")
            self.assertEqual(bot_guard.validate_topic_fields(rec, root, require_full_schema=True), [])

            # Reject bad extension on Reel release URL
            bad_reel = dict(rec, video_url="https://github.com/krsna2004/IG-Automation/releases/download/media-staging/bad.exe")
            errs = bot_guard.validate_topic_fields(bad_reel, root, require_full_schema=True)
            self.assertTrue(any("must end with" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
