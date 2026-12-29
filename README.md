# IG-Automation — The Kisan Store (`@thekisanstore`)

Self-running daily Instagram automation for **The Kisan Store** (`thekisanstore.in`, Astawan, Kumher, Bharatpur) using **Antigravity** + **GitHub Actions** + **Meta Instagram Graph API (`v26.0`)**.

## Daily Hands-Free Flow

1. **7:30 AM IST — Antigravity Scheduled Run** (`.agents/skills/daily-ig-post/SKILL.md`):
   - Plans today's post via `scripts/plan_next_post.py` (idempotent per IST date, rotates across 5 content pillars: `store_products`, `machinery_tips`, `plumbing_guides`, `farming_tips`, `festivals_promos`).
   - Visual source priority:
     1. Unprocessed owner photos dropped into `media/inbox/`.
     2. Real store/product photos from `krsna2004/Kisan-Store` (rotated every few posts, alongside promoting newly published `thekisanstore.in` guides/schemes).
     3. Clean text-free photorealistic 3:4 AI visuals.
   - Overlays exact official **The Kisan Store** branding via `scripts/compose_post.py` into a **`1080×1350` (4:5 portrait)** baseline sRGB JPEG (`KH` red/gold mark, headline, location, `thekisanstore.in`, `+91 96675 40112`, `@thekisanstore`).
   - Writes Hinglish `caption` + hashtags, descriptive English `alt_text` (`≤ 1,000` chars), and `first_comment` (address, phone, website, local hashtags) into `topics.json` and `.agents/state/ledger.json`.
   - Validates with `scripts/bot_guard.py`, pushes a `bot/ig-YYYY-MM-DD-<slug>` branch, and opens a PR to `main`.
2. **Immediately on PR — `Bot PR Check`** (`.github/workflows/bot-pr-check.yml`):
   - Read-only checks: runs unit tests, validates `topics.json` schema/brand guardrails, enforces the `bot/*` file allowlist (no deletions, max 1 new topic), and verifies exact `1080×1350` JPEG specs.
3. **On Check Pass — `Auto-Merge Bot Post PR`** (`.github/workflows/auto-merge-bot-pr.yml`):
   - Re-verifies with `main`'s copy of `scripts/bot_guard.py` and squash-merges `bot/*` PRs while repository variable `AUTO_PUBLISH_ENABLED` is `"true"`.
4. **10:00 AM IST — `Daily Instagram Auto-Post`** (`.github/workflows/daily_post.yml`):
   - Publishes today's pending post (`image_url`, `caption`, native `alt_text`) to `@thekisanstore` via Meta Graph API `v26.0`, posts the `first_comment` (non-fatal if comment scope is missing), marks `"status": "posted"` in `topics.json` and `.agents/state/ledger.json`, and commits back to `main`.

## Managing From GitHub Mobile

- **Pause / Resume automation:** Set repo variable **`AUTO_PUBLISH_ENABLED`** (**Settings → Secrets and variables → Actions → Variables**) to `false` to pause auto-merging and scheduled 10:00 AM IST posts, or `true` to resume. Manual `workflow_dispatch` runs always execute.
- **Upload your own photo:** Upload any `.jpg`/`.png`/`.webp` to `media/inbox/`. The next 7:30 AM IST run automatically builds a branded 4:5 post around it.
- **Manual run / dry-run preview:** **Actions → Daily Instagram Auto-Post → Run workflow** (`mode`: `topics` or `manual`, `dry_run`: `true`/`false`).

## Secrets & Permissions

Required secrets:
- `IG_USER_ID` — Numeric Instagram Professional account ID.
- `IG_ACCESS_TOKEN` — 60-day long-lived Meta token (**refresh before expiration**).
  - Needs `instagram_basic` + `instagram_content_publish` for publishing posts & `alt_text`.
  - Add **`instagram_manage_comments`** (Facebook Login) or **`instagram_business_manage_comments`** (Instagram Login) for automatic first comments. If missing, posts still publish cleanly and log a warning.

Optional secrets: `GEMINI_API_KEY`, `HF_TOKEN`, `IG_GRAPH_API_VERSION`, `IG_GRAPH_API_HOST`.

## Local Scripts & Tests

```bash
pip install -r requirements.txt

# Plan next post (skip remote GitHub lookup with --no-remote)
python scripts/plan_next_post.py

# Compose a branded 1080x1350 (4:5) JPEG post
python scripts/compose_post.py --background photo.jpg --headline "Your Headline" --category "STORE UPDATE" --output media/posts/sample.jpg

# Validate topics.json or a bot/* PR diff
python scripts/bot_guard.py --topics-only

# Run unit tests
python -m unittest discover -s tests -v
```