# Media Folders (`@thekisanstore`)

- **`media/inbox/`** — Upload any real store, product, or festival photo here from **GitHub Mobile** (`.jpg`, `.jpeg`, `.png`, or `.webp`). On the very next **7:30 AM IST** run, the daily automation picks it up first, designs a crisp branded **`1080×1350` (4:5 portrait)** post around it, writes the Hinglish caption + `alt_text` + `first_comment`, and records the filename in `.agents/state/ledger.json` so it isn't reused.
- **`media/posts/`** — Final composed `1080×1350` baseline sRGB JPEGs produced by `scripts/compose_post.py` for scheduled posts (referenced by `topics.json`). Do not edit or delete posted images here.
- **`media/generated/`** — Optional temporary/auto-normalized assets created by `publish_ig.py` for manual fallback runs.
