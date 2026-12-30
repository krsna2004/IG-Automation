#!/usr/bin/env python3
"""Publish image posts to Instagram via the Meta Graph API.

Supports two modes:
  1. Direct mode: pass ``--image-url`` and ``--caption`` (or positional equivalents).
  2. Queue mode: pass ``--topics-file topics.json`` to select the next ``pending``
     topic, resolve or generate its caption and Instagram-compliant JPEG image,
     publish it, and mark it ``posted`` with the returned ``post_id``.

Credentials (``IG_USER_ID`` and ``IG_ACCESS_TOKEN``) are loaded from ``.env``
or process environment variables. Optional secrets:
  - ``GEMINI_API_KEY``: generate captions when a topic's ``caption`` is empty.
  - ``HF_TOKEN``: generate images from ``image_prompt`` via Hugging Face Inference
    Router (falls back to the built-in Pillow branded card generator on error).
  - ``IG_GRAPH_API_VERSION``: override default Graph API version (``v26.0``).
  - ``IG_GRAPH_API_HOST``: override Graph API host auto-detection.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import textwrap
import time
from typing import Any

import requests
from dotenv import load_dotenv

DEFAULT_GRAPH_API_VERSION = "v26.0"
GRAPH_API_VERSION = (
    os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION).strip()
    or DEFAULT_GRAPH_API_VERSION
)
GRAPH_API_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_POLL_TIMEOUT_SECONDS = 60.0
DEFAULT_REEL_POLL_INTERVAL_SECONDS = 5.0
DEFAULT_REEL_POLL_TIMEOUT_SECONDS = 300.0
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 300 * 1024 * 1024
TARGET_MAX_JPEG_BYTES = int(7.5 * 1024 * 1024)
MIN_IMAGE_WIDTH = 320
MAX_IMAGE_WIDTH = 1440
PREFERRED_UPSCALE_WIDTH = 600
TARGET_SCALED_WIDTH = 1080
MIN_ASPECT_RATIO = 0.8   # 4:5 portrait
MAX_ASPECT_RATIO = 1.91  # 1.91:1 landscape
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30
IST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
PUBLISH_RETRY_ATTEMPTS = 3
PUBLISH_RETRY_DELAY_SECONDS = 3.0
SUPPORTED_MEDIA_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
SUPPORTED_MEDIA_TYPES = ("IMAGE", "REELS")
OCTET_STREAM_CONTENT_TYPES = ("application/octet-stream", "binary/octet-stream")
VALID_IMAGE_CONTENT_TYPES = ("image/jpeg", "image/jpg")
VALID_VIDEO_CONTENT_TYPES = ("video/mp4", "video/quicktime", "video/x-m4v")
MP4_MOV_ATOM_MARKERS = (b"ftyp", b"moov", b"mdat", b"wide", b"free")
RELEASE_DOWNLOAD_URL_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/"
    r"releases/download/(?P<tag>[A-Za-z0-9._-]+)/(?P<asset>[A-Za-z0-9._%-]+)$"
)
CARD_WIDTH = 1080
CARD_HEIGHT = 1350
FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)
FONT_CANDIDATES_REGULAR = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)
HF_IMAGE_MODEL_URL = (
    "https://router.huggingface.co/hf-inference/models/"
    "black-forest-labs/FLUX.1-schnell"
)
GEMINI_MODEL_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent"
)


class InstagramAPIError(RuntimeError):
    """Raised when the Meta Graph API returns an error response."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        subcode: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode


def resolve_graph_api_base_url(
    access_token: str,
    api_version: str | None = None,
) -> str:
    """Resolve the Meta Graph API base URL for the given token and version."""
    version = (
        api_version
        or os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION)
    ).strip() or DEFAULT_GRAPH_API_VERSION

    host_override = os.getenv("IG_GRAPH_API_HOST", "").strip().rstrip("/")
    if host_override:
        if not host_override.startswith(("http://", "https://")):
            host_override = f"https://{host_override}"
        host = host_override
    elif access_token.startswith(("IGAA", "IGQV")):
        host = "https://graph.instagram.com"
    else:
        host = "https://graph.facebook.com"

    return f"{host}/{version}"


def _peek_url_magic_bytes(url: str, timeout: int = 15, num_bytes: int = 32) -> bytes:
    """Fetch the first few bytes of a URL to verify binary format behind octet-stream."""
    response = requests.get(
        url,
        headers={"Range": f"bytes=0-{max(1, num_bytes - 1)}"},
        allow_redirects=True,
        stream=True,
        timeout=timeout,
    )
    try:
        if response.status_code not in (200, 206):
            raise ValueError(
                f"Media URL returned HTTP {response.status_code} during header inspection: {url}"
            )
        chunk = b""
        for part in response.iter_content(chunk_size=num_bytes):
            if part:
                chunk += part
                if len(chunk) >= num_bytes:
                    break
        if not chunk and isinstance(getattr(response, "content", None), (bytes, bytearray)):
            chunk = bytes(response.content[:num_bytes])
        return chunk[:num_bytes]
    finally:
        response.close()


def _is_jpeg_magic(data: bytes) -> bool:
    return len(data) >= 3 and data[:3] == b"\xff\xd8\xff"


def _is_mp4_or_mov_magic(data: bytes) -> bool:
    return len(data) >= 8 and data[4:8] in MP4_MOV_ATOM_MARKERS


def validate_public_image_url(
    image_url: str,
    timeout: int = 15,
    retries: int = 5,
    retry_delay: float = 3.0,
) -> str:
    """Validate that image_url is a clean public HTTPS URL serving a JPEG <= 8 MB."""
    cleaned = image_url.strip()
    if not cleaned:
        raise ValueError("Image URL cannot be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(
            f"Image URL must not contain whitespace or newlines: {cleaned!r}"
        )
    if not cleaned.startswith("https://"):
        raise ValueError(f"Image URL must start with https://: {cleaned!r}")

    last_error: Exception | None = None
    total_attempts = max(1, retries)

    for attempt in range(1, total_attempts + 1):
        try:
            response = requests.head(cleaned, allow_redirects=True, timeout=timeout)
            if response.status_code == 405:
                response.close()
                response = requests.get(
                    cleaned, allow_redirects=True, stream=True, timeout=timeout
                )
            try:
                status = response.status_code
                content_type = (
                    response.headers.get("Content-Type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                content_length_raw = response.headers.get("Content-Length")
            finally:
                response.close()

            if status in (404, 429, 500, 502, 503, 504) and attempt < total_attempts:
                last_error = ValueError(f"Image URL returned HTTP {status}: {cleaned}")
                time.sleep(retry_delay)
                continue

            if status != 200:
                raise ValueError(
                    f"Image URL returned HTTP {status} (expected 200): {cleaned}"
                )

            if content_type in OCTET_STREAM_CONTENT_TYPES:
                magic = _peek_url_magic_bytes(cleaned, timeout=timeout)
                if not _is_jpeg_magic(magic):
                    raise ValueError(
                        f"Image URL served {content_type!r} without valid JPEG magic bytes: "
                        f"{cleaned}. Instagram Feed API requires JPEG format."
                    )
            elif content_type not in VALID_IMAGE_CONTENT_TYPES:
                raise ValueError(
                    f"Image URL must serve image/jpeg (got Content-Type={content_type!r}): "
                    f"{cleaned}. Instagram Feed API requires JPEG format."
                )

            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    content_length = 0
                if content_length > MAX_IMAGE_BYTES:
                    raise ValueError(
                        f"Image exceeds Instagram's 8 MB limit ({content_length} bytes): {cleaned}"
                    )

            return cleaned
        except requests.RequestException as exc:
            last_error = exc
            if attempt < total_attempts:
                time.sleep(retry_delay)
                continue
            raise ValueError(f"Failed to reach image URL {cleaned}: {exc}") from exc

    raise ValueError(f"Failed to validate image URL {cleaned}: {last_error}")


def validate_public_video_url(
    video_url: str,
    timeout: int = 15,
    retries: int = 5,
    retry_delay: float = 3.0,
) -> str:
    """Validate that video_url is a clean public HTTPS URL serving an MP4/MOV <= 300 MB."""
    cleaned = video_url.strip()
    if not cleaned:
        raise ValueError("Video URL cannot be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(
            f"Video URL must not contain whitespace or newlines: {cleaned!r}"
        )
    if not cleaned.startswith("https://"):
        raise ValueError(f"Video URL must start with https://: {cleaned!r}")

    last_error: Exception | None = None
    total_attempts = max(1, retries)

    for attempt in range(1, total_attempts + 1):
        try:
            response = requests.head(cleaned, allow_redirects=True, timeout=timeout)
            if response.status_code == 405:
                response.close()
                response = requests.get(
                    cleaned, allow_redirects=True, stream=True, timeout=timeout
                )
            try:
                status = response.status_code
                content_type = (
                    response.headers.get("Content-Type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                content_length_raw = response.headers.get("Content-Length")
            finally:
                response.close()

            if status in (404, 429, 500, 502, 503, 504) and attempt < total_attempts:
                last_error = ValueError(f"Video URL returned HTTP {status}: {cleaned}")
                time.sleep(retry_delay)
                continue

            if status != 200:
                raise ValueError(
                    f"Video URL returned HTTP {status} (expected 200): {cleaned}"
                )

            if content_type in OCTET_STREAM_CONTENT_TYPES:
                magic = _peek_url_magic_bytes(cleaned, timeout=timeout)
                if not _is_mp4_or_mov_magic(magic):
                    raise ValueError(
                        f"Video URL served {content_type!r} without valid MP4/MOV header bytes: "
                        f"{cleaned}. Instagram Reels API requires MP4 or MOV video."
                    )
            elif content_type not in VALID_VIDEO_CONTENT_TYPES:
                raise ValueError(
                    f"Video URL must serve video/mp4 or video/quicktime "
                    f"(got Content-Type={content_type!r}): {cleaned}."
                )

            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    content_length = 0
                if content_length > MAX_VIDEO_BYTES:
                    raise ValueError(
                        f"Video exceeds Instagram Reels 300 MB limit ({content_length} bytes): {cleaned}"
                    )

            return cleaned
        except requests.RequestException as exc:
            last_error = exc
            if attempt < total_attempts:
                time.sleep(retry_delay)
                continue
            raise ValueError(f"Failed to reach video URL {cleaned}: {exc}") from exc

    raise ValueError(f"Failed to validate video URL {cleaned}: {last_error}")


def load_credentials(env_path: Path | None = None) -> tuple[str, str]:
    """Load IG_USER_ID and IG_ACCESS_TOKEN from .env / environment variables."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path)
    else:
        script_env = Path(__file__).resolve().parent / ".env"
        if script_env.exists():
            load_dotenv(dotenv_path=script_env)
        load_dotenv()

    ig_user_id = os.getenv("IG_USER_ID", "").strip()
    ig_access_token = os.getenv("IG_ACCESS_TOKEN", "").strip()

    missing = [
        name
        for name, value in (
            ("IG_USER_ID", ig_user_id),
            ("IG_ACCESS_TOKEN", ig_access_token),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            f"Missing required environment variable(s) in .env: {', '.join(missing)}"
        )

    return ig_user_id, ig_access_token


def _parse_graph_response(response: requests.Response) -> dict[str, Any]:
    """Parse a Graph API JSON response and raise InstagramAPIError on failure."""
    try:
        payload: dict[str, Any] = response.json()
    except ValueError as exc:
        raise InstagramAPIError(
            f"Graph API returned non-JSON response (HTTP {response.status_code}): "
            f"{response.text[:300]}"
        ) from exc

    if not response.ok or "error" in payload:
        err = payload.get("error", {})
        message = err.get("message", response.reason or "Unknown Graph API error")
        err_type = err.get("type", "UnknownError")
        code = err.get("code")
        subcode = err.get("error_subcode")
        fbtrace_id = err.get("fbtrace_id")
        details = f"{err_type} (HTTP {response.status_code}, code={code}"
        if subcode is not None:
            details += f", subcode={subcode}"
        if fbtrace_id:
            details += f", fbtrace_id={fbtrace_id}"
        details += f"): {message}"
        raise InstagramAPIError(details, code=code, subcode=subcode)

    return payload


def create_media_container(
    ig_user_id: str,
    access_token: str,
    image_url: str,
    caption: str,
    alt_text: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Step 1: Create an Instagram image media container via POST /{id}/media."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media"
    data = {
        "image_url": image_url,
        "caption": caption,
        "access_token": access_token,
    }
    if alt_text is not None:
        cleaned_alt = alt_text.strip()
        if cleaned_alt:
            if len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
                cleaned_alt = cleaned_alt[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
            data["alt_text"] = cleaned_alt
    response = requests.post(url, data=data, timeout=timeout)
    payload = _parse_graph_response(response)

    creation_id = payload.get("id")
    if not creation_id:
        raise InstagramAPIError(
            f"Media container response did not include an 'id': {payload}"
        )
    return str(creation_id)


def wait_for_container_ready(
    creation_id: str,
    access_token: str,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
    request_timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Poll GET /{creation_id}?fields=status_code,status until FINISHED."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{creation_id}"
    headers = {"Authorization": f"Bearer {access_token}"}
    params = {"fields": "status_code,status"}
    deadline = time.monotonic() + poll_timeout

    while True:
        response = requests.get(
            url, headers=headers, params=params, timeout=request_timeout
        )
        payload = _parse_graph_response(response)
        status_code = str(payload.get("status_code", "")).upper()

        if status_code == "":
            time.sleep(3.0)
            return
        if status_code in ("FINISHED", "PUBLISHED"):
            return
        if status_code in ("ERROR", "EXPIRED"):
            raise InstagramAPIError(
                f"Media container {creation_id} failed with status_code="
                f"{status_code}: {payload.get('status', '')}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for media container {creation_id} "
                f"(last status_code={status_code})"
            )
        time.sleep(poll_interval)


def publish_media_container(
    ig_user_id: str,
    access_token: str,
    creation_id: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = PUBLISH_RETRY_ATTEMPTS,
    retry_delay: float = PUBLISH_RETRY_DELAY_SECONDS,
) -> str:
    """Step 2: Publish a ready media container via POST /{id}/media_publish."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media_publish"
    data = {
        "creation_id": creation_id,
        "access_token": access_token,
    }

    for attempt in range(max_retries + 1):
        response = requests.post(url, data=data, timeout=timeout)
        try:
            payload = _parse_graph_response(response)
            break
        except InstagramAPIError as exc:
            is_not_ready = (
                exc.code == 9007
                or exc.subcode == 2207027
                or "not ready to be published" in str(exc).lower()
            )
            if is_not_ready and attempt < max_retries:
                time.sleep(retry_delay)
                continue
            raise

    media_id = payload.get("id")
    if not media_id:
        raise InstagramAPIError(
            f"Media publish response did not include an 'id': {payload}"
        )
    return str(media_id)


def post_first_comment(
    media_id: str,
    access_token: str,
    message: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Post an optional first comment on a published IG media object (non-fatal)."""
    cleaned = message.strip()
    if not cleaned:
        return {"status": "skipped", "comment_id": None, "error": None}
    if len(cleaned) > MAX_CAPTION_LENGTH:
        cleaned = cleaned[: MAX_CAPTION_LENGTH - 1].rstrip() + "…"

    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{media_id}/comments"
    data = {
        "message": cleaned,
        "access_token": access_token,
    }
    try:
        response = requests.post(url, data=data, timeout=timeout)
        payload = _parse_graph_response(response)
        comment_id = payload.get("id")
        if not comment_id:
            raise InstagramAPIError(
                f"Comment response did not include an 'id': {payload}"
            )
        return {"status": "posted", "comment_id": str(comment_id), "error": None}
    except (InstagramAPIError, requests.RequestException) as exc:
        err_text = str(exc)
        perm_hint = ""
        if (
            isinstance(exc, InstagramAPIError)
            and (
                exc.code in (10, 190, 200)
                or "permission" in err_text.lower()
                or "manage_comments" in err_text.lower()
            )
        ):
            perm_hint = (
                " (Hint: ensure IG_ACCESS_TOKEN includes instagram_manage_comments "
                "or instagram_business_manage_comments permission.)"
            )
        print(
            f"Warning: first comment failed for media_id={media_id}: {err_text}{perm_hint}",
            file=sys.stderr,
        )
        return {"status": "failed", "comment_id": None, "error": err_text}


def publish_image(
    image_url: str,
    caption: str,
    *,
    alt_text: str | None = None,
    first_comment: str | None = None,
    env_path: Path | None = None,
    wait_for_ready: bool = True,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """End-to-end helper to create and publish an Instagram image post."""
    validated_url = validate_public_image_url(image_url)
    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        image_url=validated_url,
        caption=caption,
        alt_text=alt_text,
    )

    if wait_for_ready:
        wait_for_container_ready(
            creation_id=creation_id,
            access_token=access_token,
            poll_interval=poll_interval,
            poll_timeout=poll_timeout,
        )

    media_id = publish_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        creation_id=creation_id,
    )

    comment_result: dict[str, Any] = {
        "status": "skipped",
        "comment_id": None,
        "error": None,
    }
    if first_comment and first_comment.strip():
        comment_result = post_first_comment(
            media_id=media_id,
            access_token=access_token,
            message=first_comment,
        )

    return {
        "creation_id": creation_id,
        "media_id": media_id,
        "first_comment_status": comment_result["status"],
        "first_comment_id": comment_result["comment_id"],
        "first_comment_error": comment_result["error"],
    }


def create_reel_container(
    ig_user_id: str,
    access_token: str,
    video_url: str,
    caption: str,
    *,
    share_to_feed: bool = True,
    cover_url: str | None = None,
    thumb_offset: int | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Step 1 (Reels): Create an Instagram Reel container via POST /{id}/media."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media"
    data: dict[str, Any] = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "share_to_feed": "true" if share_to_feed else "false",
        "access_token": access_token,
    }
    cleaned_cover = str(cover_url or "").strip()
    if cleaned_cover:
        data["cover_url"] = cleaned_cover
    elif thumb_offset is not None and thumb_offset >= 0:
        data["thumb_offset"] = str(int(thumb_offset))

    response = requests.post(url, data=data, timeout=timeout)
    payload = _parse_graph_response(response)

    creation_id = payload.get("id")
    if not creation_id:
        raise InstagramAPIError(
            f"Reel container response did not include an 'id': {payload}"
        )
    return str(creation_id)


def publish_reel(
    video_url: str,
    caption: str,
    *,
    share_to_feed: bool = True,
    cover_url: str | None = None,
    thumb_offset: int | None = None,
    first_comment: str | None = None,
    env_path: Path | None = None,
    wait_for_ready: bool = True,
    poll_interval: float = DEFAULT_REEL_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_REEL_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """End-to-end helper to create, poll, and publish an Instagram Reel."""
    validated_video = validate_public_video_url(video_url)
    validated_cover: str | None = None
    if cover_url and cover_url.strip():
        validated_cover = validate_public_image_url(cover_url)

    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_reel_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        video_url=validated_video,
        caption=caption,
        share_to_feed=share_to_feed,
        cover_url=validated_cover,
        thumb_offset=thumb_offset,
    )

    if wait_for_ready:
        wait_for_container_ready(
            creation_id=creation_id,
            access_token=access_token,
            poll_interval=poll_interval,
            poll_timeout=poll_timeout,
        )

    media_id = publish_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        creation_id=creation_id,
    )

    comment_result: dict[str, Any] = {
        "status": "skipped",
        "comment_id": None,
        "error": None,
    }
    if first_comment and first_comment.strip():
        comment_result = post_first_comment(
            media_id=media_id,
            access_token=access_token,
            message=first_comment,
        )

    return {
        "creation_id": creation_id,
        "media_id": media_id,
        "media_type": "REELS",
        "first_comment_status": comment_result["status"],
        "first_comment_id": comment_result["comment_id"],
        "first_comment_error": comment_result["error"],
    }


# ---------------------------------------------------------------------------
# Topics queue, caption resolution, image compliance & card generation
# ---------------------------------------------------------------------------


def _sanitize_topic_id(topic_id: str) -> str:
    """Validate and sanitize a topic id for safe use in generated filenames."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(topic_id).strip()).strip(".-")
    if not cleaned:
        raise ValueError(f"Invalid topic id: {topic_id!r}")
    return cleaned


def load_topics(topics_path: Path) -> dict[str, Any]:
    """Load and lightly validate topics.json."""
    data = json.loads(topics_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise ValueError(
            f"Invalid topics file structure in {topics_path}: expected object with 'topics' list."
        )
    return data


def save_topics(topics_path: Path, data: dict[str, Any]) -> None:
    """Persist topics.json formatted cleanly in UTF-8 with a trailing newline."""
    topics_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    topics_path.write_text(serialized, encoding="utf-8")


def find_next_pending_topic(
    data: dict[str, Any],
    topic_id: str | None = None,
    today_ist: str | None = None,
) -> dict[str, Any] | None:
    """Return the requested pending topic by id, or the next eligible pending topic for today (IST)."""
    topics = [t for t in data.get("topics", []) if isinstance(t, dict) and t.get("status") == "pending"]
    if topic_id is not None:
        for topic in topics:
            if topic.get("id") == topic_id:
                return topic
        return None

    ist_date = today_ist or datetime.now(IST_TIMEZONE).strftime("%Y-%m-%d")
    eligible: list[dict[str, Any]] = []
    for topic in topics:
        sched = str(topic.get("scheduled_date") or "").strip()
        if not sched or sched <= ist_date:
            eligible.append(topic)

    if not eligible:
        return None

    # Prefer a topic explicitly scheduled for today (IST) first.
    for topic in eligible:
        if str(topic.get("scheduled_date") or "").strip() == ist_date:
            return topic

    # Otherwise choose the earliest dated eligible topic, preserving queue order for undated ones.
    eligible.sort(
        key=lambda t: (
            0 if str(t.get("scheduled_date") or "").strip() else 1,
            str(t.get("scheduled_date") or ""),
        )
    )
    return eligible[0]


def resolve_alt_text(topic: dict[str, Any], brand: str = "The Kisan Store") -> str:
    """Return topic alt_text (<= 1000 chars), or generate a concise fallback description."""
    existing = str(topic.get("alt_text") or "").strip()
    if existing:
        if len(existing) > MAX_ALT_TEXT_LENGTH:
            return existing[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
        return existing

    title = str(topic.get("title") or "Store update").strip()
    category = str(topic.get("category") or "Agricultural & hardware essentials").strip()
    fallback = (
        f"Instagram post from {brand} in Astawan, Kumher, Bharatpur featuring "
        f"{title} ({category}). Visit thekisanstore.in or call +91 96675 40112."
    )
    if len(fallback) > MAX_ALT_TEXT_LENGTH:
        fallback = fallback[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
    return fallback


def _trim_caption(caption: str) -> str:
    """Ensure caption respects Instagram's 2200-char and 30-hashtag limits."""
    text = caption.strip()
    seen_hashtags = 0

    def _keep_hashtag(match: re.Match[str]) -> str:
        nonlocal seen_hashtags
        seen_hashtags += 1
        return match.group(0) if seen_hashtags <= MAX_HASHTAGS else ""

    text = re.sub(r"(?<!\w)#[A-Za-z0-9_]+", _keep_hashtag, text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if len(text) > MAX_CAPTION_LENGTH:
        text = text[: MAX_CAPTION_LENGTH - 1].rstrip() + "…"
    return text


def _build_slug_tag(value: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", value)
    return "".join(w.capitalize() for w in words)


def resolve_caption(topic: dict[str, Any], brand: str = "The Kisan Store") -> str:
    """Resolve a post caption: existing caption -> optional Gemini -> fallback template."""
    existing = str(topic.get("caption") or "").strip()
    if existing:
        return _trim_caption(existing)

    title = str(topic.get("title") or "Daily Farm Update").strip()
    category = str(topic.get("category") or "Agriculture & Rural Essentials").strip()

    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_api_key:
        prompt = (
            f"Write an engaging, practical Instagram caption (under 150 words) for "
            f"{brand} (@thekisanstore), an agricultural & hardware store serving "
            f"Indian farmers.\n"
            f"Topic title: {title}\n"
            f"Category: {category}\n"
            "End with a short call to action and 6-8 relevant hashtags. "
            "Return only the caption text."
        )
        try:
            resp = requests.post(
                GEMINI_MODEL_URL,
                headers={"x-goog-api-key": gemini_api_key},
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            if resp.ok:
                payload = resp.json()
                candidates = payload.get("candidates") or []
                parts = (
                    candidates[0].get("content", {}).get("parts", [])
                    if candidates
                    else []
                )
                generated = "".join(str(p.get("text", "")) for p in parts).strip()
                if generated:
                    return _trim_caption(generated)
            else:
                print(
                    f"Warning: Gemini caption generation returned HTTP {resp.status_code}; "
                    "falling back to template caption.",
                    file=sys.stderr,
                )
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            print(
                f"Warning: Gemini caption generation failed ({exc}); "
                "falling back to template caption.",
                file=sys.stderr,
            )

    brand_tag = _build_slug_tag(brand) or "TheKisanStore"
    category_tag = _build_slug_tag(category)
    hashtags = [
        f"#{brand_tag}",
        "#IndianFarmers",
        "#Kisan",
        "#AgricultureIndia",
        "#SmartFarming",
        "#AgriIndia",
    ]
    if category_tag and f"#{category_tag}" not in hashtags:
        hashtags.insert(1, f"#{category_tag}")

    fallback = (
        f"{title}\n\n"
        f"{category} tips and trusted essentials from {brand}. "
        f"Visit {brand} or message us to learn more about reliable solutions "
        "for your farm and home.\n\n"
        + " ".join(hashtags[:MAX_HASHTAGS])
    )
    return _trim_caption(fallback)


def is_instagram_compliant_jpeg(image_path: Path) -> bool:
    """Return True if image_path already satisfies Instagram Feed API JPEG specs."""
    if not image_path.is_file():
        return False
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        return False

    from PIL import Image

    try:
        with Image.open(image_path) as im:
            if im.format != "JPEG":
                return False
            if im.mode != "RGB":
                return False
            exif = im.getexif()
            orientation = exif.get(274, 1) if exif else 1
            if orientation != 1:
                return False
            width, height = im.size
            if width < MIN_IMAGE_WIDTH or width > MAX_IMAGE_WIDTH or height <= 0:
                return False
            ratio = width / height
            if ratio < MIN_ASPECT_RATIO or ratio > MAX_ASPECT_RATIO:
                return False
    except OSError:
        return False

    return True


def _convert_to_rgb(im: Any) -> Any:
    """Convert any PIL image mode to RGB, compositing transparency onto white."""
    from PIL import Image

    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


def _crop_to_aspect_range(im: Any) -> Any:
    """Center-crop image if its aspect ratio falls outside [4:5, 1.91:1]."""
    width, height = im.size
    ratio = width / height
    if ratio < MIN_ASPECT_RATIO:
        target_height = max(1, int(round(width / MIN_ASPECT_RATIO)))
        top = max(0, (height - target_height) // 2)
        return im.crop((0, top, width, top + target_height))
    if ratio > MAX_ASPECT_RATIO:
        target_width = max(1, int(round(height * MAX_ASPECT_RATIO)))
        left = max(0, (width - target_width) // 2)
        return im.crop((left, 0, left + target_width, height))
    return im


def normalize_image_to_jpeg(src_path: Path, dst_path: Path) -> Path:
    """Normalize an image into an Instagram-compliant baseline sRGB JPEG."""
    from PIL import Image, ImageOps

    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        rgb = _convert_to_rgb(im)
        cropped = _crop_to_aspect_range(rgb)

        width, height = cropped.size
        if width > MAX_IMAGE_WIDTH:
            scale = TARGET_SCALED_WIDTH / width
            new_size = (TARGET_SCALED_WIDTH, max(1, int(round(height * scale))))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)
        elif width < PREFERRED_UPSCALE_WIDTH:
            scale = PREFERRED_UPSCALE_WIDTH / width
            new_size = (PREFERRED_UPSCALE_WIDTH, max(1, int(round(height * scale))))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)

        # Guard against rare rounding nudging ratio slightly past bounds.
        cropped = _crop_to_aspect_range(cropped)

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        for quality in (90, 82, 74, 65, 55):
            cropped.save(
                dst_path,
                format="JPEG",
                quality=quality,
                optimize=True,
                progressive=False,
            )
            if dst_path.stat().st_size <= TARGET_MAX_JPEG_BYTES:
                break

    if dst_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Normalized JPEG still exceeds Instagram's 8 MB limit: {dst_path}"
        )
    return dst_path


def find_prepared_media_file(
    topic: dict[str, Any],
    media_dir: Path,
    repo_root: Path,
) -> Path | None:
    """Locate a pre-uploaded image for the topic."""
    explicit_path = str(topic.get("image_path") or "").strip()
    if explicit_path:
        candidate = Path(explicit_path)
        if not candidate.is_absolute():
            candidate = repo_root / candidate
        if candidate.is_file():
            return candidate

    topic_id = str(topic.get("id") or "").strip()
    if not topic_id or not media_dir.is_dir():
        return None

    target_stem = topic_id.lower()
    matches: list[Path] = []
    for entry in sorted(media_dir.iterdir()):
        if not entry.is_file():
            continue
        if (
            entry.stem.lower() == target_stem
            and entry.suffix.lower() in SUPPORTED_MEDIA_EXTENSIONS
        ):
            matches.append(entry)

    # Prefer JPEG files if multiple extensions exist.
    matches.sort(
        key=lambda p: SUPPORTED_MEDIA_EXTENSIONS.index(p.suffix.lower())
    )
    return matches[0] if matches else None


def _load_font(candidates: tuple[str, ...], size: int) -> Any:
    """Load the first available TrueType font, falling back to Pillow default."""
    from PIL import ImageFont

    for font_path in candidates:
        if Path(font_path).is_file():
            return ImageFont.truetype(font_path, size=size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _measure_text(draw: Any, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_text_to_width(
    draw: Any,
    text: str,
    font: Any,
    max_width: int,
    max_lines: int | None = None,
) -> list[str]:
    """Wrap text by pixel width using font.getbbox measurements."""
    words = text.split()
    if not words:
        return []

    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        width, _ = _measure_text(draw, candidate, font)
        if width <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if max_lines is not None and len(lines) >= max_lines:
                break

    if max_lines is None or len(lines) < max_lines:
        lines.append(current)

    if max_lines is not None and len(lines) == max_lines:
        joined_words = " ".join(lines).split()
        if len(joined_words) < len(words):
            last = lines[-1].rstrip(".,;:—- ")
            while last and _measure_text(draw, last + "…", font)[0] > max_width:
                if " " in last:
                    last = last.rsplit(" ", 1)[0].rstrip(".,;:—- ")
                else:
                    last = last[:-1]
            lines[-1] = f"{last}…" if last else "…"

    return lines


def _extract_caption_excerpt(caption: str) -> str:
    """Return the main body text of a caption without trailing hashtag lines."""
    body_lines: list[str] = []
    for raw_line in caption.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if body_lines:
                break
            continue
        if stripped.startswith("#"):
            break
        # Strip inline trailing hashtags if any
        cleaned = re.sub(r"\s*#[A-Za-z0-9_]+", "", stripped).strip()
        if cleaned:
            body_lines.append(cleaned)
    return " ".join(body_lines)


def _try_hf_generate_image(prompt: str, dst_path: Path, hf_token: str) -> bool:
    """Attempt optional image generation via Hugging Face Inference Router."""
    tmp_path = dst_path.with_suffix(".hf_tmp")
    try:
        resp = requests.post(
            HF_IMAGE_MODEL_URL,
            headers={"Authorization": f"Bearer {hf_token}"},
            json={"inputs": prompt},
            timeout=90,
        )
        if not resp.ok or not resp.content:
            print(
                f"Warning: HF image generation returned HTTP {resp.status_code}; "
                "falling back to branded Pillow card.",
                file=sys.stderr,
            )
            return False
        content_type = resp.headers.get("Content-Type", "").lower()
        if not content_type.startswith("image/"):
            print(
                f"Warning: HF image generation returned non-image Content-Type={content_type!r}; "
                "falling back to branded Pillow card.",
                file=sys.stderr,
            )
            return False
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_bytes(resp.content)
        normalize_image_to_jpeg(tmp_path, dst_path)
        return True
    except (requests.RequestException, OSError, ValueError) as exc:
        print(
            f"Warning: HF image generation failed ({exc}); "
            "falling back to branded Pillow card.",
            file=sys.stderr,
        )
        return False
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def generate_branded_card_jpeg(
    topic: dict[str, Any],
    brand: str,
    dst_path: Path,
) -> Path:
    """Generate a 1080x1350 (4:5) branded JPEG post for The Kisan Store.

    If ``HF_TOKEN`` is set and the topic defines ``image_prompt``, attempts
    Hugging Face Inference Router generation first and overlays branding via
    ``scripts/compose_post.py``. Otherwise composes the official red/gold
    4:5 branded card directly.
    """
    hf_token = os.getenv("HF_TOKEN", "").strip()
    image_prompt = str(topic.get("image_prompt") or "").strip()
    raw_bg: Path | None = None
    tmp_hf = dst_path.with_suffix(".hf_bg.jpg")
    if hf_token and image_prompt:
        if _try_hf_generate_image(image_prompt, tmp_hf, hf_token):
            raw_bg = tmp_hf

    title = str(topic.get("title") or "Healthy Crops, Strong Harvest").strip()
    category = str(topic.get("category") or "STORE UPDATE").strip().upper()
    resolved_caption = resolve_caption(topic, brand)
    excerpt = _extract_caption_excerpt(resolved_caption)
    if not excerpt:
        excerpt = textwrap.shorten(
            f"Trusted quality farm and home essentials from {brand}.",
            width=140,
            placeholder="…",
        )
    else:
        excerpt = textwrap.shorten(excerpt, width=140, placeholder="…")

    try:
        scripts_dir = Path(__file__).resolve().parent / "scripts"
        if str(scripts_dir) not in sys.path and (scripts_dir / "compose_post.py").is_file():
            sys.path.insert(0, str(scripts_dir))
        import compose_post  # type: ignore[import-not-found]

        return compose_post.compose_post_image(
            output_path=dst_path,
            headline=title,
            subheadline=excerpt,
            category=category,
            background_path=raw_bg,
            style="hero",
            cta_badge=str(topic.get("cta_badge") or "").strip(),
        )
    finally:
        if tmp_hf.exists():
            try:
                tmp_hf.unlink()
            except OSError:
                pass


def _to_repo_relative_posix(path: Path, repo_root: Path) -> str:
    resolved_root = repo_root.resolve()
    resolved_path = path.resolve()
    try:
        return resolved_path.relative_to(resolved_root).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def _extract_release_asset_from_url(url: str) -> tuple[str, str] | None:
    """If url is a GitHub Release download URL, return ``(tag, asset_name)``."""
    match = RELEASE_DOWNLOAD_URL_RE.fullmatch(str(url or "").strip())
    if not match:
        return None
    from urllib.parse import unquote

    return match.group("tag"), unquote(match.group("asset"))


def _resolve_topic_media_type(topic: dict[str, Any]) -> str:
    raw = str(topic.get("media_type") or "").strip().upper()
    if raw:
        if raw not in SUPPORTED_MEDIA_TYPES:
            raise ValueError(
                f"Unsupported media_type {raw!r}; expected one of {SUPPORTED_MEDIA_TYPES}."
            )
        return raw
    if str(topic.get("video_url") or "").strip():
        return "REELS"
    return "IMAGE"


def prepare_topic(
    topics_path: Path,
    media_dir: Path,
    repo: str,
    ref: str,
    topic_id: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Select the next pending topic and resolve/prepare its caption and image or Reel."""
    root = (repo_root or topics_path.resolve().parent).resolve()
    data = load_topics(topics_path)
    brand = str(data.get("brand") or "The Kisan Store").strip()
    topic = find_next_pending_topic(data, topic_id=topic_id)
    if topic is None:
        return {"has_pending": False}

    raw_id = str(topic.get("id") or "").strip()
    safe_id = _sanitize_topic_id(raw_id)
    title = str(topic.get("title") or "").strip()
    caption = resolve_caption(topic, brand)
    media_type = _resolve_topic_media_type(topic)

    if media_type == "REELS":
        video_url = str(topic.get("video_url") or "").strip()
        cover_url = str(topic.get("cover_url") or "").strip()
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "REELS",
            "title": title,
            "caption": caption,
            "image_url": "",
            "video_url": video_url,
            "cover_url": cover_url,
            "asset_rel_path": "",
            "needs_asset_push": False,
            "source": "video_url",
        }

    existing_url = str(topic.get("image_url") or "").strip()
    if existing_url.startswith("https://"):
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "IMAGE",
            "title": title,
            "caption": caption,
            "image_url": existing_url,
            "video_url": "",
            "cover_url": "",
            "asset_rel_path": "",
            "needs_asset_push": False,
            "source": "image_url",
        }

    prepared_file = find_prepared_media_file(topic, media_dir=media_dir, repo_root=root)
    generated_dst = media_dir / "generated" / f"{safe_id}.jpg"

    if prepared_file is not None:
        if is_instagram_compliant_jpeg(prepared_file):
            rel_path = _to_repo_relative_posix(prepared_file, root)
            raw_url = (
                f"https://raw.githubusercontent.com/{repo}/{ref}/{rel_path}"
                if repo and ref
                else ""
            )
            return {
                "has_pending": True,
                "topic_id": raw_id,
                "media_type": "IMAGE",
                "title": title,
                "caption": caption,
                "image_url": raw_url,
                "video_url": "",
                "cover_url": "",
                "asset_rel_path": rel_path,
                "needs_asset_push": False,
                "source": "prepared_media",
            }

        normalize_image_to_jpeg(prepared_file, generated_dst)
        rel_path = _to_repo_relative_posix(generated_dst, root)
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "IMAGE",
            "title": title,
            "caption": caption,
            "image_url": "",
            "video_url": "",
            "cover_url": "",
            "asset_rel_path": rel_path,
            "needs_asset_push": True,
            "source": "normalized_media",
        }

    generate_branded_card_jpeg(topic, brand, generated_dst)
    rel_path = _to_repo_relative_posix(generated_dst, root)
    return {
        "has_pending": True,
        "topic_id": raw_id,
        "media_type": "IMAGE",
        "title": title,
        "caption": caption,
        "image_url": "",
        "video_url": "",
        "cover_url": "",
        "asset_rel_path": rel_path,
        "needs_asset_push": True,
        "source": "generated_card",
    }


def _sync_ledger_posted(
    repo_root: Path,
    topic_id: str,
    post_id: str,
    published_at: str,
    first_comment_status: str | None = None,
    first_comment_id: str | None = None,
    media_type: str | None = None,
) -> None:
    """Keep .agents/state/ledger.json in sync when a topic is posted."""
    ledger_path = repo_root / ".agents" / "state" / "ledger.json"
    if not ledger_path.is_file():
        return
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        if not isinstance(ledger, dict):
            return
        posts = ledger.setdefault("posts", [])
        if not isinstance(posts, list):
            return
        matched = False
        for entry in posts:
            if isinstance(entry, dict) and entry.get("id") == topic_id:
                entry["status"] = "posted"
                entry["post_id"] = str(post_id)
                entry["published_at"] = published_at
                if media_type:
                    entry["media_type"] = media_type
                if first_comment_status:
                    entry["first_comment_status"] = first_comment_status
                if first_comment_id:
                    entry["first_comment_id"] = str(first_comment_id)
                matched = True
                break
        if not matched:
            record: dict[str, Any] = {
                "id": topic_id,
                "status": "posted",
                "post_id": str(post_id),
                "published_at": published_at,
            }
            if media_type:
                record["media_type"] = media_type
            if first_comment_status:
                record["first_comment_status"] = first_comment_status
            if first_comment_id:
                record["first_comment_id"] = str(first_comment_id)
            posts.append(record)
        ledger_path.write_text(
            json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError) as exc:
        print(f"Warning: failed to update ledger.json ({exc})", file=sys.stderr)


def mark_topic_posted(
    topics_path: Path,
    topic_id: str,
    post_id: str,
    image_url: str,
    caption: str,
    *,
    alt_text: str | None = None,
    first_comment_status: str | None = None,
    first_comment_id: str | None = None,
    media_type: str | None = None,
    video_url: str | None = None,
    release_tag: str | None = None,
    release_asset: str | None = None,
) -> dict[str, Any]:
    """Update a topic's status to posted and persist topics.json (+ ledger.json if present)."""
    data = load_topics(topics_path)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    matched: dict[str, Any] | None = None

    for topic in data.get("topics", []):
        if isinstance(topic, dict) and topic.get("id") == topic_id:
            resolved_media_type = (
                media_type
                or str(topic.get("media_type") or "").strip().upper()
                or ("REELS" if video_url else "IMAGE")
            )
            topic["status"] = "posted"
            topic["post_id"] = str(post_id)
            topic["media_id"] = str(post_id)
            topic["published_at"] = timestamp
            if resolved_media_type == "REELS" or "media_type" in topic:
                topic["media_type"] = resolved_media_type
            if resolved_media_type == "REELS":
                if video_url:
                    topic["video_url"] = video_url
            else:
                topic["image_url"] = image_url
            topic["caption"] = caption
            if alt_text and resolved_media_type != "REELS":
                topic["alt_text"] = alt_text
            if first_comment_status:
                topic["first_comment_status"] = first_comment_status
            if first_comment_id:
                topic["first_comment_id"] = str(first_comment_id)

            primary_url = video_url if resolved_media_type == "REELS" else image_url
            inferred = _extract_release_asset_from_url(primary_url or "")
            if release_tag:
                topic["release_tag"] = release_tag
            elif inferred and not topic.get("release_tag"):
                topic["release_tag"] = inferred[0]
            if release_asset:
                topic["release_asset"] = release_asset
            elif inferred and not topic.get("release_asset"):
                topic["release_asset"] = inferred[1]
            if topic.get("release_asset") and "media_cleaned" not in topic:
                topic["media_cleaned"] = False
                topic["media_cleaned_at"] = None

            matched = topic
            break

    if matched is None:
        raise ValueError(f"Topic id {topic_id!r} not found in {topics_path}.")

    save_topics(topics_path, data)
    _sync_ledger_posted(
        topics_path.resolve().parent,
        topic_id=topic_id,
        post_id=str(post_id),
        published_at=timestamp,
        first_comment_status=first_comment_status,
        first_comment_id=first_comment_id,
        media_type=matched.get("media_type"),
    )
    return matched


def write_github_output(output_path: Path, values: dict[str, str]) -> None:
    """Append safe single-line key=value outputs for GitHub Actions."""
    lines: list[str] = []
    for key, value in values.items():
        clean_value = str(value).replace("\r", " ").replace("\n", " ")
        lines.append(f"{key}={clean_value}\n")
    with output_path.open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Publish an image/Reel URL + caption or the next pending topic from "
            "topics.json to Instagram via Meta Graph API."
        )
    )
    parser.add_argument(
        "positional_image_url",
        nargs="?",
        metavar="IMAGE_URL",
        help="Optional positional HTTPS URL of the JPEG image to publish.",
    )
    parser.add_argument(
        "positional_caption",
        nargs="?",
        metavar="CAPTION",
        help="Optional positional caption text for the Instagram post.",
    )
    parser.add_argument(
        "--media-type",
        dest="media_type",
        choices=SUPPORTED_MEDIA_TYPES,
        default=None,
        help="Media type to publish: IMAGE or REELS (inferred automatically if omitted).",
    )
    parser.add_argument(
        "--image-url",
        dest="image_url",
        default=None,
        help="Publicly accessible HTTPS URL of the JPEG image to publish.",
    )
    parser.add_argument(
        "--video-url",
        dest="video_url",
        default=None,
        help="Publicly accessible HTTPS URL of the MP4/MOV video to publish as a Reel.",
    )
    parser.add_argument(
        "--cover-url",
        dest="cover_url",
        default=None,
        help="Optional public HTTPS JPEG cover image URL for a Reel.",
    )
    parser.add_argument(
        "--thumb-offset",
        dest="thumb_offset",
        type=int,
        default=None,
        help="Optional thumbnail frame offset in milliseconds for a Reel.",
    )
    parser.add_argument(
        "--no-share-to-feed",
        dest="no_share_to_feed",
        action="store_true",
        help="For Reels: do not cross-post to the main profile grid (default shares to feed).",
    )
    parser.add_argument(
        "--release-tag",
        dest="release_tag",
        default=None,
        help="Optional GitHub Release tag hosting the staged media asset.",
    )
    parser.add_argument(
        "--release-asset",
        dest="release_asset",
        default=None,
        help="Optional GitHub Release asset filename for 7-day auto-cleanup tracking.",
    )
    parser.add_argument(
        "--caption",
        dest="caption",
        default=None,
        help="Caption text (including hashtags) for the Instagram post or Reel.",
    )
    parser.add_argument(
        "--alt-text",
        dest="alt_text",
        default=None,
        help="Optional native Instagram alt text (<= 1000 chars) for image posts.",
    )
    parser.add_argument(
        "--first-comment",
        dest="first_comment",
        default=None,
        help="Optional first comment text to post after publishing (non-fatal).",
    )
    parser.add_argument(
        "--topics-file",
        type=Path,
        default=None,
        help="Path to topics.json for automated queue publishing.",
    )
    parser.add_argument(
        "--media-dir",
        type=Path,
        default=Path("media"),
        help="Directory holding prepared media files (default: media).",
    )
    parser.add_argument(
        "--topic-id",
        default=None,
        help="Optional specific pending topic id to select from topics.json.",
    )
    parser.add_argument(
        "--repo",
        default=os.getenv("GITHUB_REPOSITORY", ""),
        help="GitHub owner/repo used to construct raw image URLs.",
    )
    parser.add_argument(
        "--ref",
        default=(
            os.getenv("GITHUB_SHA")
            or os.getenv("GITHUB_REF_NAME")
            or "main"
        ),
        help="Git branch or commit SHA used in raw GitHub image URLs.",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Resolve/generate media and caption for the next pending topic without publishing.",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Optional path to GitHub Actions $GITHUB_OUTPUT file.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional path to a .env file (defaults to .env in script/cwd).",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="Skip polling container status before calling /media_publish.",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=None,
        help=(
            f"Max seconds to wait for container readiness "
            f"(default: {DEFAULT_POLL_TIMEOUT_SECONDS}s for IMAGE, {DEFAULT_REEL_POLL_TIMEOUT_SECONDS}s for REELS)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs without calling the Meta Graph API or modifying topics.json.",
    )
    return parser


def _handle_topics_mode(args: argparse.Namespace) -> int:
    topics_path: Path = args.topics_file
    media_dir: Path = args.media_dir
    repo_root = topics_path.resolve().parent

    if args.prepare_only:
        summary = prepare_topic(
            topics_path=topics_path,
            media_dir=media_dir,
            repo=args.repo,
            ref=args.ref,
            topic_id=args.topic_id,
            repo_root=repo_root,
        )
        if args.github_output is not None:
            if not summary["has_pending"]:
                write_github_output(
                    args.github_output,
                    {
                        "has_pending": "false",
                        "topic_id": "",
                        "media_type": "",
                        "image_url": "",
                        "video_url": "",
                        "cover_url": "",
                        "asset_rel_path": "",
                        "needs_asset_push": "false",
                    },
                )
            else:
                write_github_output(
                    args.github_output,
                    {
                        "has_pending": "true",
                        "topic_id": summary["topic_id"],
                        "media_type": summary.get("media_type", "IMAGE"),
                        "image_url": summary.get("image_url", ""),
                        "video_url": summary.get("video_url", ""),
                        "cover_url": summary.get("cover_url", ""),
                        "asset_rel_path": summary["asset_rel_path"],
                        "needs_asset_push": (
                            "true" if summary["needs_asset_push"] else "false"
                        ),
                    },
                )

        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    data = load_topics(topics_path)
    brand = str(data.get("brand") or "The Kisan Store").strip()
    topic = find_next_pending_topic(data, topic_id=args.topic_id)
    if topic is None:
        print("No pending topics found.")
        return 0

    selected_id = str(topic.get("id") or "").strip()
    title = str(topic.get("title") or "").strip()
    media_type = args.media_type or _resolve_topic_media_type(topic)
    caption = (
        args.caption
        if args.caption is not None
        else resolve_caption(topic, brand)
    )
    alt_text = (
        args.alt_text
        if args.alt_text is not None
        else resolve_alt_text(topic, brand)
    )
    first_comment = (
        args.first_comment
        if args.first_comment is not None
        else str(topic.get("first_comment") or "").strip()
    )
    image_url = (args.image_url or str(topic.get("image_url") or "")).strip()
    video_url = (args.video_url or str(topic.get("video_url") or "")).strip()
    cover_url = (args.cover_url or str(topic.get("cover_url") or "")).strip()
    thumb_offset = (
        args.thumb_offset
        if args.thumb_offset is not None
        else topic.get("thumb_offset")
    )
    share_to_feed = (
        False
        if args.no_share_to_feed
        else bool(topic.get("share_to_feed", True))
    )

    if args.dry_run:
        if media_type == "REELS":
            if video_url and video_url.startswith("https://"):
                try:
                    video_url = validate_public_video_url(video_url, retries=1)
                except ValueError as exc:
                    print(
                        f"Dry run note: Video URL not yet live or invalid ({exc})",
                        file=sys.stderr,
                    )
            if cover_url and cover_url.startswith("https://"):
                try:
                    cover_url = validate_public_image_url(cover_url, retries=1)
                except ValueError as exc:
                    print(
                        f"Dry run note: Cover URL not yet live or invalid ({exc})",
                        file=sys.stderr,
                    )
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "topic_id": selected_id,
                        "media_type": "REELS",
                        "title": title,
                        "video_url": video_url,
                        "cover_url": cover_url,
                        "share_to_feed": share_to_feed,
                        "caption_length": len(caption),
                        "caption": caption,
                        "first_comment": first_comment,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0

        if image_url:
            if image_url.startswith("https://"):
                try:
                    image_url = validate_public_image_url(image_url, retries=1)
                except ValueError as exc:
                    print(
                        f"Dry run note: URL not yet live or invalid ({exc})",
                        file=sys.stderr,
                    )
            local_asset = ""
        else:
            safe_id = _sanitize_topic_id(selected_id)
            generated_path = media_dir / "generated" / f"{safe_id}.jpg"
            prepared = find_prepared_media_file(topic, media_dir=media_dir, repo_root=repo_root)
            if generated_path.is_file():
                local_asset = _to_repo_relative_posix(generated_path, repo_root)
            elif prepared is not None:
                local_asset = _to_repo_relative_posix(prepared, repo_root)
            else:
                local_asset = ""

        print(
            json.dumps(
                {
                    "dry_run": True,
                    "topic_id": selected_id,
                    "media_type": "IMAGE",
                    "title": title,
                    "image_url": image_url,
                    "local_asset": local_asset,
                    "caption_length": len(caption),
                    "caption": caption,
                    "alt_text": alt_text,
                    "first_comment": first_comment,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if media_type == "REELS":
        if not video_url:
            raise ValueError(
                f"Reel topic {selected_id!r} has no public --video-url ready for publishing."
            )
        poll_timeout = (
            args.poll_timeout
            if args.poll_timeout is not None
            else DEFAULT_REEL_POLL_TIMEOUT_SECONDS
        )
        result = publish_reel(
            video_url=video_url,
            caption=caption,
            share_to_feed=share_to_feed,
            cover_url=cover_url or None,
            thumb_offset=int(thumb_offset) if thumb_offset is not None else None,
            first_comment=first_comment or None,
            env_path=args.env_file,
            wait_for_ready=not args.no_wait,
            poll_timeout=poll_timeout,
        )
    else:
        if not image_url:
            raise ValueError(
                f"Topic {selected_id!r} has no public --image-url ready for publishing. "
                "Run --prepare-only and upload/stage any generated asset first."
            )
        poll_timeout = (
            args.poll_timeout
            if args.poll_timeout is not None
            else DEFAULT_POLL_TIMEOUT_SECONDS
        )
        result = publish_image(
            image_url=image_url,
            caption=caption,
            alt_text=alt_text,
            first_comment=first_comment or None,
            env_path=args.env_file,
            wait_for_ready=not args.no_wait,
            poll_timeout=poll_timeout,
        )

    post_id = result["media_id"]
    mark_topic_posted(
        topics_path=topics_path,
        topic_id=selected_id,
        post_id=post_id,
        image_url=image_url,
        caption=caption,
        alt_text=alt_text if media_type != "REELS" else None,
        first_comment_status=result.get("first_comment_status"),
        first_comment_id=result.get("first_comment_id"),
        media_type=media_type,
        video_url=video_url if media_type == "REELS" else None,
        release_tag=args.release_tag,
        release_asset=args.release_asset,
    )

    if args.github_output is not None:
        write_github_output(
            args.github_output,
            {
                "topic_id": selected_id,
                "media_type": media_type,
                "post_id": post_id,
                "first_comment_status": str(result.get("first_comment_status") or "skipped"),
            },
        )

    print(
        f"Published {media_type} topic {selected_id} successfully! "
        f"creation_id={result['creation_id']} post_id={post_id} "
        f"first_comment_status={result.get('first_comment_status')}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.topics_file is not None:
            return _handle_topics_mode(args)

        media_type = args.media_type or ("REELS" if args.video_url else "IMAGE")
        caption = (
            args.caption if args.caption is not None else args.positional_caption
        )

        if media_type == "REELS":
            video_url = args.video_url or args.positional_image_url
            missing = []
            if not video_url:
                missing.append("--video-url")
            if caption is None:
                missing.append("--caption")
            if missing:
                parser.error(f"the following arguments are required: {', '.join(missing)}")

            if args.dry_run:
                validated_video = validate_public_video_url(video_url)
                if args.cover_url:
                    validate_public_image_url(args.cover_url)
                print(
                    f"Dry run OK (REELS): video_url={validated_video} "
                    f"share_to_feed={not args.no_share_to_feed} "
                    f"caption_length={len(caption)} "
                    f"has_first_comment={bool((args.first_comment or '').strip())}"
                )
                return 0

            poll_timeout = (
                args.poll_timeout
                if args.poll_timeout is not None
                else DEFAULT_REEL_POLL_TIMEOUT_SECONDS
            )
            result = publish_reel(
                video_url=video_url,
                caption=caption,
                share_to_feed=not args.no_share_to_feed,
                cover_url=args.cover_url,
                thumb_offset=args.thumb_offset,
                first_comment=args.first_comment,
                env_path=args.env_file,
                wait_for_ready=not args.no_wait,
                poll_timeout=poll_timeout,
            )
        else:
            image_url = (
                args.image_url
                if args.image_url is not None
                else args.positional_image_url
            )
            missing = []
            if not image_url:
                missing.append("--image-url")
            if caption is None:
                missing.append("--caption")
            if missing:
                parser.error(f"the following arguments are required: {', '.join(missing)}")

            if args.dry_run:
                validated_url = validate_public_image_url(image_url)
                print(
                    f"Dry run OK: image_url={validated_url} "
                    f"caption_length={len(caption)} "
                    f"alt_text_length={len(args.alt_text or '')} "
                    f"has_first_comment={bool((args.first_comment or '').strip())}"
                )
                return 0

            poll_timeout = (
                args.poll_timeout
                if args.poll_timeout is not None
                else DEFAULT_POLL_TIMEOUT_SECONDS
            )
            result = publish_image(
                image_url=image_url,
                caption=caption,
                alt_text=args.alt_text,
                first_comment=args.first_comment,
                env_path=args.env_file,
                wait_for_ready=not args.no_wait,
                poll_timeout=poll_timeout,
            )
    except (ValueError, InstagramAPIError, TimeoutError, requests.RequestException) as exc:
        print(f"Error publishing to Instagram: {exc}", file=sys.stderr)
        return 1

    print(
        f"Published successfully ({result.get('media_type', 'IMAGE')})! "
        f"creation_id={result['creation_id']} "
        f"media_id={result['media_id']} "
        f"first_comment_status={result.get('first_comment_status')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
