"""Generate the 1200x630 Open Graph image for the RDH website.

Run from the repository root:

    python scripts/generate_og.py

Requires Pillow. Output: website/assets/og.png
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1200, 630
INK = (13, 27, 30)
INK_SOFT = (36, 56, 58)
PAPER = (246, 244, 237)
MUTED = (138, 163, 157)
ACCENT = (95, 208, 180)
GRID = (23, 48, 47)

FONT_CANDIDATES_BOLD = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Helvetica Bold.ttf",
]
FONT_CANDIDATES_REGULAR = [
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Helvetica.ttf",
]
FONT_CANDIDATES_MONO = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Supplemental/Courier New.ttf",
]


def load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def main() -> None:
    img = Image.new("RGB", (WIDTH, HEIGHT), INK)
    draw = ImageDraw.Draw(img)

    # Subtle technical grid.
    for x in range(0, WIDTH, 60):
        draw.line([(x, 0), (x, HEIGHT)], fill=GRID, width=1)
    for y in range(0, HEIGHT, 60):
        draw.line([(0, y), (WIDTH, y)], fill=GRID, width=1)

    # Accent edge.
    draw.rectangle([(0, 0), (10, HEIGHT)], fill=ACCENT)

    title_font = load_font(FONT_CANDIDATES_BOLD, 92)
    subtitle_font = load_font(FONT_CANDIDATES_REGULAR, 42)
    label_font = load_font(FONT_CANDIDATES_MONO, 22)
    small_font = load_font(FONT_CANDIDATES_MONO, 19)

    x = 80

    # Database mark.
    mark_box = (x, 62, x + 44, 106)
    draw.rounded_rectangle(mark_box, radius=10, outline=ACCENT, width=2)
    cx = x + 22
    draw.ellipse([(cx - 13, 70), (cx + 13, 80)], outline=ACCENT, width=2)
    draw.arc([(cx - 13, 78), (cx + 13, 94)], start=0, end=180, fill=ACCENT, width=2)
    draw.arc([(cx - 13, 88), (cx + 13, 104)], start=0, end=180, fill=ACCENT, width=2)
    draw.line([(cx - 13, 75), (cx - 13, 99)], fill=ACCENT, width=2)
    draw.line([(cx + 13, 75), (cx + 13, 99)], fill=ACCENT, width=2)

    draw.text((x + 60, 70), "OPEN SOURCE  ·  MIT  ·  PYTHON 3.12+", font=label_font, fill=MUTED)

    draw.text((x, 140), "ResearchDataHub", font=title_font, fill=PAPER)
    draw.text((x, 252), "Reproducible research data acquisition", font=subtitle_font, fill=PAPER)
    draw.text((x, 308), "for climate & Earth science", font=subtitle_font, fill=ACCENT)

    draw.line([(x, 404), (WIDTH - 80, 404)], fill=INK_SOFT, width=2)

    draw.text(
        (x, 440),
        "AI PLANS  ·  RDH EXECUTES  ·  HUMAN CONTROLS",
        font=label_font,
        fill=PAPER,
    )
    draw.text(
        (x, 486),
        "ERA5  ·  NCAR RDA  ·  NASA EARTHDATA  ·  CDSE",
        font=small_font,
        fill=MUTED,
    )

    draw.text((x, 548), "github.com/Neiyako/ResearchDataHub", font=small_font, fill=MUTED)

    # Lifecycle ticks along the bottom right.
    ticks = ["route", "plan", "resume", "verify", "deliver"]
    tx = 700
    ty = 548
    for name in ticks:
        draw.ellipse([(tx, ty + 2), (tx + 9, ty + 11)], fill=ACCENT)
        text_w = draw.textlength(name, font=small_font)
        draw.text((tx + 16, ty - 3), name, font=small_font, fill=MUTED)
        tx += 30 + text_w

    out = Path(__file__).resolve().parent.parent / "website" / "assets" / "og.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG", optimize=True)
    print(f"wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
