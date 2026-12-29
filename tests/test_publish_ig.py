from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image
import requests

import publish_ig


def _make_response(
    status_code: int = 200,
    json_data: dict | None = None,
    headers: dict[str, str] | None = None,
    text: str = "",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.text = text or (json.dumps(json_data) if json_data is not None else "")
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


class TestPublishIg(unittest.TestCase):
    def test_build_parser_supports_named_positional_and_topics_flags(self) -> None:
        parser = publish_ig.build_parser()

        named = parser.parse_args(
            ["--image-url", "https://example.com/a.jpg", "--caption", "Hi"]
        )
        self.assertEqual(named.image_url, "https://example.com/a.jpg")
        self.assertEqual(named.caption, "Hi")

        pos = parser.parse_args(["https://example.com/b.jpg", "Hello"])
        self.assertEqual(pos.positional_image_url, "https://example.com/b.jpg")
        self.assertEqual(pos.positional_caption, "Hello")

        topics = parser.parse_args(
            [
                "--topics-file",
                "topics.json",
                "--media-dir",
                "media",
                "--topic-id",
                "kisan-001",
                "--repo",
                "krsna2004/IG-Automation",
                "--ref",
                "main",
                "--prepare-only",
                "--dry-run",
            ]
        )
        self.assertEqual(topics.topics_file, Path("topics.json"))
        self.assertEqual(topics.media_dir, Path("media"))
        self.assertEqual(topics.topic_id, "kisan-001")
        self.assertEqual(topics.repo, "krsna2004/IG-Automation")
        self.assertEqual(topics.ref, "main")
        self.assertTrue(topics.prepare_only)
        self.assertTrue(topics.dry_run)

    def test_resolve_graph_api_base_url(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("EAAGtesttoken"),
                "https://graph.facebook.com/v26.0",
            )
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("IGAAtesttoken"),
                "https://graph.instagram.com/v26.0",
            )
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("IGQVtesttoken"),
                "https://graph.instagram.com/v26.0",
            )

        with patch.dict(
            os.environ,
            {
                "IG_GRAPH_API_HOST": "https://custom.graph.example/",
                "IG_GRAPH_API_VERSION": "v27.0",
            },
            clear=True,
        ):
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("EAAGtesttoken"),
                "https://custom.graph.example/v27.0",
            )

    def test_validate_public_image_url(self) -> None:
        with self.assertRaises(ValueError):
            publish_ig.validate_public_image_url("http://example.com/a.jpg", retries=1)

        with self.assertRaises(ValueError):
            publish_ig.validate_public_image_url(
                "https://example.com/a.jpg\n", retries=1
            )
        # Note: strip removes trailing newline; embedded newline must fail.
        with self.assertRaises(ValueError):
            publish_ig.validate_public_image_url(
                "https://example.com/a\nb.jpg", retries=1
            )

        png_resp = _make_response(200, headers={"Content-Type": "image/png"})
        with patch("publish_ig.requests.head", return_value=png_resp):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url(
                    "https://example.com/a.png", retries=1
                )
            self.assertIn("image/png", str(ctx.exception))

        big_resp = _make_response(
            200,
            headers={
                "Content-Type": "image/jpeg",
                "Content-Length": str(9 * 1024 * 1024),
            },
        )
        with patch("publish_ig.requests.head", return_value=big_resp):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url(
                    "https://example.com/big.jpg", retries=1
                )
            self.assertIn("8 MB", str(ctx.exception))

        ok_resp = _make_response(
            200,
            headers={"Content-Type": "image/jpeg; charset=binary", "Content-Length": "12345"},
        )
        with patch("publish_ig.requests.head", return_value=ok_resp):
            self.assertEqual(
                publish_ig.validate_public_image_url(
                    " https://example.com/ok.jpg ", retries=1
                ),
                "https://example.com/ok.jpg",
            )

        # Fallback to streamed GET on HTTP 405.
        method_not_allowed = _make_response(405)
        with patch("publish_ig.requests.head", return_value=method_not_allowed), patch(
            "publish_ig.requests.get", return_value=ok_resp
        ) as mock_get:
            self.assertEqual(
                publish_ig.validate_public_image_url(
                    "https://example.com/ok.jpg", retries=1
                ),
                "https://example.com/ok.jpg",
            )
            mock_get.assert_called_once()

    def test_normalize_image_to_jpeg_handles_rgba_ratios_exif_and_resize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 1. RGBA PNG
            rgba_path = tmp_dir / "rgba.png"
            Image.new("RGBA", (800, 800), (20, 120, 40, 128)).save(rgba_path, "PNG")
            out1 = tmp_dir / "out1.jpg"
            publish_ig.normalize_image_to_jpeg(rgba_path, out1)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out1))

            # 2. Tall 9:16 portrait cropped to 4:5 (0.8)
            tall_path = tmp_dir / "tall.png"
            Image.new("RGB", (900, 1600), (10, 60, 30)).save(tall_path, "PNG")
            out2 = tmp_dir / "out2.jpg"
            publish_ig.normalize_image_to_jpeg(tall_path, out2)
            with Image.open(out2) as im:
                self.assertAlmostEqual(im.width / im.height, 0.8, delta=0.02)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out2))

            # 3. Ultra-wide cropped to 1.91:1
            wide_path = tmp_dir / "wide.png"
            Image.new("RGB", (2400, 800), (200, 150, 50)).save(wide_path, "PNG")
            out3 = tmp_dir / "out3.jpg"
            publish_ig.normalize_image_to_jpeg(wide_path, out3)
            with Image.open(out3) as im:
                self.assertLessEqual(im.width, 1440)
                self.assertAlmostEqual(im.width / im.height, 1.91, delta=0.02)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out3))

            # 4. EXIF orientation 6 (90° CW) must be transposed and cleared to 1.
            exif_path = tmp_dir / "exif.jpg"
            base = Image.new("RGB", (1000, 800), (80, 90, 100))
            exif = base.getexif()
            exif[274] = 6
            base.save(exif_path, "JPEG", exif=exif)
            self.assertFalse(publish_ig.is_instagram_compliant_jpeg(exif_path))
            out4 = tmp_dir / "out4.jpg"
            publish_ig.normalize_image_to_jpeg(exif_path, out4)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out4))
            with Image.open(out4) as im:
                self.assertEqual(im.size, (800, 1000))

            # 5. Oversized >1440px width scaled down to 1080px.
            big_path = tmp_dir / "big.jpg"
            Image.new("RGB", (2048, 2048), (40, 80, 50)).save(big_path, "JPEG")
            out5 = tmp_dir / "out5.jpg"
            publish_ig.normalize_image_to_jpeg(big_path, out5)
            with Image.open(out5) as im:
                self.assertEqual(im.size, (1080, 1080))
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out5))

    def test_generate_branded_card_jpeg_compliant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "card.jpg"
            topic = {
                "id": "kisan-001",
                "title": "Healthy Soil, Stronger Harvest for Every Season Ahead",
                "category": "Soil Health & Organic Inputs",
                "caption": (
                    "Great crops start beneath the surface. Enriching your soil "
                    "with organic matter and balanced micronutrients improves water "
                    "retention and boosts root strength.\n\n#TheKisanStore #SoilHealth"
                ),
            }
            with patch.dict(os.environ, {}, clear=True):
                publish_ig.generate_branded_card_jpeg(topic, "The Kisan Store", dst)
            self.assertTrue(dst.is_file())
            self.assertLess(dst.stat().st_size, publish_ig.MAX_IMAGE_BYTES)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(dst))
            with Image.open(dst) as im:
                self.assertEqual(im.size, (1080, 1350))
                self.assertEqual(im.format, "JPEG")
                self.assertEqual(im.mode, "RGB")

    def test_prepare_topic_priority_order_and_empty_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_dir = root / "media"
            media_dir.mkdir()
            topics_path = root / "topics.json"

            # 1. Explicit HTTPS image_url takes priority.
            topics_data = {
                "brand": "The Kisan Store",
                "topics": [
                    {
                        "id": "t1",
                        "title": "Topic 1",
                        "category": "Seeds",
                        "caption": "Caption 1",
                        "image_url": "https://cdn.example.com/t1.jpg",
                        "status": "pending",
                    },
                    {
                        "id": "t2",
                        "title": "Topic 2",
                        "category": "Tools",
                        "caption": "Caption 2",
                        "image_url": "",
                        "status": "pending",
                    },
                    {
                        "id": "t3",
                        "title": "Topic 3",
                        "category": "Soil",
                        "caption": "Caption 3",
                        "image_url": "",
                        "status": "pending",
                    },
                    {
                        "id": "t4",
                        "title": "Topic 4",
                        "category": "Care",
                        "caption": "",
                        "image_url": "",
                        "status": "pending",
                    },
                ],
            }
            publish_ig.save_topics(topics_path, topics_data)
            Image.new("RGB", (1080, 1080), (10, 50, 20)).save(
                media_dir / "t2.jpg", "JPEG"
            )
            Image.new("RGBA", (900, 1600), (20, 80, 30, 255)).save(
                media_dir / "t3.png", "PNG"
            )

            res1 = publish_ig.prepare_topic(
                topics_path, media_dir, "krsna2004/IG-Automation", "abc123", repo_root=root
            )
            self.assertEqual(res1["topic_id"], "t1")
            self.assertEqual(res1["source"], "image_url")
            self.assertFalse(res1["needs_asset_push"])
            self.assertEqual(res1["image_url"], "https://cdn.example.com/t1.jpg")

            # Mark t1 posted -> t2 prepared compliant JPEG.
            publish_ig.mark_topic_posted(
                topics_path, "t1", "post-1", res1["image_url"], res1["caption"]
            )
            res2 = publish_ig.prepare_topic(
                topics_path, media_dir, "krsna2004/IG-Automation", "abc123", repo_root=root
            )
            self.assertEqual(res2["topic_id"], "t2")
            self.assertEqual(res2["source"], "prepared_media")
            self.assertFalse(res2["needs_asset_push"])
            self.assertEqual(
                res2["image_url"],
                "https://raw.githubusercontent.com/krsna2004/IG-Automation/abc123/media/t2.jpg",
            )

            # Mark t2 posted -> t3 prepared PNG normalized.
            publish_ig.mark_topic_posted(
                topics_path, "t2", "post-2", res2["image_url"], res2["caption"]
            )
            res3 = publish_ig.prepare_topic(
                topics_path, media_dir, "krsna2004/IG-Automation", "abc123", repo_root=root
            )
            self.assertEqual(res3["topic_id"], "t3")
            self.assertEqual(res3["source"], "normalized_media")
            self.assertTrue(res3["needs_asset_push"])
            self.assertEqual(res3["asset_rel_path"], "media/generated/t3.jpg")
            self.assertTrue(
                publish_ig.is_instagram_compliant_jpeg(root / res3["asset_rel_path"])
            )

            # Mark t3 posted -> t4 generated card + fallback caption.
            publish_ig.mark_topic_posted(
                topics_path, "t3", "post-3", "https://example.com/t3.jpg", res3["caption"]
            )
            with patch.dict(os.environ, {}, clear=True):
                res4 = publish_ig.prepare_topic(
                    topics_path,
                    media_dir,
                    "krsna2004/IG-Automation",
                    "abc123",
                    repo_root=root,
                )
            self.assertEqual(res4["topic_id"], "t4")
            self.assertEqual(res4["source"], "generated_card")
            self.assertTrue(res4["needs_asset_push"])
            self.assertIn("Topic 4", res4["caption"])
            self.assertIn("#TheKisanStore", res4["caption"])
            self.assertTrue(
                publish_ig.is_instagram_compliant_jpeg(root / res4["asset_rel_path"])
            )

            # Mark t4 posted -> empty pending queue.
            publish_ig.mark_topic_posted(
                topics_path, "t4", "post-4", "https://example.com/t4.jpg", res4["caption"]
            )
            res_empty = publish_ig.prepare_topic(
                topics_path, media_dir, "krsna2004/IG-Automation", "abc123", repo_root=root
            )
            self.assertEqual(res_empty, {"has_pending": False})

    def test_mark_topic_posted_leaves_other_topics_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            topics_path = Path(tmp) / "topics.json"
            publish_ig.save_topics(
                topics_path,
                {
                    "brand": "The Kisan Store",
                    "topics": [
                        {"id": "a", "title": "A", "status": "pending", "image_url": ""},
                        {"id": "b", "title": "B", "status": "pending", "image_url": ""},
                    ],
                },
            )
            updated = publish_ig.mark_topic_posted(
                topics_path, "a", "123456", "https://example.com/a.jpg", "Cap A"
            )
            self.assertEqual(updated["status"], "posted")
            self.assertEqual(updated["post_id"], "123456")
            self.assertEqual(updated["media_id"], "123456")
            self.assertEqual(updated["image_url"], "https://example.com/a.jpg")
            self.assertEqual(updated["caption"], "Cap A")
            self.assertTrue(updated["published_at"].endswith("Z"))

            saved = publish_ig.load_topics(topics_path)
            self.assertEqual(saved["topics"][1]["status"], "pending")

    def test_publish_image_end_to_end_retries_transient_2207027(self) -> None:
        head_ok = _make_response(
            200, headers={"Content-Type": "image/jpeg", "Content-Length": "50000"}
        )
        create_ok = _make_response(200, json_data={"id": "container_1"})
        status_ok = _make_response(200, json_data={"status_code": "FINISHED"})
        not_ready = _make_response(
            400,
            json_data={
                "error": {
                    "message": "Media ID is not available (not ready to be published)",
                    "type": "OAuthException",
                    "code": 9007,
                    "error_subcode": 2207027,
                }
            },
        )
        publish_ok = _make_response(200, json_data={"id": "media_999"})

        with patch.dict(
            os.environ,
            {"IG_USER_ID": "123", "IG_ACCESS_TOKEN": "EAAGtoken"},
            clear=True,
        ), patch("publish_ig.requests.head", return_value=head_ok), patch(
            "publish_ig.requests.get", return_value=status_ok
        ), patch(
            "publish_ig.requests.post", side_effect=[create_ok, not_ready, publish_ok]
        ) as mock_post, patch("publish_ig.time.sleep") as mock_sleep:
            result = publish_ig.publish_image(
                "https://example.com/post.jpg", "Test caption"
            )

        self.assertEqual(
            result,
            {
                "creation_id": "container_1",
                "media_id": "media_999",
                "first_comment_status": "skipped",
                "first_comment_id": None,
                "first_comment_error": None,
            },
        )
        self.assertEqual(mock_post.call_count, 3)
        mock_sleep.assert_called()

    def test_topics_dry_run_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            original = {
                "brand": "The Kisan Store",
                "topics": [
                    {
                        "id": "kisan-001",
                        "title": "Soil Health",
                        "category": "Soil",
                        "caption": "Great soil!",
                        "image_url": "",
                        "status": "pending",
                        "published_at": None,
                        "media_id": None,
                    }
                ],
            }
            publish_ig.save_topics(topics_path, original)
            before_text = topics_path.read_text(encoding="utf-8")

            with patch("publish_ig.publish_image") as mock_pub:
                rc = publish_ig.main(
                    [
                        "--topics-file",
                        str(topics_path),
                        "--media-dir",
                        str(root / "media"),
                        "--dry-run",
                    ]
                )

            self.assertEqual(rc, 0)
            mock_pub.assert_not_called()
            self.assertEqual(topics_path.read_text(encoding="utf-8"), before_text)


if __name__ == "__main__":
    unittest.main()
