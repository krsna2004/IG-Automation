#!/usr/bin/env python3
"""Validate and append a prepared post into topics.json and .agents/state/ledger.json."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any

from PIL import Image

ALLOWED_PILLARS = (
    "store_products",
    "machinery_tips",
    "plumbing_guides",
    "farming_tips",
    "festivals_promos",
)
ALLOWED_VISUAL_SOURCES = ("inbox_photo", "kisan_store_photo", "ai_generated")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
EXPECTED_WIDTH = 1080
EXPECTED_HEIGHT = 1350
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30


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
    alt_text: str,
    first_comment: str,
    image_path: str,
    visual_source: str,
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
    if not cleaned_alt or len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
        raise ValueError(f"alt_text must be 1..{MAX_ALT_TEXT_LENGTH} characters.")
    if len(cleaned_comment) > MAX_CAPTION_LENGTH:
        raise ValueError(f"first_comment exceeds {MAX_CAPTION_LENGTH} characters.")

    raw_img = Path(image_path)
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
        "pillar": pillar,
        "title": cleaned_title,
        "category": cleaned_category,
        "caption": cleaned_caption,
        "alt_text": cleaned_alt,
        "first_comment": cleaned_comment,
        "image_path": rel_img,
        "image_url": "",
        "visual_source": visual_source,
        "source_ref": source_ref.strip(),
        "status": "pending",
        "created_at": created_at,
        "published_at": None,
        "media_id": None,
        "post_id": None,
    }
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
    parser = argparse.ArgumentParser(description="Queue a composed Instagram post into topics.json and ledger.json.")
    parser.add_argument("--id", dest="post_id", required=True)
    parser.add_argument("--date", dest="scheduled_date", required=True, help="YYYY-MM-DD (IST).")
    parser.add_argument("--pillar", required=True, choices=ALLOWED_PILLARS)
    parser.add_argument("--title", required=True)
    parser.add_argument("--category", default="")
    parser.add_argument("--caption", required=True)
    parser.add_argument("--alt-text", required=True)
    parser.add_argument("--first-comment", default="")
    parser.add_argument("--image-path", required=True)
    parser.add_argument("--visual-source", required=True, choices=ALLOWED_VISUAL_SOURCES)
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
            pillar=args.pillar,
            title=args.title,
            category=args.category,
            caption=args.caption,
            alt_text=args.alt_text,
            first_comment=args.first_comment,
            image_path=args.image_path,
            visual_source=args.visual_source,
            source_ref=args.source_ref,
            promoted_article=args.promoted_article,
            topics_file=args.topics_file,
            ledger_file=args.ledger_file,
        )
    except (ValueError, OSError) as exc:
        print(f"Error queuing post: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"status": "queued", "id": record["id"], "image_path": record["image_path"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
