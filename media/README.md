# Prepared Media Folder

Upload post images here from GitHub Mobile (or desktop) using the topic's `id` from `topics.json`:

- Example: for `"id": "kisan-001"`, upload `media/kisan-001.jpg` (or `.png` / `.webp`).
- Any PNG/WebP or oversized/wrong-ratio image is automatically converted and cropped to an Instagram-compliant sRGB baseline JPEG (width `320`–`1440` px, aspect ratio `4:5`–`1.91:1`, ≤ 8 MB) and saved under `media/generated/<topic-id>.jpg`.
- Alternatively, paste a public HTTPS JPEG URL directly into the topic's `"image_url"` field in `topics.json`.
- If neither `"image_url"` nor a file in `media/` is provided for a `"pending"` topic, the daily workflow automatically creates a branded `1080×1080` JPEG card for **The Kisan Store** (and can optionally use `HF_TOKEN` or `GEMINI_API_KEY` secrets if configured).
