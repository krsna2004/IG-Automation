# IG-Automation — The Kisan Store (`@thekisanstore`)

Zero-cost, mobile-manageable daily Instagram auto-poster running on **GitHub Actions** and the **Meta Instagram Graph API (`v26.0`)**.

## How It Works

Every day at **10:00 AM IST** (`cron: '30 4 * * *'`), `.github/workflows/daily_post.yml`:

1. Picks the first `"status": "pending"` item from [`topics.json`](topics.json).
2. Resolves the caption (uses `caption` from `topics.json`, optional `GEMINI_API_KEY` secret, or a clean fallback template).
3. Resolves the image:
   - Uses `image_url` if it is a public `https://` JPEG URL.
   - Otherwise checks `media/<topic-id>.{jpg,jpeg,png,webp}` (or `image_path` in `topics.json`). Non-JPEG, oversized, or wrong-aspect-ratio files are auto-converted and cropped to an Instagram-compliant sRGB baseline JPEG in `media/generated/<topic-id>.jpg`.
   - Otherwise auto-generates a branded `1080×1080` JPEG card for **The Kisan Store** (or uses optional `HF_TOKEN` + `image_prompt`).
4. Commits any newly generated/normalized image so Meta receives an immutable commit-SHA `raw.githubusercontent.com` URL.
5. Validates the public URL is HTTP `200`, `image/jpeg`, and ≤ 8 MB, then publishes via `POST /{ig-user-id}/media` and `POST /{ig-user-id}/media_publish`.
6. Marks the topic `"status": "posted"` in `topics.json` with `post_id`, `media_id`, `published_at`, `image_url`, and final `caption`, and commits it back.

## Managing From GitHub Mobile

### Add new post topics
Edit `topics.json` in the GitHub Mobile app and add an entry to `"topics"`:

```json
{
  "id": "kisan-004",
  "title": "Drip Irrigation Saves Water",
  "category": "Water Management",
  "caption": "Optional caption (leave blank to auto-generate).",
  "image_prompt": "Optional prompt for HF_TOKEN image generation.",
  "image_url": "",
  "status": "pending",
  "published_at": null,
  "media_id": null
}
```

### Add your own images (optional)
Upload a photo named `media/<topic-id>.jpg` (or `.png` / `.webp`) in GitHub Mobile. See [`media/README.md`](media/README.md) for details.

### Run manually or preview (`dry_run`)
In GitHub Mobile: **Actions → Daily Instagram Auto-Post → Run workflow**:
- `mode`: `topics` (default queue) or `manual` (custom URL/caption; defaults to `test.jpg`).
- `dry_run`: check `true` to validate and preview without posting or committing.

## Repository Secrets

Required:
- `IG_USER_ID` — Numeric Instagram Professional account ID.
- `IG_ACCESS_TOKEN` — 60-day long-lived Meta access token. **Remember to refresh this secret before it expires every 60 days** (otherwise scheduled runs will fail with an OAuth error).

Optional:
- `GEMINI_API_KEY` — Generates captions when a topic's `caption` is blank.
- `HF_TOKEN` — Generates images from `image_prompt` via Hugging Face Inference Router before falling back to the branded Pillow card.
- `IG_GRAPH_API_VERSION` / `IG_GRAPH_API_HOST` — Override API version (`v26.0` default) or host auto-detection (`graph.instagram.com` for `IGAA`/`IGQV` tokens, `graph.facebook.com` otherwise).

## Local CLI & Tests

```bash
pip install -r requirements.txt

# Dry-run next pending topic
python publish_ig.py --topics-file topics.json --prepare-only
python publish_ig.py --topics-file topics.json --dry-run

# Direct mode (supports flags or positional args)
python publish_ig.py --image-url "https://example.com/photo.jpg" --caption "Hello" --dry-run

# Unit tests
python -m unittest discover -s tests -v
```