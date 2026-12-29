#!/usr/bin/env python3
"""Publish an image post to Instagram via the Meta Graph API v21.0.

Loads ``IG_USER_ID`` and ``IG_ACCESS_TOKEN`` from ``.env`` and executes the
two-step Content Publishing flow:
  1. ``POST /{ig-user-id}/media`` to create a media container.
  2. Poll container status until ``FINISHED``.
  3. ``POST /{ig-user-id}/media_publish`` to publish the container.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

DEFAULT_GRAPH_API_VERSION = "v26.0"
GRAPH_API_VERSION = os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION).strip() or DEFAULT_GRAPH_API_VERSION
GRAPH_API_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_POLL_TIMEOUT_SECONDS = 60.0
MAX_IMAGE_BYTES = 8 * 1024 * 1024
PUBLISH_RETRY_ATTEMPTS = 3
PUBLISH_RETRY_DELAY_SECONDS = 3.0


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
        raise ValueError(f"Image URL must not contain whitespace or newlines: {cleaned!r}")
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
                raise ValueError(f"Image URL returned HTTP {status} (expected 200): {cleaned}")

            if content_type not in ("image/jpeg", "image/jpg"):
                raise ValueError(
                    f"Image URL must serve image/jpeg (got Content-Type={content_type!r}): {cleaned}. "
                    "Instagram Feed API requires JPEG format."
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


def publish_image(
    image_url: str,
    caption: str,
    *,
    env_path: Path | None = None,
    wait_for_ready: bool = True,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """End-to-end helper to create and publish an Instagram image post."""
    validated_url = validate_public_image_url(image_url)
    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        image_url=validated_url,
        caption=caption,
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

    return {"creation_id": creation_id, "media_id": media_id}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Publish an image URL + caption to Instagram via Meta Graph API."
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
        "--image-url",
        dest="image_url",
        default=None,
        help="Publicly accessible HTTPS URL of the JPEG image to publish.",
    )
    parser.add_argument(
        "--caption",
        dest="caption",
        default=None,
        help="Caption text (including hashtags) for the Instagram post.",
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
        default=DEFAULT_POLL_TIMEOUT_SECONDS,
        help=f"Max seconds to wait for container readiness (default: {DEFAULT_POLL_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and image URL without calling the Meta Graph API.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    image_url = args.image_url if args.image_url is not None else args.positional_image_url
    caption = args.caption if args.caption is not None else args.positional_caption

    missing = []
    if not image_url:
        missing.append("--image-url")
    if caption is None:
        missing.append("--caption")
    if missing:
        parser.error(f"the following arguments are required: {', '.join(missing)}")

    try:
        if args.dry_run:
            validated_url = validate_public_image_url(image_url)
            print(
                f"Dry run OK: image_url={validated_url} caption_length={len(caption)}"
            )
            return 0

        result = publish_image(
            image_url=image_url,
            caption=caption,
            env_path=args.env_file,
            wait_for_ready=not args.no_wait,
            poll_timeout=args.poll_timeout,
        )
    except (ValueError, InstagramAPIError, TimeoutError, requests.RequestException) as exc:
        print(f"Error publishing to Instagram: {exc}", file=sys.stderr)
        return 1

    print(
        f"Published successfully! creation_id={result['creation_id']} "
        f"media_id={result['media_id']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
