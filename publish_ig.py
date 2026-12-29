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

GRAPH_API_VERSION = "v21.0"
GRAPH_API_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_POLL_TIMEOUT_SECONDS = 60.0


class InstagramAPIError(RuntimeError):
    """Raised when the Meta Graph API returns an error response."""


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
        raise InstagramAPIError(details)

    return payload


def create_media_container(
    ig_user_id: str,
    access_token: str,
    image_url: str,
    caption: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Step 1: Create an Instagram image media container via POST /{id}/media."""
    url = f"{GRAPH_API_BASE_URL}/{ig_user_id}/media"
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
    url = f"{GRAPH_API_BASE_URL}/{creation_id}"
    headers = {"Authorization": f"Bearer {access_token}"}
    params = {"fields": "status_code,status"}
    deadline = time.monotonic() + poll_timeout

    while True:
        response = requests.get(
            url, headers=headers, params=params, timeout=request_timeout
        )
        payload = _parse_graph_response(response)
        status_code = str(payload.get("status_code", "")).upper()

        if status_code in ("FINISHED", "PUBLISHED", ""):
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
) -> str:
    """Step 2: Publish a ready media container via POST /{id}/media_publish."""
    url = f"{GRAPH_API_BASE_URL}/{ig_user_id}/media_publish"
    data = {
        "creation_id": creation_id,
        "access_token": access_token,
    }
    response = requests.post(url, data=data, timeout=timeout)
    payload = _parse_graph_response(response)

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
    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        image_url=image_url,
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
            "Publish an image URL + caption to Instagram via Meta Graph API v21.0."
        )
    )
    parser.add_argument(
        "--image-url",
        required=True,
        help="Publicly accessible HTTPS URL of the JPEG/PNG image to publish.",
    )
    parser.add_argument(
        "--caption",
        required=True,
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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        result = publish_image(
            image_url=args.image_url,
            caption=args.caption,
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
