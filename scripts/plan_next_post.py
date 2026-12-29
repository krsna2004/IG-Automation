#!/usr/bin/env python3
"""Plan the next daily Instagram post for The Kisan Store (@thekisanstore).

Inspects:
  - topics.json (idempotency check for today's IST date)
  - .agents/state/ledger.json (rotation history, used inbox files & photos, promoted articles)
  - media/inbox/ (priority owner-uploaded photos)
  - krsna2004/Kisan-Store via read-only `gh api` (recent guides/schemes & real store photos)
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

IST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
ALLOWED_PILLARS = (
    "store_products",
    "machinery_tips",
    "plumbing_guides",
    "farming_tips",
    "festivals_promos",
)
SUPPORTED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
KISAN_STORE_REPO = "krsna2004/Kisan-Store"

# Major Indian & Rajasthan festivals / observances (YYYY-MM-DD) for seasonal post priority.
FESTIVAL_DATES: dict[str, str] = {
    "2026-12-25": "Christmas",
    "2026-12-31": "New Year's Eve",
    "2027-01-01": "New Year's Day",
    "2027-01-13": "Lohri",
    "2027-01-14": "Makar Sankranti",
    "2027-01-26": "Republic Day",
    "2027-02-12": "Basant Panchami",
    "2027-03-06": "Maha Shivratri",
    "2027-03-22": "Holika Dahan / Holi Eve",
    "2027-03-23": "Holi",
    "2027-03-30": "Rajasthan Foundation Day",
    "2027-04-08": "Gangaur",
    "2027-04-15": "Ram Navami",
    "2027-05-09": "Akshaya Tritiya",
    "2027-08-15": "Independence Day",
    "2027-08-17": "Raksha Bandhan",
    "2027-08-25": "Janmashtami",
    "2027-09-04": "Ganesh Chaturthi",
    "2027-10-02": "Gandhi Jayanti",
    "2027-10-09": "Dussehra",
    "2027-10-29": "Diwali",
    "2027-11-10": "Dev Uthani Ekadashi",
    "2027-12-25": "Christmas",
}


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return dict(default)
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else dict(default)


def _gh_api_json(endpoint: str) -> Any | None:
    try:
        proc = subprocess.run(
            ["gh", "api", endpoint],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _fetch_kisan_store_articles(promoted_articles: set[str]) -> list[dict[str, str]]:
    """Discover recently published articles from krsna2004/Kisan-Store not yet promoted."""
    payload = _gh_api_json(f"repos/{KISAN_STORE_REPO}/contents/.agents/state/ledger.json")
    if not isinstance(payload, dict) or not payload.get("content"):
        return []
    try:
        raw = base64.b64decode(payload["content"]).decode("utf-8")
        store_ledger = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []

    articles: list[dict[str, str]] = []
    # Support both list-of-articles and dict-with-entries shapes gracefully.
    candidates: list[dict[str, Any]] = []
    if isinstance(store_ledger, list):
        candidates = [c for c in store_ledger if isinstance(c, dict)]
    elif isinstance(store_ledger, dict):
        for key in ("articles", "entries", "published", "items"):
            val = store_ledger.get(key)
            if isinstance(val, list):
                candidates.extend(c for c in val if isinstance(c, dict))
            elif isinstance(val, dict):
                candidates.extend(c for c in val.values() if isinstance(c, dict))
        if not candidates:
            for val in store_ledger.values():
                if isinstance(val, dict) and (val.get("url") or val.get("slug") or val.get("title")):
                    candidates.append(val)

    for entry in candidates:
        status = str(entry.get("status") or "").lower()
        if status and status not in ("published", "live", "merged", "done"):
            continue
        url = str(entry.get("url") or entry.get("live_url") or "").strip()
        slug = str(entry.get("slug") or "").strip()
        category = str(entry.get("category") or entry.get("stream") or "").strip()
        title = str(entry.get("title") or slug.replace("-", " ").title()).strip()
        if not url and slug:
            prefix = "schemes" if "scheme" in category.lower() else ("astawan" if "astawan" in category.lower() else "blog")
            url = f"https://thekisanstore.in/{prefix}/{slug}/"
        if not url or url in promoted_articles or slug in promoted_articles:
            continue
        articles.append(
            {
                "title": title,
                "url": url,
                "slug": slug,
                "category": category,
                "date": str(entry.get("date") or entry.get("published_at") or ""),
            }
        )

    articles.sort(key=lambda a: a["date"], reverse=True)
    return articles[:5]


def _fetch_kisan_store_photos(used_photos: set[str]) -> list[str]:
    """List real store photos from krsna2004/Kisan-Store gallery & homepage assets."""
    tree = _gh_api_json(f"repos/{KISAN_STORE_REPO}/git/trees/main?recursive=1")
    if not isinstance(tree, dict):
        return []
    paths: list[str] = []
    for node in tree.get("tree", []):
        if not isinstance(node, dict) or node.get("type") != "blob":
            continue
        path = str(node.get("path") or "")
        if not path.startswith(("assets/gallery/store-images/", "assets/homepage-top/")):
            continue
        if not path.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        if "computer" in path.lower():
            # Prefer mobile/portrait-friendly or standard store photos over wide desktop crops
            continue
        paths.append(path)

    unused = [p for p in paths if p not in used_photos]
    return unused or paths


def choose_pillar(
    posts_history: list[dict[str, Any]],
    today_ist: str,
) -> tuple[str, str | None]:
    """Select today's content pillar using LRU rotation with festival awareness."""
    # Check if today or tomorrow is a major festival
    tomorrow_ist = (
        datetime.strptime(today_ist, "%Y-%m-%d") + timedelta(days=1)
    ).strftime("%Y-%m-%d")
    festival = FESTIVAL_DATES.get(today_ist) or (
        f"{FESTIVAL_DATES[tomorrow_ist]} (eve)" if tomorrow_ist in FESTIVAL_DATES else None
    )
    if festival:
        return "festivals_promos", festival

    last_index: dict[str, int] = {p: -1 for p in ALLOWED_PILLARS}
    for idx, entry in enumerate(posts_history):
        pillar = str(entry.get("pillar") or "")
        if pillar in last_index:
            last_index[pillar] = idx

    # Least recently used; tie-break by ALLOWED_PILLARS order
    chosen = min(ALLOWED_PILLARS, key=lambda p: (last_index[p], ALLOWED_PILLARS.index(p)))
    return chosen, None


def find_unprocessed_inbox_files(inbox_dir: Path, used_files: set[str]) -> list[str]:
    if not inbox_dir.is_dir():
        return []
    found: list[str] = []
    for entry in sorted(inbox_dir.iterdir()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        if entry.name not in used_files:
            found.append(entry.name)
    return found


def build_plan(
    *,
    topics_path: Path,
    ledger_path: Path,
    inbox_dir: Path,
    today_ist: str | None = None,
    fetch_remote: bool = True,
) -> dict[str, Any]:
    ist_date = today_ist or datetime.now(IST_TIMEZONE).strftime("%Y-%m-%d")
    topics_data = _load_json(topics_path, {"brand": "The Kisan Store", "topics": []})
    ledger = _load_json(
        ledger_path,
        {
            "version": 1,
            "posts": [],
            "used_inbox_files": [],
            "used_kisan_store_photos": [],
            "promoted_articles": [],
        },
    )

    topics = [t for t in topics_data.get("topics", []) if isinstance(t, dict)]
    for topic in topics:
        if str(topic.get("scheduled_date") or "").strip() == ist_date:
            return {
                "status": "ALREADY_QUEUED",
                "date": ist_date,
                "topic_id": topic.get("id"),
                "topic_status": topic.get("status"),
                "title": topic.get("title"),
            }

    posts_history = [p for p in ledger.get("posts", []) if isinstance(p, dict)]
    used_inbox = {str(x) for x in ledger.get("used_inbox_files", [])}
    used_store_photos = {str(x) for x in ledger.get("used_kisan_store_photos", [])}
    promoted_articles = {str(x) for x in ledger.get("promoted_articles", [])}

    inbox_files = find_unprocessed_inbox_files(inbox_dir, used_inbox)
    pillar, festival = choose_pillar(posts_history, ist_date)

    store_photos: list[str] = []
    articles: list[dict[str, str]] = []
    if fetch_remote:
        store_photos = _fetch_kisan_store_photos(used_store_photos)
        articles = _fetch_kisan_store_articles(promoted_articles)

    suggested_article = articles[0] if articles and pillar in ("plumbing_guides", "farming_tips", "machinery_tips") else (articles[0] if articles else None)

    # Visual source priority: inbox_photo > kisan_store_photo (every 3rd post) > ai_generated
    inbox_file: str | None = None
    kisan_store_photo: str | None = None
    if inbox_files:
        visual_source = "inbox_photo"
        inbox_file = f"media/inbox/{inbox_files[0]}"
    elif store_photos and (len(posts_history) % 3 == 1) and not festival:
        visual_source = "kisan_store_photo"
        kisan_store_photo = store_photos[0]
    else:
        visual_source = "ai_generated"

    recent_titles = [
        str(t.get("title") or "")
        for t in topics[-10:]
        if t.get("title")
    ]

    return {
        "status": "PLAN_READY",
        "date": ist_date,
        "suggested_id": f"{ist_date}-{pillar.replace('_', '-')}",
        "pillar": pillar,
        "festival": festival,
        "visual_source": visual_source,
        "inbox_file": inbox_file,
        "kisan_store_repo": KISAN_STORE_REPO,
        "kisan_store_photo": kisan_store_photo,
        "available_articles": articles,
        "suggested_article": suggested_article,
        "recent_titles": recent_titles,
        "brand_rules": {
            "name": "The Kisan Store",
            "handle": "@thekisanstore",
            "phone": "+91 96675 40112",
            "website": "thekisanstore.in",
            "location": "Astawan, Kumher, Bharatpur",
            "address": "RJ SH 44, Kumher-Nadbai Road, Astawan, Kumher, Bharatpur (Raj. 321201)",
            "format": "1080x1350 (4:5 portrait RGB JPEG)",
            "language": "Short English/Hinglish image headline + Hinglish caption + English alt_text",
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plan today's Instagram post for The Kisan Store.")
    parser.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    parser.add_argument("--ledger-file", type=Path, default=Path(".agents/state/ledger.json"))
    parser.add_argument("--inbox-dir", type=Path, default=Path("media/inbox"))
    parser.add_argument("--date", default=None, help="Override IST date (YYYY-MM-DD).")
    parser.add_argument("--no-remote", action="store_true", help="Skip gh api lookups to Kisan-Store.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    plan = build_plan(
        topics_path=args.topics_file,
        ledger_path=args.ledger_file,
        inbox_dir=args.inbox_dir,
        today_ist=args.date,
        fetch_remote=not args.no_remote,
    )
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
