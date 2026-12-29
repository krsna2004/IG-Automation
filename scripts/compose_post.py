#!/usr/bin/env python3
"""Deterministic 4:5 (1080x1350) branded Instagram post compositor for The Kisan Store.

Mirrors the official visual tokens from krsna2004/Kisan-Store:
  - Colors: #c92a2a -> #b91c1c (brand red), #ffd43b / #facc15 (gold), #141414 (ink), #f8f9fa (light)
  - Mark: asymmetric rounded KH tile with bottom gold stripe
  - Contact: Astawan, Kumher, Bharatpur (RJ SH 44) | thekisanstore.in | +91 96675 40112 | @thekisanstore

All text, brand marks, and contact details are overlaid deterministically via Pillow so
AI-generated backgrounds never misspell phone numbers, URLs, or store names.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1350
TARGET_MAX_JPEG_BYTES = int(7.5 * 1024 * 1024)
MAX_IMAGE_BYTES = 8 * 1024 * 1024

BRAND_NAME = "The Kisan Store"
BRAND_HANDLE = "@thekisanstore"
BRAND_PHONE = "+91 96675 40112"
BRAND_WEBSITE = "thekisanstore.in"
BRAND_LOCATION = "Astawan, Kumher, Bharatpur"
BRAND_ADDRESS_FULL = (
    "RJ SH 44, Kumher-Nadbai Road, Astawan, Kumher, Bharatpur (Raj. 321201)"
)

RED_TOP = (201, 42, 42)     # #c92a2a
RED = (185, 28, 28)         # #b91c1c
GOLD = (255, 212, 59)       # #ffd43b
GOLD_PILL = (250, 204, 21)  # #facc15
INK = (20, 20, 20)          # #141414
WHITE = (255, 255, 255)
CREAM = (248, 249, 250)     # #f8f9fa
MUTED = (110, 110, 115)     # #6e6e73
LINE_LIGHT = (227, 227, 232)

FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)
FONT_CANDIDATES_REGULAR = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)


def _load_font(candidates: tuple[str, ...], size: int) -> Any:
    for font_path in candidates:
        if Path(font_path).is_file():
            return ImageFont.truetype(font_path, size=size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: int,
    max_lines: int | None = None,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if _measure_text(draw, candidate, font)[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if max_lines is not None and len(lines) >= max_lines:
                break

    if max_lines is None or len(lines) < max_lines:
        lines.append(current)

    if max_lines is not None and len(lines) == max_lines:
        used_count = len(" ".join(lines).split())
        if used_count < len(words):
            last = lines[-1].rstrip(".,;:—- ")
            while last and _measure_text(draw, last + "…", font)[0] > max_width:
                if " " in last:
                    last = last.rsplit(" ", 1)[0].rstrip(".,;:—- ")
                else:
                    last = last[:-1]
            lines[-1] = f"{last}…" if last else "…"
    return lines


def _asymmetric_tile_mask(side: int) -> Image.Image:
    """Create the asymmetric KH rounded-square alpha mask matching brand-mark.mjs."""
    # SVG reference (56x56): top-left/top-right/bottom-right radius 16, bottom-left radius 7
    r_lg = int(round(side * (16 / 56)))
    r_sm = int(round(side * (7 / 56)))

    mask = Image.new("L", (side, side), 0)
    draw = ImageDraw.Draw(mask)

    # Fill core rectangles
    draw.rectangle([r_lg, 0, side - r_lg, side], fill=255)
    draw.rectangle([0, r_lg, side, side - r_lg], fill=255)
    # Bottom-left fill down to small corner
    draw.rectangle([0, side - r_lg, r_lg, side - r_sm], fill=255)
    draw.rectangle([r_sm, side - r_lg, r_lg, side], fill=255)

    # Corner ellipses
    draw.ellipse([0, 0, 2 * r_lg, 2 * r_lg], fill=255)
    draw.ellipse([side - 2 * r_lg, 0, side, 2 * r_lg], fill=255)
    draw.ellipse([side - 2 * r_lg, side - 2 * r_lg, side, side], fill=255)
    draw.ellipse([0, side - 2 * r_sm, 2 * r_sm, side], fill=255)
    return mask


def draw_kh_brand_mark(size: int = 72) -> Image.Image:
    """Render the exact asymmetric red/gold KH brand tile as an anti-aliased RGBA image."""
    scale = 4
    side = size * scale
    tile = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)

    # Vertical gradient #c92a2a -> #b91c1c over top 65%, solid #b91c1c below
    grad_end = int(side * 0.65)
    for y in range(side):
        t = min(1.0, y / max(1, grad_end))
        r = int(round(RED_TOP[0] + (RED[0] - RED_TOP[0]) * t))
        g = int(round(RED_TOP[1] + (RED[1] - RED_TOP[1]) * t))
        b = int(round(RED_TOP[2] + (RED[2] - RED_TOP[2]) * t))
        draw.line([(0, y), (side, y)], fill=(r, g, b, 255))

    # Bottom gold stripe (7 / 56 of height)
    stripe_y = int(round(side * (49 / 56)))
    draw.rectangle([0, stripe_y, side, side], fill=(*GOLD, 255))

    # Bold centered white KH letters
    font = _load_font(FONT_CANDIDATES_BOLD, int(round(side * (23 / 56))))
    label = "KH"
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (side - tw) // 2 - bbox[0]
    ty = (stripe_y - th) // 2 - bbox[1]
    draw.text((tx, ty), label, font=font, fill=(*WHITE, 255))

    # Apply asymmetric rounded-square clip mask
    mask = _asymmetric_tile_mask(side)
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(tile, (0, 0), mask=mask)
    return out.resize((size, size), Image.Resampling.LANCZOS)


def _convert_to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, WHITE)
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def _smart_cover(src_path: Path, target_w: int, target_h: int) -> Image.Image:
    with Image.open(src_path) as raw:
        im = ImageOps.exif_transpose(raw)
        rgb = _convert_to_rgb(im)
        return ImageOps.fit(
            rgb,
            (target_w, target_h),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )


def _make_radial_backdrop(width: int, height: int) -> Image.Image:
    """Sleek dark-red/charcoal radial backdrop when no background image is passed."""
    small_w, small_h = 270, 338
    img = Image.new("RGB", (small_w, small_h), INK)
    px = img.load()
    cx, cy = small_w * 0.52, small_h * 0.36
    max_d = (small_w * 0.85) ** 2
    for y in range(small_h):
        for x in range(small_w):
            d2 = (x - cx) ** 2 + (y - cy) ** 2
            t = max(0.0, min(1.0, 1.0 - d2 / max_d))
            glow = t ** 1.7
            r = int(round(20 + (150 - 20) * glow))
            g = int(round(18 + (26 - 18) * glow))
            b = int(round(19 + (26 - 19) * glow))
            px[x, y] = (r, g, b)
    return img.resize((width, height), Image.Resampling.BICUBIC)


def _apply_vertical_scrim(
    canvas: Image.Image,
    y_start: int,
    y_end: int,
    alpha_start: int,
    alpha_end: int,
    color: tuple[int, int, int] = (14, 14, 16),
) -> Image.Image:
    height = max(1, y_end - y_start)
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for i in range(height):
        t = i / max(1, height - 1)
        # Smooth cubic ease for natural photo blending
        eased = t * t * (3 - 2 * t)
        alpha = int(round(alpha_start + (alpha_end - alpha_start) * eased))
        y = y_start + i
        draw.line([(0, y), (canvas.width, y)], fill=(*color, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def _draw_footer_bar(canvas: Image.Image) -> int:
    """Draw the fixed official bottom store strip and return its top y coordinate."""
    footer_h = 112
    footer_y = CANVAS_HEIGHT - footer_h
    draw = ImageDraw.Draw(canvas)

    # Solid dark strip with crisp red + gold dual accent rule
    draw.rectangle([0, footer_y, CANVAS_WIDTH, CANVAS_HEIGHT], fill=INK)
    draw.rectangle([0, footer_y, CANVAS_WIDTH, footer_y + 5], fill=RED_TOP)
    draw.rectangle([0, footer_y, int(CANVAS_WIDTH * 0.28), footer_y + 5], fill=GOLD)

    loc_font = _load_font(FONT_CANDIDATES_REGULAR, 23)
    contact_font = _load_font(FONT_CANDIDATES_BOLD, 25)

    line1 = f"{BRAND_LOCATION}  •  RJ SH 44"
    w1, h1 = _measure_text(draw, line1, loc_font)
    draw.text(
        ((CANVAS_WIDTH - w1) // 2, footer_y + 22),
        line1,
        font=loc_font,
        fill=(220, 220, 224),
    )

    # Line 2: colored segments centered together
    segments = [
        (BRAND_WEBSITE, GOLD),
        ("   •   ", (140, 140, 148)),
        (BRAND_PHONE, WHITE),
        ("   •   ", (140, 140, 148)),
        (BRAND_HANDLE, GOLD),
    ]
    total_w = sum(_measure_text(draw, txt, contact_font)[0] for txt, _ in segments)
    cx = (CANVAS_WIDTH - total_w) // 2
    cy = footer_y + 22 + h1 + 14
    for txt, color in segments:
        draw.text((cx, cy), txt, font=contact_font, fill=color)
        cx += _measure_text(draw, txt, contact_font)[0]

    return footer_y


def _draw_top_brand_header(
    canvas: Image.Image,
    category: str,
    *,
    theme: str = "dark",
    margin_x: int = 56,
    top_y: int = 44,
) -> int:
    """Draw KH mark + wordmark + optional category pill; return bottom y coordinate."""
    mark_size = 64
    mark = draw_kh_brand_mark(mark_size)
    canvas.paste(mark, (margin_x, top_y), mask=mark)

    draw = ImageDraw.Draw(canvas)
    word_font = _load_font(FONT_CANDIDATES_BOLD, 31)
    word_color = WHITE if theme == "dark" else RED
    _, wh = _measure_text(draw, BRAND_NAME, word_font)
    draw.text(
        (margin_x + mark_size + 18, top_y + (mark_size - wh) // 2 - 2),
        BRAND_NAME,
        font=word_font,
        fill=word_color,
    )

    if category.strip():
        cat_label = category.strip().upper()
        cat_font = _load_font(FONT_CANDIDATES_BOLD, 20)
        max_pill_w = 390
        lines = _wrap_text(draw, cat_label, cat_font, max_pill_w - 36, max_lines=1)
        cat_text = lines[0] if lines else cat_label
        cw, ch = _measure_text(draw, cat_text, cat_font)
        pad_x, pad_y = 20, 11
        pill_w = cw + pad_x * 2
        pill_h = ch + pad_y * 2
        px2 = CANVAS_WIDTH - margin_x
        px1 = px2 - pill_w
        py1 = top_y + (mark_size - pill_h) // 2
        py2 = py1 + pill_h

        if theme == "dark":
            # Translucent dark pill with crisp gold border
            pill_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill_layer)
            pd.rounded_rectangle(
                [px1, py1, px2, py2],
                radius=pill_h // 2,
                fill=(20, 20, 20, 190),
                outline=(*GOLD, 235),
                width=2,
            )
            canvas.paste(
                Image.alpha_composite(canvas.convert("RGBA"), pill_layer).convert("RGB")
            )
            draw = ImageDraw.Draw(canvas)
            draw.text((px1 + pad_x, py1 + pad_y - 2), cat_text, font=cat_font, fill=GOLD)
        else:
            draw.rounded_rectangle(
                [px1, py1, px2, py2],
                radius=pill_h // 2,
                fill=RED,
            )
            draw.text((px1 + pad_x, py1 + pad_y - 2), cat_text, font=cat_font, fill=WHITE)

    return top_y + mark_size


def _fit_headline(
    draw: ImageDraw.ImageDraw,
    headline: str,
    max_width: int,
    max_lines: int = 3,
    sizes: tuple[int, ...] = (64, 58, 52, 48, 44),
) -> tuple[Any, list[str], int]:
    chosen_font = _load_font(FONT_CANDIDATES_BOLD, sizes[-1])
    chosen_lines: list[str] = []
    chosen_step = 56
    for size in sizes:
        font = _load_font(FONT_CANDIDATES_BOLD, size)
        words = headline.split()
        lines = _wrap_text(draw, headline, font, max_width, max_lines=None)
        _, sample_h = _measure_text(draw, "Ag", font)
        step = int(round(sample_h * 1.18))
        chosen_font, chosen_lines, chosen_step = font, lines[:max_lines], step
        if len(lines) <= max_lines and words:
            break
    else:
        chosen_lines = _wrap_text(draw, headline, chosen_font, max_width, max_lines=max_lines)
    return chosen_font, chosen_lines, chosen_step


def _compose_hero(
    headline: str,
    *,
    subheadline: str,
    category: str,
    background_path: Path | None,
    cta_badge: str,
) -> Image.Image:
    if background_path is not None:
        canvas = _smart_cover(background_path, CANVAS_WIDTH, CANVAS_HEIGHT)
    else:
        canvas = _make_radial_backdrop(CANVAS_WIDTH, CANVAS_HEIGHT)

    # Top and bottom scrims for guaranteed typography legibility over any photo
    canvas = _apply_vertical_scrim(canvas, 0, 210, 175, 0, color=(12, 12, 14))
    canvas = _apply_vertical_scrim(canvas, 690, CANVAS_HEIGHT - 112, 0, 232, color=(12, 12, 14))

    margin_x = 58
    content_w = CANVAS_WIDTH - margin_x * 2

    _draw_top_brand_header(canvas, category, theme="dark", margin_x=margin_x, top_y=44)
    footer_y = _draw_footer_bar(canvas)

    draw = ImageDraw.Draw(canvas)
    headline_font, headline_lines, h_step = _fit_headline(
        draw, headline.strip() or BRAND_NAME, content_w, max_lines=3,
        sizes=(64, 58, 52, 48, 44),
    )
    sub_font = _load_font(FONT_CANDIDATES_REGULAR, 30)
    sub_lines = (
        _wrap_text(draw, subheadline.strip(), sub_font, content_w, max_lines=2)
        if subheadline.strip()
        else []
    )
    _, sub_h = _measure_text(draw, "Ag", sub_font)
    sub_step = int(round(sub_h * 1.32))

    # Measure total overlay stack height and anchor cleanly above the footer bar
    cta_h = 0
    cta_gap = 0
    badge_text = cta_badge.strip().upper()
    badge_font = _load_font(FONT_CANDIDATES_BOLD, 21)
    if badge_text:
        badge_text = (_wrap_text(draw, badge_text, badge_font, content_w - 40, max_lines=1) or [badge_text])[0]
        _, bh = _measure_text(draw, badge_text, badge_font)
        cta_h = bh + 20
        cta_gap = 20

    headline_block_h = len(headline_lines) * h_step
    accent_gap = 18 if sub_lines else 0
    sub_block_h = (len(sub_lines) * sub_step) if sub_lines else 0
    total_h = cta_h + cta_gap + headline_block_h + accent_gap + (6 + 16 if sub_lines else 0) + sub_block_h

    y = footer_y - 46 - total_h

    if badge_text:
        bw, bh = _measure_text(draw, badge_text, badge_font)
        draw.rounded_rectangle(
            [margin_x, y, margin_x + bw + 36, y + cta_h],
            radius=cta_h // 2,
            fill=GOLD_PILL,
        )
        draw.text((margin_x + 18, y + 8), badge_text, font=badge_font, fill=INK)
        y += cta_h + cta_gap

    for line in headline_lines:
        # Subtle shadow for extra punch on bright edges
        draw.text((margin_x + 2, y + 2), line, font=headline_font, fill=(0, 0, 0))
        draw.text((margin_x, y), line, font=headline_font, fill=WHITE)
        y += h_step

    if sub_lines:
        y += accent_gap
        draw.rectangle([margin_x, y, margin_x + 112, y + 6], fill=GOLD)
        y += 22
        for line in sub_lines:
            draw.text((margin_x, y), line, font=sub_font, fill=(238, 238, 242))
            y += sub_step

    return canvas


def _compose_editorial(
    headline: str,
    *,
    subheadline: str,
    category: str,
    background_path: Path | None,
    cta_badge: str,
) -> Image.Image:
    canvas = Image.new("RGB", (CANVAS_WIDTH, CANVAS_HEIGHT), CREAM)
    draw = ImageDraw.Draw(canvas)

    # Top brand red accent bar
    draw.rectangle([0, 0, CANVAS_WIDTH, 10], fill=RED_TOP)
    draw.rectangle([0, 0, int(CANVAS_WIDTH * 0.28), 10], fill=GOLD)

    margin_x = 56
    content_w = CANVAS_WIDTH - margin_x * 2
    header_bottom = _draw_top_brand_header(canvas, category, theme="light", margin_x=margin_x, top_y=40)
    footer_y = _draw_footer_bar(canvas)

    # Crisp rounded photo frame in the upper portion
    frame_top = header_bottom + 34
    frame_h = 668
    frame_w = content_w
    frame_bottom = frame_top + frame_h

    if background_path is not None:
        photo = _smart_cover(background_path, frame_w, frame_h)
    else:
        photo = _make_radial_backdrop(frame_w, frame_h)

    radius = 28
    mask = Image.new("L", (frame_w, frame_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, frame_w, frame_h], radius=radius, fill=255)
    canvas.paste(photo, (margin_x, frame_top), mask=mask)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [margin_x, frame_top, margin_x + frame_w, frame_bottom],
        radius=radius,
        outline=LINE_LIGHT,
        width=2,
    )

    y = frame_bottom + 36
    avail_bottom = footer_y - 28
    badge_text = cta_badge.strip().upper()
    if badge_text:
        badge_font = _load_font(FONT_CANDIDATES_BOLD, 20)
        badge_text = (_wrap_text(draw, badge_text, badge_font, content_w - 36, max_lines=1) or [badge_text])[0]
        bw, bh = _measure_text(draw, badge_text, badge_font)
        pill_h = bh + 18
        draw.rounded_rectangle([margin_x, y, margin_x + bw + 34, y + pill_h], radius=pill_h // 2, fill=GOLD_PILL)
        draw.text((margin_x + 17, y + 7), badge_text, font=badge_font, fill=INK)
        y += pill_h + 22

    headline_font, headline_lines, h_step = _fit_headline(
        draw, headline.strip() or BRAND_NAME, content_w, max_lines=3,
        sizes=(58, 52, 48, 44, 40),
    )
    for line in headline_lines:
        if y + h_step > avail_bottom:
            break
        draw.text((margin_x, y), line, font=headline_font, fill=INK)
        y += h_step

    if subheadline.strip() and y + 36 < avail_bottom:
        y += 14
        draw.rectangle([margin_x, y, margin_x + 96, y + 5], fill=RED_TOP)
        y += 18
        sub_font = _load_font(FONT_CANDIDATES_REGULAR, 28)
        _, sh = _measure_text(draw, "Ag", sub_font)
        sub_step = int(round(sh * 1.32))
        max_sub_lines = max(1, min(3, (avail_bottom - y) // sub_step))
        sub_lines = _wrap_text(draw, subheadline.strip(), sub_font, content_w, max_lines=max_sub_lines)
        for line in sub_lines:
            draw.text((margin_x, y), line, font=sub_font, fill=MUTED)
            y += sub_step

    return canvas


def compose_post_image(
    output_path: Path,
    headline: str,
    *,
    subheadline: str = "",
    category: str = "",
    background_path: Path | None = None,
    style: str = "hero",
    cta_badge: str = "",
) -> Path:
    """Compose a 1080x1350 (4:5) baseline sRGB JPEG post for The Kisan Store."""
    if style == "hero":
        canvas = _compose_hero(
            headline,
            subheadline=subheadline,
            category=category,
            background_path=background_path,
            cta_badge=cta_badge,
        )
    elif style == "editorial":
        canvas = _compose_editorial(
            headline,
            subheadline=subheadline,
            category=category,
            background_path=background_path,
            cta_badge=cta_badge,
        )
    else:
        raise ValueError(f"Unsupported style {style!r}; expected 'hero' or 'editorial'.")

    rgb_canvas = canvas.convert("RGB")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    for quality in (92, 86, 78, 70, 62):
        rgb_canvas.save(
            output_path,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=False,
        )
        if output_path.stat().st_size <= TARGET_MAX_JPEG_BYTES:
            break

    if output_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"Composed JPEG exceeds Instagram 8 MB limit: {output_path}")
    return output_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compose a 1080x1350 (4:5) branded Instagram JPEG for The Kisan Store."
    )
    parser.add_argument("--background", type=Path, default=None, help="Optional background photo path.")
    parser.add_argument("--headline", required=True, help="Short punchy English/Hinglish headline.")
    parser.add_argument("--subheadline", default="", help="Optional 1-2 line supporting text.")
    parser.add_argument("--category", default="", help="Category badge label (e.g. TRACTOR CARE).")
    parser.add_argument("--cta-badge", default="", help="Optional gold highlight pill label.")
    parser.add_argument(
        "--style",
        choices=("hero", "editorial"),
        default="hero",
        help="Layout style: 'hero' (full-bleed scrim) or 'editorial' (light framed card).",
    )
    parser.add_argument("--output", type=Path, required=True, help="Destination .jpg file path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.background is not None and not args.background.is_file():
        print(f"Error: background image not found: {args.background}", file=sys.stderr)
        return 1
    result = compose_post_image(
        output_path=args.output,
        headline=args.headline,
        subheadline=args.subheadline,
        category=args.category,
        background_path=args.background,
        style=args.style,
        cta_badge=args.cta_badge,
    )
    print(f"Composed 1080x1350 JPEG: {result} ({result.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
