# IG-Automation — The Kisan Store (`@thekisanstore`)

Self-running daily Instagram automation for **The Kisan Store** (`thekisanstore.in`, Astawan, Kumher, Bharatpur) supporting **Image Posts** and **Reels**, using **Antigravity** + **GitHub Actions** + **GitHub Releases Media Staging (7-day auto-delete)** + **Meta Instagram Graph API (`v26.0`)**.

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
   - Read-only checks: runs unit tests, validates `topics.json` schema/brand guardrails, enforces the `bot/*` file allowlist (no deletions, max 1 new topic, never allows video binaries in Git), and verifies exact `1080×1350` JPEG specs.
3. **On Check Pass — `Auto-Merge Bot Post PR`** (`.github/workflows/auto-merge-bot-pr.yml`):
   - Re-verifies with `main`'s copy of `scripts/bot_guard.py`.
   - **Moves the JPEG out of Git onto the `media-staging` GitHub Release** via `scripts/release_media.py stage-topic --remove-local`, swaps `topics.json` to the Release URL, and squash-merges `bot/*` (deleting the branch) while repository variable `AUTO_PUBLISH_ENABLED` is `"true"`.
   - Result: **`main` stays tiny forever — binary images and videos never bloat Git history.**
4. **10:00 AM IST — `Daily Instagram Auto-Post`** (`.github/workflows/daily_post.yml`):
   - Publishes today's pending **Image Post** (`IMAGE`) or **Reel** (`REELS`) to `@thekisanstore` via Meta Graph API `v26.0`, posts the `first_comment` (non-fatal if comment scope is missing), marks `"status": "posted"` in `topics.json` and `.agents/state/ledger.json`.
   - **Auto-deletes expired staged media:** automatically deletes any `media-staging` GitHub Release asset (`.jpg`, `.mp4`, `.mov`, cover `.jpg`) whose topic was confirmed `"posted"` **7 or more days ago**, marking `"media_cleaned": true` in `topics.json` and `.agents/state/ledger.json`.

## Publishing Reels (Zero Git Bloat + 7-Day Auto-Delete)

Never commit `.mp4`/`.mov` files to Git. Instead, stage them on the **`media-staging`** GitHub Release (supports files up to 2 GB each; Instagram Reels Graph API limit is 300 MB):

1. **Upload your Reel video** (and optional JPEG cover) to the **`media-staging`** Release:
   - **From GitHub Web / Mobile:** Open **Releases → Instagram Media Staging (`media-staging`) → Edit → Attach binaries**, drag/select `my-reel.mp4` (e.g. `2027-01-05-pump-demo.mp4`), and click **Update release**.
   - **From CLI:**
     ```bash
     python scripts/release_media.py upload --file path/to/reel.mp4 --asset-name 2027-01-05-pump-demo.mp4
     ```
   - Its public download URL is:
     `https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-05-pump-demo.mp4`
2. **Publish immediately OR schedule for 10:00 AM IST:**
   - **Immediate (GitHub Mobile):** **Actions → Daily Instagram Auto-Post → Run workflow** → set `mode: manual`, `media_type: REELS`, paste `video_url` + `caption` (and optional `cover_url`).
   - **Scheduled in `topics.json` (with 7-day auto-delete):**
     ```bash
     python scripts/queue_post.py \
       --id "2027-01-05-pump-demo" \
       --date "2027-01-05" \
       --media-type REELS \
       --pillar store_products \
       --title "Heavy Duty Submersible Pump Demo" \
       --category "STORE DEMO" \
       --caption "Your Hinglish Reel caption... #TheKisanStore #Bharatpur" \
       --first-comment "Visit The Kisan Store, Astawan, Kumher, Bharatpur | +91 96675 40112" \
       --video-url "https://github.com/krsna2004/IG-Automation/releases/download/media-staging/2027-01-05-pump-demo.mp4" \
       --visual-source reel_video
     ```
   - Once published, the `.mp4` (and cover `.jpg` if used) is **automatically deleted from `media-staging` 7 days later**.

## Managing From GitHub Mobile

- **Pause / Resume automation:** Set repo variable **`AUTO_PUBLISH_ENABLED`** (**Settings → Secrets and variables → Actions → Variables**) to `false` to pause auto-merging and scheduled 10:00 AM IST posts, or `true` to resume. Manual `workflow_dispatch` runs always execute.
- **Upload your own photo:** Upload any `.jpg`/`.png`/`.webp` to `media/inbox/`. The next 7:30 AM IST run automatically builds a branded 4:5 post around it.
- **Manual run / dry-run / immediate cleanup:** **Actions → Daily Instagram Auto-Post → Run workflow**:
  - `mode: topics` — run today's queued Post/Reel + 7-day auto-cleanup.
  - `mode: manual` — publish a one-off `IMAGE` or `REELS` URL immediately.
  - `mode: cleanup` — run Release asset cleanup on demand (set `retention_days: 0` to delete all already-published Release assets immediately, or `dry_run: true` to preview).

## Secrets & Permissions

Required secrets:
- `IG_USER_ID` — Numeric Instagram Professional account ID.
- `IG_ACCESS_TOKEN` — 60-day long-lived Meta token (**refresh before expiration**).
  - Needs `instagram_basic` + `instagram_content_publish` for publishing Posts, Reels, & `alt_text`.
  - Add **`instagram_manage_comments`** (Facebook Login) or **`instagram_business_manage_comments`** (Instagram Login) for automatic first comments. If missing, posts/Reels still publish cleanly and log a warning.

Optional secrets: `GEMINI_API_KEY`, `HF_TOKEN`, `IG_GRAPH_API_VERSION`, `IG_GRAPH_API_HOST`.

## Local Scripts & Tests

```bash
pip install -r requirements.txt

# Plan next post (skip remote GitHub lookup with --no-remote)
python scripts/plan_next_post.py

# Compose a branded 1080x1350 (4:5) JPEG post
python scripts/compose_post.py --background photo.jpg --headline "Your Headline" --category "STORE UPDATE" --output media/posts/sample.jpg

# Preview expired GitHub Release assets ready for 7-day auto-delete
python scripts/release_media.py cleanup --retention-days 7 --dry-run

# Validate topics.json or a bot/* PR diff
python scripts/bot_guard.py --topics-only

# Run unit tests
python -m unittest discover -s tests -v
```