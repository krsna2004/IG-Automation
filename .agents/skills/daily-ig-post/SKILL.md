---
name: daily-ig-post
description: Unattended daily Instagram post designer and publisher for The Kisan Store (@thekisanstore). Plans today's topic, creates a 1080x1350 (4:5) branded visual, writes Hinglish caption + alt_text + first_comment, validates with bot_guard.py, and opens a bot/* PR for auto-merge and 10:00 AM IST publishing.
---

# Daily Instagram Post Runbook (`@thekisanstore`)

This is an unattended scheduled run (7:30 AM IST daily). Never ask the user a question or wait for confirmation. Never push directly to `main`, never merge PRs manually, and never delete files.

## Prerequisites
- Always run shell commands with `Cwd: /home/antigravity/krsna2004/IG-Automation`.
- Use `.venv/bin/python` if present; otherwise ensure `Pillow`, `requests`, and `python-dotenv` are available (`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` or `python3 -m pip install -r requirements.txt`).
- Follow all rules in `AGENTS.md`.

## Steps

1. **Sync `main` and plan today's post:**
   ```bash
   git switch main && git pull --ff-only
   .venv/bin/python scripts/plan_next_post.py
   ```
   - If the working tree is dirty or `git pull` fails, report clearly and stop.
   - If JSON output has `"status": "ALREADY_QUEUED"`, print one concise line saying today's post is already queued/posted and stop.

2. **Create the clean background image:**
   Pick `visual_source` from the planner JSON (`inbox_photo` > `kisan_store_photo` > `ai_generated`):
   - **`inbox_photo`**: use the path returned in `inbox_file` (do not delete or modify the inbox file).
   - **`kisan_store_photo`**: fetch the raw file from `krsna2004/Kisan-Store` via `gh api`:
     ```bash
     gh api "repos/krsna2004/Kisan-Store/contents/<kisan_store_photo>" --jq .content | base64 -d > /tmp/raw_bg.jpg
     ```
     If download fails, fall back cleanly to `ai_generated`.
   - **`ai_generated`**: call `generate_image` with `AspectRatio: "3:4"` for a sharp, photorealistic commercial scene relevant to today's pillar and Indian/Rajasthan rural hardware & agriculture. Explicitly instruct: **NO text, NO letters, NO logos, NO watermarks, NO phone numbers**, clean visual space in the top 15% and bottom 35% for overlaid typography.

3. **Composite the branded `1080×1350` (4:5) JPEG:**
   Choose `style="hero"` (full-bleed photo with dark gradient scrims) or `style="editorial"` (light framed card, great for real store photos & guides). Run:
   ```bash
   .venv/bin/python scripts/compose_post.py \
     --background "<raw-bg-path>" \
     --headline "<short punchy English/Hinglish headline, 3-7 words>" \
     --subheadline "<concise 1-line supporting tip or value prop>" \
     --category "<SHORT UPPERCASE PILLAR TAG>" \
     --cta-badge "<optional gold pill, e.g. GENUINE QUALITY or NEW GUIDE ON THEKISANSTORE.IN>" \
     --style hero \
     --output "media/posts/<suggested_id>.jpg"
   ```
   Remove `/tmp/raw_bg.jpg` if created.

4. **Visually inspect the final JPEG:**
   Open `media/posts/<suggested_id>.jpg` with `view_file`. Verify:
   - Crisp `KH` mark, `"The Kisan Store"`, official footer (`Astawan, Kumher, Bharatpur`, `thekisanstore.in`, `+91 96675 40112`, `@thekisanstore`).
   - Strong text contrast, zero clipping/overflow, and no garbled AI text in the background.
   - If anything looks off, adjust `--headline`, `--subheadline`, or `--style` and re-run step 3 once.

5. **Write copy & queue into `topics.json` + `.agents/state/ledger.json`:**
   - **Hinglish `caption`** (`≤ 2,200` chars, 10–15 relevant hashtags including `#TheKisanStore`, `#Bharatpur`, `#Kumher`, `#Astawan`; link to `thekisanstore.in` article URL if `suggested_article` is promoted; always write `"The Kisan Store"` never bare `"Kisan Store"`).
   - **English `alt_text`** (`150–450` chars, `≤ 1,000` chars): clear visual description for accessibility + store name & context.
   - **`first_comment`** (`≤ 2,200` chars): store address (`RJ SH 44, Kumher-Nadbai Road, Astawan, Kumher, Bharatpur 321201`), Phone/WhatsApp `+91 96675 40112`, website `thekisanstore.in`, plus 5–8 local/category hashtags.
   - Run:
     ```bash
     .venv/bin/python scripts/queue_post.py \
       --id "<suggested_id>" \
       --date "<date>" \
       --pillar "<pillar>" \
       --title "<title>" \
       --category "<category>" \
       --caption "<caption text>" \
       --alt-text "<alt text>" \
       --first-comment "<first comment>" \
       --image-path "media/posts/<suggested_id>.jpg" \
       --visual-source "<visual_source>" \
       --source-ref "<inbox filename or kisan_store_photo path if used>" \
       --promoted-article "<article url if promoted>"
     ```

6. **Validate, commit on `bot/*` branch, push & open PR:**
   ```bash
   BRANCH="bot/ig-<suggested_id>"
   git checkout -b "$BRANCH"
   git add -- topics.json .agents/state/ledger.json "media/posts/<suggested_id>.jpg"
   git commit -m "Queue daily Instagram post: <suggested_id>"
   .venv/bin/python scripts/bot_guard.py --base origin/main --head HEAD --branch "$BRANCH"
   git push -u origin "$BRANCH"
   ```
   Open PR (separate command):
   ```bash
   gh pr create -R krsna2004/IG-Automation --base main --head "$BRANCH" \
     --title "Daily IG post: <title> (<date>)" \
     --body "Automated daily Instagram post queued for 10:00 AM IST publishing on @thekisanstore."
   ```
   (If GraphQL returns HTTP 403, fall back to REST `gh api -X POST repos/krsna2004/IG-Automation/pulls -f title=... -f body=... -f head="$BRANCH" -f base=main`.)

   Wait: do NOT merge the PR manually — `Auto-Merge Bot Post PR` handles merging automatically once `Bot PR Check` passes (it also uploads `media/posts/<suggested_id>.jpg` to the `media-staging` GitHub Release and strips the JPEG before squash-merging so `main` stays lightweight; `Daily Instagram Auto-Post` then auto-deletes the Release asset 7 days after publishing).

7. **Report and stop:**
   Output one concise summary line: date, pillar, visual source, title, and PR link. Do not re-open or re-read files after opening the PR.
