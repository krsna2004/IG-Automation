#!/usr/bin/env python3
"""Manage GitHub Release media staging and 7-day post-publish auto-cleanup.

All queued Instagram image posts (.jpg) and Reels (.mp4/.mov + optional cover .jpg)
are uploaded as assets on a rolling GitHub Release (default tag: ``media-staging``),
keeping binary media out of Git history so the repository never bloats.

After a post or Reel is confirmed ``posted`` on Instagram and has aged past the
retention window (default: 7 days), ``cleanup`` deletes the release asset(s) and
records ``media_cleaned: true`` in ``topics.json`` and ``.agents/state/ledger.json``.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from urllib.parse import unquote

DEFAULT_REPO = "krsna2004/IG-Automation"
DEFAULT_RELEASE_TAG = "media-staging"
DEFAULT_RELEASE_TITLE = "Instagram Media Staging"
DEFAULT_RELEASE_NOTES = (
    "Rolling staging release for @thekisanstore Instagram Posts and Reels. "
    "Assets stored here live outside Git history and are automatically deleted "
    "7 days after confirmed Instagram publishing."
)
DEFAULT_RETENTION_DAYS = 7

RELEASE_URL_RE = re.compile(
    r"^https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/"
    r"releases/download/(?P<tag>[A-Za-z0-9._-]+)/(?P<asset>[A-Za-z0-9._%-]+)$"
)
SAFE_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def parse_release_download_url(url: str) -> tuple[str, str, str] | None:
    """Parse a GitHub Release download URL into ``(repo, tag, asset_name)``."""
    cleaned = str(url or "").strip()
    match = RELEASE_URL_RE.fullmatch(cleaned)
    if not match:
        return None
    return (
        match.group("repo"),
        match.group("tag"),
        unquote(match.group("asset")),
    )


def build_release_download_url(repo: str, tag: str, asset_name: str) -> str:
    """Construct the canonical public HTTPS download URL for a release asset."""
    clean_repo = repo.strip().strip("/")
    clean_tag = tag.strip()
    clean_asset = asset_name.strip()
    if not clean_repo or "/" not in clean_repo:
        raise ValueError(f"Invalid GitHub repo {repo!r}; expected 'owner/name'.")
    if not clean_tag or not SAFE_ASSET_NAME_RE.fullmatch(clean_tag):
        raise ValueError(f"Invalid release tag {tag!r}.")
    if not clean_asset or not SAFE_ASSET_NAME_RE.fullmatch(clean_asset):
        raise ValueError(f"Invalid asset name {asset_name!r}.")
    return f"https://github.com/{clean_repo}/releases/download/{clean_tag}/{clean_asset}"


def _run_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def ensure_release(
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_RELEASE_TAG,
    title: str = DEFAULT_RELEASE_TITLE,
    notes: str = DEFAULT_RELEASE_NOTES,
) -> bool:
    """Ensure the staging GitHub Release exists. Returns True if newly created."""
    view = _run_gh(["release", "view", tag, "-R", repo, "--json", "tagName"])
    if view.returncode == 0:
        return False

    create = _run_gh(
        [
            "release",
            "create",
            tag,
            "-R",
            repo,
            "--title",
            title,
            "--notes",
            notes,
            "--latest=false",
        ]
    )
    if create.returncode != 0:
        stderr = (create.stderr or create.stdout).strip()
        # Handle benign race where another run created the release concurrently.
        recheck = _run_gh(["release", "view", tag, "-R", repo, "--json", "tagName"])
        if recheck.returncode == 0:
            return False
        raise RuntimeError(f"Failed to create GitHub Release '{tag}' in {repo}: {stderr}")
    return True


def upload_asset(
    file_path: Path,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_RELEASE_TAG,
    asset_name: str | None = None,
) -> dict[str, Any]:
    """Upload a local media file to the staging GitHub Release and return its metadata."""
    src = Path(file_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Media file not found for release upload: {src}")

    target_name = (asset_name or src.name).strip()
    if not SAFE_ASSET_NAME_RE.fullmatch(target_name):
        raise ValueError(
            f"Invalid asset name {target_name!r}; use letters, digits, '.', '_', '-' only."
        )

    ensure_release(repo=repo, tag=tag)

    size_bytes = src.stat().st_size
    if src.name == target_name:
        proc = _run_gh(["release", "upload", tag, str(src), "--clobber", "-R", repo])
    else:
        with tempfile.TemporaryDirectory(prefix="ig-release-upload-") as tmp:
            staged = Path(tmp) / target_name
            shutil.copy2(src, staged)
            proc = _run_gh(["release", "upload", tag, str(staged), "--clobber", "-R", repo])

    if proc.returncode != 0:
        stderr = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(
            f"Failed to upload '{target_name}' to release '{tag}' in {repo}: {stderr}"
        )

    download_url = build_release_download_url(repo, tag, target_name)
    return {
        "repo": repo,
        "release_tag": tag,
        "asset_name": target_name,
        "download_url": download_url,
        "size_bytes": size_bytes,
    }


def delete_asset(
    asset_name: str,
    *,
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_RELEASE_TAG,
) -> str:
    """Delete a GitHub Release asset idempotently.

    Returns ``'deleted'`` if removed, or ``'not_found'`` if already absent.
    Raises ``RuntimeError`` on unexpected errors.
    """
    clean_name = asset_name.strip()
    if not clean_name:
        return "not_found"

    proc = _run_gh(["release", "delete-asset", tag, clean_name, "--yes", "-R", repo])
    if proc.returncode == 0:
        return "deleted"

    combined = f"{proc.stderr}\n{proc.stdout}".lower()
    if (
        "asset not found" in combined
        or "release not found" in combined
        or "404" in combined
        or "not found" in combined
    ):
        return "not_found"

    raise RuntimeError(
        f"Failed to delete release asset '{clean_name}' from '{tag}' in {repo}: "
        f"{(proc.stderr or proc.stdout).strip()}"
    )


def _parse_utc_timestamp(value: str) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _collect_topic_release_assets(
    topic: dict[str, Any],
    default_repo: str,
    default_tag: str,
) -> list[tuple[str, str, str]]:
    """Collect unique ``(repo, tag, asset_name)`` tuples referenced by a topic."""
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(repo: str, tag: str, asset: str) -> None:
        clean_asset = asset.strip()
        if not clean_asset:
            return
        key = (repo.strip(), tag.strip(), clean_asset)
        if key not in seen:
            seen.add(key)
            found.append(key)

    topic_tag = str(topic.get("release_tag") or default_tag).strip() or default_tag
    explicit_asset = str(topic.get("release_asset") or "").strip()
    if explicit_asset:
        _add(default_repo, topic_tag, explicit_asset)

    explicit_cover = str(topic.get("cover_release_asset") or "").strip()
    if explicit_cover:
        _add(default_repo, topic_tag, explicit_cover)

    for url_field in ("image_url", "video_url", "cover_url"):
        parsed = parse_release_download_url(str(topic.get(url_field) or ""))
        if parsed is not None:
            _add(*parsed)

    return found


def _sync_ledger_cleaned(
    ledger_path: Path,
    cleaned_ids: dict[str, str],
) -> bool:
    """Update .agents/state/ledger.json with media_cleaned flags for cleaned topics."""
    if not cleaned_ids or not ledger_path.is_file():
        return False
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(ledger, dict) or not isinstance(ledger.get("posts"), list):
        return False

    changed = False
    for entry in ledger["posts"]:
        if not isinstance(entry, dict):
            continue
        tid = str(entry.get("id") or "")
        if tid in cleaned_ids:
            if not entry.get("media_cleaned"):
                entry["media_cleaned"] = True
                entry["media_cleaned_at"] = cleaned_ids[tid]
                changed = True

    if changed:
        ledger_path.write_text(
            json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return changed


def cleanup_expired_assets(
    *,
    topics_file: Path = Path("topics.json"),
    ledger_file: Path | None = Path(".agents/state/ledger.json"),
    repo: str = DEFAULT_REPO,
    default_tag: str = DEFAULT_RELEASE_TAG,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    now_utc: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete GitHub Release assets for topics posted >= ``retention_days`` ago.

    Safety invariants:
      - Only touches topics with ``status == "posted"``, non-empty ``post_id``,
        and a valid ``published_at`` timestamp.
      - Never deletes pending, failed, or unconfirmed topics.
      - Only deletes assets hosted on ``repo`` (prevents touching unrelated repos).
    """
    if retention_days < 0:
        raise ValueError(f"retention_days must be >= 0 (got {retention_days}).")

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = now - timedelta(days=retention_days)

    data = json.loads(topics_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise ValueError(f"Invalid topics file structure: {topics_file}")

    cleaned_topics: list[dict[str, Any]] = []
    skipped_recent: list[str] = []
    errors: list[str] = []
    cleaned_timestamps: dict[str, str] = {}
    topics_modified = False

    for topic in data["topics"]:
        if not isinstance(topic, dict):
            continue
        tid = str(topic.get("id") or "").strip()
        if topic.get("status") != "posted":
            continue
        if not str(topic.get("post_id") or "").strip():
            continue
        if topic.get("media_cleaned") is True:
            continue

        published_dt = _parse_utc_timestamp(str(topic.get("published_at") or ""))
        if published_dt is None:
            continue

        assets = [
            item
            for item in _collect_topic_release_assets(topic, repo, default_tag)
            if item[0].lower() == repo.strip().lower()
        ]
        if not assets:
            continue

        if published_dt > cutoff:
            skipped_recent.append(tid)
            continue

        if dry_run:
            cleaned_topics.append(
                {
                    "id": tid,
                    "published_at": topic.get("published_at"),
                    "assets": [f"{t}/{a}" for _, t, a in assets],
                    "action": "would_delete",
                }
            )
            continue

        topic_failed = False
        asset_results: list[dict[str, str]] = []
        for asset_repo, asset_tag, asset_name in assets:
            try:
                outcome = delete_asset(asset_name, repo=asset_repo, tag=asset_tag)
                asset_results.append(
                    {"tag": asset_tag, "asset": asset_name, "result": outcome}
                )
            except RuntimeError as exc:
                errors.append(f"Topic {tid} ({asset_tag}/{asset_name}): {exc}")
                topic_failed = True

        if not topic_failed:
            cleaned_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            topic["media_cleaned"] = True
            topic["media_cleaned_at"] = cleaned_at
            topics_modified = True
            cleaned_timestamps[tid] = cleaned_at
            cleaned_topics.append(
                {
                    "id": tid,
                    "published_at": topic.get("published_at"),
                    "assets": asset_results,
                    "cleaned_at": cleaned_at,
                }
            )

    if topics_modified and not dry_run:
        topics_file.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        if ledger_file is not None:
            _sync_ledger_cleaned(ledger_file, cleaned_timestamps)

    return {
        "repo": repo,
        "retention_days": retention_days,
        "dry_run": dry_run,
        "cleaned_count": len(cleaned_topics),
        "cleaned": cleaned_topics,
        "skipped_recent": skipped_recent,
        "errors": errors,
        "topics_modified": topics_modified,
    }


def stage_topic_to_release(
    *,
    topics_file: Path = Path("topics.json"),
    repo: str = DEFAULT_REPO,
    tag: str = DEFAULT_RELEASE_TAG,
    topic_id: str | None = None,
    repo_root: Path | None = None,
    remove_local: bool = False,
) -> dict[str, Any]:
    """Upload a pending topic's local image_path to GitHub Releases and swap topics.json to the URL.

    Used by ``auto-merge-bot-pr.yml`` before squash-merging so image binaries never
    enter ``main``'s Git history while ``Bot PR Check`` still validates the real JPEG pixels.
    """
    root = (repo_root or topics_file.resolve().parent).resolve()
    data = json.loads(topics_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise ValueError(f"Invalid topics file structure: {topics_file}")

    target: dict[str, Any] | None = None
    candidates = [t for t in data["topics"] if isinstance(t, dict) and t.get("status") == "pending"]
    if topic_id:
        for t in candidates:
            if str(t.get("id") or "").strip() == topic_id:
                target = t
                break
    else:
        for t in reversed(candidates):
            if str(t.get("image_path") or "").strip() and not str(t.get("image_url") or "").strip():
                target = t
                break

    if target is None:
        return {"staged": False, "reason": "no_local_pending_topic"}

    tid = str(target.get("id") or "").strip()
    media_type = str(target.get("media_type") or "IMAGE").strip().upper()
    if media_type == "REELS":
        return {"staged": False, "topic_id": tid, "reason": "reels_already_remote"}

    existing_url = str(target.get("image_url") or "").strip()
    if existing_url.startswith("https://"):
        return {"staged": False, "topic_id": tid, "reason": "already_has_image_url"}

    rel_img = str(target.get("image_path") or "").strip()
    if not rel_img:
        return {"staged": False, "topic_id": tid, "reason": "no_local_image_path"}

    local_path = Path(rel_img)
    abs_path = local_path if local_path.is_absolute() else (root / local_path)
    if not abs_path.is_file():
        raise FileNotFoundError(f"Local image not found for staging topic {tid!r}: {abs_path}")

    ext = abs_path.suffix.lower() or ".jpg"
    asset_name = f"{tid}{ext}"
    uploaded = upload_asset(abs_path, repo=repo, tag=tag, asset_name=asset_name)

    target.setdefault("media_type", "IMAGE")
    target["image_url"] = uploaded["download_url"]
    target["image_path"] = ""
    target["release_tag"] = uploaded["release_tag"]
    target["release_asset"] = uploaded["asset_name"]
    target["media_cleaned"] = False
    target["media_cleaned_at"] = None

    topics_file.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    removed_local = False
    if remove_local and abs_path.is_file():
        abs_path.unlink()
        removed_local = True

    return {
        "staged": True,
        "topic_id": tid,
        "release_tag": uploaded["release_tag"],
        "asset_name": uploaded["asset_name"],
        "download_url": uploaded["download_url"],
        "removed_local": removed_local,
        "local_path": rel_img,
    }


def _write_github_output(output_path: Path, values: dict[str, str]) -> None:
    lines = [
        f"{k}={str(v).replace(chr(13), ' ').replace(chr(10), ' ')}\n"
        for k, v in values.items()
    ]
    with output_path.open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stage Instagram media on a GitHub Release and auto-delete expired assets."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ensure = sub.add_parser("ensure", help="Create the staging GitHub Release if missing.")
    p_ensure.add_argument("--repo", default=DEFAULT_REPO)
    p_ensure.add_argument("--tag", default=DEFAULT_RELEASE_TAG)

    p_upload = sub.add_parser("upload", help="Upload a media file to the staging GitHub Release.")
    p_upload.add_argument("--file", dest="file_path", type=Path, required=True)
    p_upload.add_argument("--asset-name", default=None)
    p_upload.add_argument("--repo", default=DEFAULT_REPO)
    p_upload.add_argument("--tag", default=DEFAULT_RELEASE_TAG)
    p_upload.add_argument("--github-output", type=Path, default=None)

    p_delete = sub.add_parser("delete", help="Delete a specific release asset.")
    p_delete.add_argument("--asset-name", required=True)
    p_delete.add_argument("--repo", default=DEFAULT_REPO)
    p_delete.add_argument("--tag", default=DEFAULT_RELEASE_TAG)

    p_stage = sub.add_parser(
        "stage-topic",
        help="Upload a pending topic's local image_path to GitHub Releases and update topics.json.",
    )
    p_stage.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    p_stage.add_argument("--repo", default=DEFAULT_REPO)
    p_stage.add_argument("--tag", default=DEFAULT_RELEASE_TAG)
    p_stage.add_argument("--topic-id", default=None)
    p_stage.add_argument("--repo-root", type=Path, default=None)
    p_stage.add_argument("--remove-local", action="store_true")
    p_stage.add_argument("--github-output", type=Path, default=None)

    p_cleanup = sub.add_parser(
        "cleanup",
        help="Auto-delete release assets for topics published >= retention-days ago.",
    )
    p_cleanup.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    p_cleanup.add_argument("--ledger-file", type=Path, default=Path(".agents/state/ledger.json"))
    p_cleanup.add_argument("--repo", default=DEFAULT_REPO)
    p_cleanup.add_argument("--tag", default=DEFAULT_RELEASE_TAG)
    p_cleanup.add_argument("--retention-days", type=int, default=DEFAULT_RETENTION_DAYS)
    p_cleanup.add_argument("--dry-run", action="store_true")
    p_cleanup.add_argument("--github-output", type=Path, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "ensure":
            created = ensure_release(repo=args.repo, tag=args.tag)
            print(json.dumps({"repo": args.repo, "tag": args.tag, "created": created}, indent=2))
            return 0

        if args.command == "upload":
            info = upload_asset(
                args.file_path,
                repo=args.repo,
                tag=args.tag,
                asset_name=args.asset_name,
            )
            if args.github_output is not None:
                _write_github_output(
                    args.github_output,
                    {
                        "release_tag": info["release_tag"],
                        "asset_name": info["asset_name"],
                        "download_url": info["download_url"],
                    },
                )
            print(json.dumps(info, indent=2))
            return 0

        if args.command == "delete":
            outcome = delete_asset(args.asset_name, repo=args.repo, tag=args.tag)
            print(
                json.dumps(
                    {
                        "repo": args.repo,
                        "tag": args.tag,
                        "asset_name": args.asset_name,
                        "result": outcome,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "stage-topic":
            summary = stage_topic_to_release(
                topics_file=args.topics_file,
                repo=args.repo,
                tag=args.tag,
                topic_id=args.topic_id,
                repo_root=args.repo_root,
                remove_local=args.remove_local,
            )
            if args.github_output is not None:
                _write_github_output(
                    args.github_output,
                    {
                        "staged": "true" if summary.get("staged") else "false",
                        "topic_id": str(summary.get("topic_id") or ""),
                        "download_url": str(summary.get("download_url") or ""),
                        "asset_name": str(summary.get("asset_name") or ""),
                    },
                )
            print(json.dumps(summary, indent=2))
            return 0

        if args.command == "cleanup":
            summary = cleanup_expired_assets(
                topics_file=args.topics_file,
                ledger_file=args.ledger_file,
                repo=args.repo,
                default_tag=args.tag,
                retention_days=args.retention_days,
                dry_run=args.dry_run,
            )
            if args.github_output is not None:
                _write_github_output(
                    args.github_output,
                    {
                        "cleaned_count": str(summary["cleaned_count"]),
                        "topics_modified": "true" if summary["topics_modified"] else "false",
                    },
                )
            print(json.dumps(summary, indent=2))
            return 1 if summary["errors"] else 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Error in release_media.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
