#!/usr/bin/env python3
"""Validate and append a prepared Image post or Reel into topics.json and .agents/state/ledger.json."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any

from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release_media  # noqa: E402

ALLOWED_PILLARS = (
    "store_products",
    "machinery_tips",
    "plumbing_guides",
    "farming_tips",
    "festivals_promos",
)
ALLOWED_VISUAL_SOURCES = ("inbox_photo", "kisan_store_photo", "ai_generated", "reel_video")
ALLOWED_MEDIA_TYPES = ("IMAGE", "REELS")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 300 * 1024 * 1024
EXPECTED_WIDTH = 1080
EXPECTED_HEIGHT = 1350
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30
MP4_MOV_MARKERS = (b"ftyp", b"moov", b"mdat", b"wide", b"free")


def _validate_image(image_path: Path) -> None:
    if not image_path.is_file():
        raise ValueError(f"Post image not found: {image_path}")
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"Post image exceeds 8 MB limit: {image_path}")
    with Image.open(image_path) as im:
        if im.format != "JPEG":
            raise ValueError(f"Post image must be JPEG (got {im.format}): {image_path}")
        if im.mode != "RGB":
            raise ValueError(f"Post image must be RGB mode (got {im.mode}): {image_path}")
        if im.size != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
            raise ValueError(
                f"Post image must be {EXPECTED_WIDTH}x{EXPECTED_HEIGHT} (4:5 portrait), "
                f"got {im.width}x{im.height}: {image_path}"
            )
        exif = im.getexif()
        if exif and exif.get(274, 1) != 1:
            raise ValueError(f"Post image has non-1 EXIF orientation: {image_path}")


def _validate_cover_image(image_path: Path) -> None:
    if not image_path.is_file():
        raise ValueError(f"Reel cover image not found: {image_path}")
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"Reel cover image exceeds 8 MB limit: {image_path}")
    with Image.open(image_path) as im:
        if im.format != "JPEG":
            raise ValueError(f"Reel cover must be JPEG (got {im.format}): {image_path}")
        if im.mode != "RGB":
            raise ValueError(f"Reel cover must be RGB mode (got {im.mode}): {image_path}")


def _validate_video(video_path: Path) -> None:
    if not video_path.is_file():
        raise ValueError(f"Reel video not found: {video_path}")
    if video_path.suffix.lower() not in (".mp4", ".mov"):
        raise ValueError(f"Reel video must be .mp4 or .mov (got {video_path.suffix!r}): {video_path}")
    size = video_path.stat().st_size
    if size == 0:
        raise ValueError(f"Reel video file is empty: {video_path}")
    if size > MAX_VIDEO_BYTES:
        raise ValueError(f"Reel video exceeds 300 MB limit ({size} bytes): {video_path}")
    with video_path.open("rb") as fh:
        header = fh.read(16)
    if len(header) < 8 or header[4:8] not in MP4_MOV_MARKERS:
        raise ValueError(f"Reel video does not have a valid MP4/MOV container header: {video_path}")


def _to_repo_rel_posix(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def queue_post(
    *,
    post_id: str,
    scheduled_date: str,
    pillar: str,
    title: str,
    category: str,
    caption: str,
    alt_text: str = "",
    first_comment: str = "",
    image_path: str = "",
    image_url: str = "",
    media_type: str = "IMAGE",
    video_path: str = "",
    video_url: str = "",
    cover_path: str = "",
    cover_url: str = "",
    thumb_offset: int | None = None,
    share_to_feed: bool = True,
    upload_release: bool = False,
    repo: str = release_media.DEFAULT_REPO,
    release_tag: str = release_media.DEFAULT_RELEASE_TAG,
    visual_source: str = "ai_generated",
    source_ref: str = "",
    promoted_article: str = "",
    topics_file: Path = Path("topics.json"),
    ledger_file: Path = Path(".agents/state/ledger.json"),
    repo_root: Path | None = None,
) -> dict[str, Any]:
    root = (repo_root or topics_file.resolve().parent).resolve()

    if not re.fullmatch(r"[A-Za-z0-9._-]+", post_id):
        raise ValueError(f"Invalid post id {post_id!r}; use letters, digits, ., _, - only.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", scheduled_date):
        raise ValueError(f"Invalid --date {scheduled_date!r}; expected YYYY-MM-DD.")
    datetime.strptime(scheduled_date, "%Y-%m-%d")
    if pillar not in ALLOWED_PILLARS:
        raise ValueError(f"Invalid pillar {pillar!r}; expected one of {ALLOWED_PILLARS}.")
    if visual_source not in ALLOWED_VISUAL_SOURCES:
        raise ValueError(
            f"Invalid visual source {visual_source!r}; expected one of {ALLOWED_VISUAL_SOURCES}."
        )

    clean_media_type = media_type.strip().upper()
    if clean_media_type not in ALLOWED_MEDIA_TYPES:
        raise ValueError(
            f"Invalid media_type {media_type!r}; expected one of {ALLOWED_MEDIA_TYPES}."
        )

    cleaned_title = title.strip()
    cleaned_category = category.strip()
    cleaned_caption = caption.strip()
    cleaned_alt = alt_text.strip()
    cleaned_comment = first_comment.strip()
    if not cleaned_title:
        raise ValueError("Title cannot be empty.")
    if not cleaned_caption or len(cleaned_caption) > MAX_CAPTION_LENGTH:
        raise ValueError(f"Caption must be 1..{MAX_CAPTION_LENGTH} characters.")
    if len(re.findall(r"(?<!\w)#[A-Za-z0-9_]+", cleaned_caption)) > MAX_HASHTAGS:
        raise ValueError(f"Caption exceeds {MAX_HASHTAGS} hashtags limit.")
    if clean_media_type == "IMAGE":
        if not cleaned_alt or len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
            raise ValueError(f"alt_text must be 1..{MAX_ALT_TEXT_LENGTH} characters.")
    elif cleaned_alt and len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
        raise ValueError(f"alt_text exceeds {MAX_ALT_TEXT_LENGTH} characters.")
    if len(cleaned_comment) > MAX_CAPTION_LENGTH:
        raise ValueError(f"first_comment exceeds {MAX_CAPTION_LENGTH} characters.")

    rel_img = ""
    final_image_url = image_url.strip()
    final_video_url = video_url.strip()
    final_cover_url = cover_url.strip()
    record_release_tag = ""
    record_release_asset = ""
    record_cover_asset = ""

    if clean_media_type == "REELS":
        if video_path.strip():
            raw_vid = Path(video_path.strip())
            abs_vid = raw_vid if raw_vid.is_absolute() else root / raw_vid
            _validate_video(abs_vid)
            if not upload_release:
                raise ValueError(
                    "Reel videos must not be committed to Git. Pass --upload-release to upload "
                    "to the media-staging GitHub Release, or pass an already-uploaded --video-url."
                )
            ext = abs_vid.suffix.lower()
            uploaded = release_media.upload_asset(
                abs_vid,
                repo=repo,
                tag=release_tag,
                asset_name=f"{post_id}{ext}",
            )
            final_video_url = uploaded["download_url"]
            record_release_tag = uploaded["release_tag"]
            record_release_asset = uploaded["asset_name"]
        else:
            if not final_video_url.startswith("https://") or any(ch.isspace() for ch in final_video_url):
                raise ValueError(
                    "REELS requires an https:// --video-url or a local --video-path with --upload-release."
                )
            parsed_vid = release_media.parse_release_download_url(final_video_url)
            if parsed_vid is not None:
                _, record_release_tag, record_release_asset = parsed_vid

        if cover_path.strip():
            raw_cov = Path(cover_path.strip())
            abs_cov = raw_cov if raw_cov.is_absolute() else root / raw_cov
            _validate_cover_image(abs_cov)
            if not upload_release:
                raise ValueError("Pass --upload-release to upload --cover-path to GitHub Releases.")
            cov_uploaded = release_media.upload_asset(
                abs_cov,
                repo=repo,
                tag=record_release_tag or release_tag,
                asset_name=f"{post_id}-cover.jpg",
            )
            final_cover_url = cov_uploaded["download_url"]
            record_cover_asset = cov_uploaded["asset_name"]
            if not record_release_tag:
                record_release_tag = cov_uploaded["release_tag"]
        elif final_cover_url:
            if not final_cover_url.startswith("https://") or any(ch.isspace() for ch in final_cover_url):
                raise ValueError(f"Invalid --cover-url {final_cover_url!r}; must be a clean https:// URL.")
            parsed_cov = release_media.parse_release_download_url(final_cover_url)
            if parsed_cov is not None:
                record_cover_asset = parsed_cov[2]
                if not record_release_tag:
                    record_release_tag = parsed_cov[1]
    else:
        if upload_release and image_path.strip():
            raw_img = Path(image_path.strip())
            abs_img = raw_img if raw_img.is_absolute() else root / raw_img
            _validate_image(abs_img)
            uploaded = release_media.upload_asset(
                abs_img,
                repo=repo,
                tag=release_tag,
                asset_name=f"{post_id}.jpg",
            )
            final_image_url = uploaded["download_url"]
            record_release_tag = uploaded["release_tag"]
            record_release_asset = uploaded["asset_name"]
            rel_img = ""
        elif final_image_url:
            if not final_image_url.startswith("https://") or any(ch.isspace() for ch in final_image_url):
                raise ValueError(f"Invalid --image-url {final_image_url!r}; must be a clean https:// URL.")
            parsed_img = release_media.parse_release_download_url(final_image_url)
            if parsed_img is not None:
                _, record_release_tag, record_release_asset = parsed_img
        else:
            if not image_path.strip():
                raise ValueError("IMAGE post requires --image-path or --image-url.")
            raw_img = Path(image_path.strip())
            abs_img = raw_img if raw_img.is_absolute() else root / raw_img
            rel_img = _to_repo_rel_posix(abs_img, root)
            if not re.fullmatch(r"media/posts/[A-Za-z0-9._-]+\.jpg", rel_img):
                raise ValueError(
                    f"image_path must be under media/posts/*.jpg (got {rel_img!r})."
                )
            _validate_image(abs_img)

    topics_data = json.loads(topics_file.read_text(encoding="utf-8"))
    topics_list = topics_data.setdefault("topics", [])
    if any(isinstance(t, dict) and t.get("id") == post_id for t in topics_list):
        raise ValueError(f"Duplicate topic id {post_id!r} already exists in {topics_file}.")

    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    topic_record: dict[str, Any] = {
        "id": post_id,
        "scheduled_date": scheduled_date,
        "media_type": clean_media_type,
        "pillar": pillar,
        "title": cleaned_title,
        "category": cleaned_category,
        "caption": cleaned_caption,
        "alt_text": cleaned_alt,
        "first_comment": cleaned_comment,
        "image_path": rel_img,
        "image_url": final_image_url,
        "visual_source": visual_source,
        "source_ref": source_ref.strip(),
        "status": "pending",
        "created_at": created_at,
        "published_at": None,
        "media_id": None,
        "post_id": None,
    }
    if clean_media_type == "REELS":
        topic_record["video_url"] = final_video_url
        topic_record["share_to_feed"] = bool(share_to_feed)
        if final_cover_url:
            topic_record["cover_url"] = final_cover_url
        if thumb_offset is not None and thumb_offset >= 0:
            topic_record["thumb_offset"] = int(thumb_offset)
    if record_release_tag or record_release_asset or record_cover_asset:
        topic_record["release_tag"] = record_release_tag or release_tag
        if record_release_asset:
            topic_record["release_asset"] = record_release_asset
        if record_cover_asset:
            topic_record["cover_release_asset"] = record_cover_asset
        topic_record["media_cleaned"] = False
        topic_record["media_cleaned_at"] = None

    topics_list.append(topic_record)
    topics_file.write_text(
        json.dumps(topics_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    if ledger_file.is_file():
        ledger = json.loads(ledger_file.read_text(encoding="utf-8"))
    else:
        ledger = {
            "version": 1,
            "posts": [],
            "used_inbox_files": [],
            "used_kisan_store_photos": [],
            "promoted_articles": [],
        }

    ledger.setdefault("posts", []).append(
        {
            "id": post_id,
            "scheduled_date": scheduled_date,
            "media_type": clean_media_type,
            "pillar": pillar,
            "title": cleaned_title,
            "visual_source": visual_source,
            "source_ref": source_ref.strip(),
            "status": "pending",
            "created_at": created_at,
            "post_id": None,
            "published_at": None,
        }
    )

    ref_clean = source_ref.strip()
    if ref_clean:
        if visual_source == "inbox_photo":
            name = Path(ref_clean).name
            if name not in ledger.setdefault("used_inbox_files", []):
                ledger["used_inbox_files"].append(name)
        elif visual_source == "kisan_store_photo":
            if ref_clean not in ledger.setdefault("used_kisan_store_photos", []):
                ledger["used_kisan_store_photos"].append(ref_clean)
    article_clean = promoted_article.strip()
    if article_clean and article_clean not in ledger.setdefault("promoted_articles", []):
        ledger["promoted_articles"].append(article_clean)

    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger_file.write_text(
        json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return topic_record


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Queue a composed Instagram Image post or Reel into topics.json and ledger.json."
    )
    parser.add_argument("--id", dest="post_id", required=True)
    parser.add_argument("--date", dest="scheduled_date", required=True, help="YYYY-MM-DD (IST).")
    parser.add_argument("--media-type", choices=ALLOWED_MEDIA_TYPES, default="IMAGE")
    parser.add_argument("--pillar", required=True, choices=ALLOWED_PILLARS)
    parser.add_argument("--title", required=True)
    parser.add_argument("--category", default="")
    parser.add_argument("--caption", required=True)
    parser.add_argument("--alt-text", default="")
    parser.add_argument("--first-comment", default="")
    parser.add_argument("--image-path", default="")
    parser.add_argument("--image-url", default="")
    parser.add_argument("--video-path", default="")
    parser.add_argument("--video-url", default="")
    parser.add_argument("--cover-path", default="")
    parser.add_argument("--cover-url", default="")
    parser.add_argument("--thumb-offset", type=int, default=None)
    parser.add_argument("--no-share-to-feed", action="store_true")
    parser.add_argument(
        "--upload-release",
        action="store_true",
        help="Upload local image/video directly to the staging GitHub Release instead of committing it to Git.",
    )
    parser.add_argument("--repo", default=release_media.DEFAULT_REPO)
    parser.add_argument("--release-tag", default=release_media.DEFAULT_RELEASE_TAG)
    parser.add_argument("--visual-source", default="ai_generated", choices=ALLOWED_VISUAL_SOURCES)
    parser.add_argument("--source-ref", default="")
    parser.add_argument("--promoted-article", default="")
    parser.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    parser.add_argument("--ledger-file", type=Path, default=Path(".agents/state/ledger.json"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        record = queue_post(
            post_id=args.post_id,
            scheduled_date=args.scheduled_date,
            media_type=args.media_type,
            pillar=args.pillar,
            title=args.title,
            category=args.category,
            caption=args.caption,
            alt_text=args.alt_text,
            first_comment=args.first_comment,
            image_path=args.image_path,
            image_url=args.image_url,
            video_path=args.video_path,
            video_url=args.video_url,
            cover_path=args.cover_path,
            cover_url=args.cover_url,
            thumb_offset=args.thumb_offset,
            share_to_feed=not args.no_share_to_feed,
            upload_release=args.upload_release,
            repo=args.repo,
            release_tag=args.release_tag,
            visual_source=args.visual_source,
            source_ref=args.source_ref,
            promoted_article=args.promoted_article,
            topics_file=args.topics_file,
            ledger_file=args.ledger_file,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Error queuing post: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "queued",
                "id": record["id"],
                "media_type": record["media_type"],
                "image_path": record.get("image_path", ""),
                "image_url": record.get("image_url", ""),
                "video_url": record.get("video_url", ""),
                "release_asset": record.get("release_asset", ""),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
