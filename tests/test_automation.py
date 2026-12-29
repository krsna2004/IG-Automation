from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bot_guard  # noqa: E402
import compose_post  # noqa: E402
import plan_next_post  # noqa: E402
import publish_ig  # noqa: E402
import queue_post  # noqa: E402


def _mock_resp(status_code: int = 200, json_data: dict | None = None, headers: dict | None = None) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.text = json.dumps(json_data) if json_data is not None else ""
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


class TestPublishExtensions(unittest.TestCase):
    def test_alt_text_sent_and_capped_at_1000(self) -> None:
        long_alt = "A" * 1200
        create_resp = _mock_resp(200, json_data={"id": "c_1"})
        with patch("publish_ig.requests.post", return_value=create_resp) as mock_post:
            publish_ig.create_media_container(
                ig_user_id="123",
                access_token="EAAGtoken",
                image_url="https://example.com/a.jpg",
                caption="Hello",
                alt_text=long_alt,
            )
        sent_data = mock_post.call_args.kwargs["data"]
        self.assertIn("alt_text", sent_data)
        self.assertEqual(len(sent_data["alt_text"]), 1000)

    def test_first_comment_success_and_non_fatal_permission_error(self) -> None:
        head_ok = _mock_resp(200, headers={"Content-Type": "image/jpeg", "Content-Length": "1000"})
        create_ok = _mock_resp(200, json_data={"id": "c_1"})
        status_ok = _mock_resp(200, json_data={"status_code": "FINISHED"})
        pub_ok = _mock_resp(200, json_data={"id": "m_1"})
        comment_ok = _mock_resp(200, json_data={"id": "cmt_1"})

        with patch.dict(os.environ, {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "EAAGt"}, clear=True), \
                patch("publish_ig.requests.head", return_value=head_ok), \
                patch("publish_ig.requests.get", return_value=status_ok), \
                patch("publish_ig.requests.post", side_effect=[create_ok, pub_ok, comment_ok]):
            res = publish_ig.publish_image(
                "https://example.com/a.jpg",
                "Cap",
                alt_text="Alt",
                first_comment="Store info",
            )
        self.assertEqual(res["media_id"], "m_1")
        self.assertEqual(res["first_comment_status"], "posted")
        self.assertEqual(res["first_comment_id"], "cmt_1")

        # Permission error on comment must NOT fail the published post.
        perm_err = _mock_resp(
            403,
            json_data={"error": {"message": "Permissions error", "type": "OAuthException", "code": 200}},
        )
        with patch.dict(os.environ, {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "EAAGt"}, clear=True), \
                patch("publish_ig.requests.head", return_value=head_ok), \
                patch("publish_ig.requests.get", return_value=status_ok), \
                patch("publish_ig.requests.post", side_effect=[create_ok, pub_ok, perm_err]):
            res2 = publish_ig.publish_image(
                "https://example.com/a.jpg",
                "Cap",
                first_comment="Store info",
            )
        self.assertEqual(res2["media_id"], "m_1")
        self.assertEqual(res2["first_comment_status"], "failed")
        self.assertIsNone(res2["first_comment_id"])

    def test_scheduled_date_ist_selection_and_ledger_sync(self) -> None:
        data = {
            "brand": "The Kisan Store",
            "topics": [
                {"id": "future", "scheduled_date": "2099-01-01", "status": "pending"},
                {"id": "past", "scheduled_date": "2026-12-28", "status": "pending"},
                {"id": "today", "scheduled_date": "2026-12-29", "status": "pending"},
            ],
        }
        chosen = publish_ig.find_next_pending_topic(data, today_ist="2026-12-29")
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["id"], "today")

        future_only = {"brand": "The Kisan Store", "topics": [data["topics"][0]]}
        self.assertIsNone(publish_ig.find_next_pending_topic(future_only, today_ist="2026-12-29"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger_path = root / ".agents" / "state" / "ledger.json"
            ledger_path.parent.mkdir(parents=True)
            ledger_path.write_text(
                json.dumps({"version": 1, "posts": [{"id": "today", "status": "pending"}]}),
                encoding="utf-8",
            )
            topics_path = root / "topics.json"
            publish_ig.save_topics(topics_path, {"brand": "The Kisan Store", "topics": [data["topics"][2]]})
            publish_ig.mark_topic_posted(
                topics_path,
                "today",
                "999888",
                "https://example.com/today.jpg",
                "Cap",
                alt_text="Alt desc",
                first_comment_status="posted",
                first_comment_id="777",
            )
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["posts"][0]["status"], "posted")
            self.assertEqual(ledger["posts"][0]["post_id"], "999888")
            self.assertEqual(ledger["posts"][0]["first_comment_id"], "777")


class TestComposeQueuePlanGuard(unittest.TestCase):
    def test_compose_post_hero_and_editorial_with_exif_and_long_headline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bg = tmp_dir / "rotated.jpg"
            im = Image.new("RGB", (1600, 1000), (40, 110, 55))
            exif = im.getexif()
            exif[274] = 6
            im.save(bg, "JPEG", exif=exif)

            hero_out = tmp_dir / "hero.jpg"
            compose_post.compose_post_image(
                hero_out,
                "Tractor Engine Oil Kab Badlein Aur Kaun Sa Grade Best Hai?",
                subheadline="Sahi grade Castrol ya HP engine oil se engine chale lamba aur diesel bache.",
                category="TRACTOR CARE",
                background_path=bg,
                style="hero",
                cta_badge="GENUINE QUALITY",
            )
            self.assertEqual(bot_guard.validate_image_4x5(hero_out), [])

            editorial_out = tmp_dir / "editorial.jpg"
            compose_post.compose_post_image(
                editorial_out,
                "Ghar Ke Liye Sahi Astral Pipe Kaise Chunein?",
                subheadline="CPVC vs UPVC — The Kisan Store se jaanein sahi jankari.",
                category="PLUMBING GUIDE",
                background_path=bg,
                style="editorial",
                cta_badge="NEW GUIDE ON THEKISANSTORE.IN",
            )
            self.assertEqual(bot_guard.validate_image_4x5(editorial_out), [])

    def test_plan_next_post_idempotency_inbox_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "media" / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "shop-pic.jpg").write_bytes(b"fake")
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            ledger_path.parent.mkdir(parents=True)
            topics_path.write_text(json.dumps({"brand": "The Kisan Store", "topics": []}), encoding="utf-8")
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [{"id": "p1", "pillar": "store_products"}],
                        "used_inbox_files": [],
                        "used_kisan_store_photos": [],
                        "promoted_articles": [],
                    }
                ),
                encoding="utf-8",
            )

            plan = plan_next_post.build_plan(
                topics_path=topics_path,
                ledger_path=ledger_path,
                inbox_dir=inbox,
                today_ist="2026-12-29",
                fetch_remote=False,
            )
            self.assertEqual(plan["status"], "PLAN_READY")
            self.assertEqual(plan["visual_source"], "inbox_photo")
            self.assertEqual(plan["inbox_file"], "media/inbox/shop-pic.jpg")
            self.assertEqual(plan["pillar"], "machinery_tips")

            # Already queued check
            topics_path.write_text(
                json.dumps(
                    {
                        "brand": "The Kisan Store",
                        "topics": [{"id": "2026-12-29-x", "scheduled_date": "2026-12-29", "status": "pending"}],
                    }
                ),
                encoding="utf-8",
            )
            plan_dup = plan_next_post.build_plan(
                topics_path=topics_path,
                ledger_path=ledger_path,
                inbox_dir=inbox,
                today_ist="2026-12-29",
                fetch_remote=False,
            )
            self.assertEqual(plan_dup["status"], "ALREADY_QUEUED")

    def test_queue_post_and_bot_guard_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)

            (root / "media" / "posts").mkdir(parents=True)
            (root / ".agents" / "state").mkdir(parents=True)
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            topics_path.write_text(json.dumps({"brand": "The Kisan Store", "topics": []}), encoding="utf-8")
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [],
                        "used_inbox_files": [],
                        "used_kisan_store_photos": [],
                        "promoted_articles": [],
                    }
                ),
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            # Valid bot PR
            subprocess.run(["git", "checkout", "-b", "bot/ig-2026-12-30-test"], cwd=root, check=True, capture_output=True)
            post_img = root / "media" / "posts" / "2026-12-30-test.jpg"
            compose_post.compose_post_image(post_img, "Genuine Oil Check", category="TRACTOR CARE")
            queue_post.queue_post(
                post_id="2026-12-30-test",
                scheduled_date="2026-12-30",
                pillar="machinery_tips",
                title="Genuine Oil Check",
                category="TRACTOR CARE",
                caption="Visit The Kisan Store today! #TheKisanStore #Bharatpur",
                alt_text="Branded graphic from The Kisan Store about genuine tractor engine oil checks.",
                first_comment="The Kisan Store, Astawan, Kumher, Bharatpur | +91 96675 40112 | thekisanstore.in",
                image_path="media/posts/2026-12-30-test.jpg",
                visual_source="ai_generated",
                topics_file=topics_path,
                ledger_file=ledger_path,
                repo_root=root,
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "add post"], cwd=root, check=True, capture_output=True)
            self.assertEqual(bot_guard.validate_bot_diff("main", "HEAD", "bot/ig-2026-12-30-test", root), [])

            # Brand & guardrail negative checks
            self.assertTrue(bot_guard.has_bare_kisan_store("Buy at Kisan Store today"))
            self.assertFalse(bot_guard.has_bare_kisan_store("Buy at The Kisan Store #TheKisanStore thekisanstore.in @thekisanstore"))

            bad_topic = {
                "id": "bad",
                "scheduled_date": "2026-12-30",
                "pillar": "invalid_pillar",
                "title": "Kisan Store TODO",
                "caption": "Call 9607340112 <IMAGE_URL>",
                "alt_text": "x" * 1005,
                "first_comment": "ok",
                "image_path": "media/posts/missing.jpg",
                "status": "pending",
            }
            errs = bot_guard.validate_topic_fields(bad_topic, root, require_full_schema=True)
            joined = "\n".join(errs)
            self.assertIn("invalid pillar", joined)
            self.assertIn("bare 'Kisan Store'", joined)
            self.assertIn("9607340112", joined)
            self.assertIn("TODO", joined)
            self.assertIn("1000", joined)
            self.assertIn("missing", joined)

            # Disallowed file edit fails bot_guard
            (root / "evil.txt").write_text("nope", encoding="utf-8")
            subprocess.run(["git", "add", "evil.txt"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "bad file"], cwd=root, check=True, capture_output=True)
            errs_file = bot_guard.validate_bot_diff("main", "HEAD", "bot/ig-2026-12-30-test", root)
            self.assertTrue(any("evil.txt" in e for e in errs_file))


if __name__ == "__main__":
    unittest.main()
