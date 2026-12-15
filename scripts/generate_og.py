"""Generate the social sharing images for the RDH website.

Run from the repository root:

    python scripts/generate_og.py

Requires Pillow. Outputs: website/assets/og.png (1200x630) and
website/assets/logo.png (256x256, used for publisher logo / apple-touch-icon).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1200, 630
LOGO_SIZE = 256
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
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
FONT_CANDIDATES_REGULAR = [
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Helvetica.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
FONT_CANDIDATES_MONO = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Supplemental/Courier New.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "C:/Windows/Fonts/consola.ttf",
]


def load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


def generate_logo(assets_dir: Path) -> Path:
    """Generate the 256x256 square logo used for publisher logo and touch icons."""
    scale = LOGO_SIZE / 64
    img = Image.new("RGBA", (LOGO_SIZE, LOGO_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [(0, 0), (LOGO_SIZE - 1, LOGO_SIZE - 1)], radius=round(14 * scale), fill=INK
    )
    stroke = round(3.2 * scale)
    cx, top = 32 * scale, 17 * scale
    rx, ry = 17 * scale, 6 * scale
    band = 14 * scale

    # Database cylinder matching website/assets/favicon.svg.
    draw.ellipse([cx - rx, top - ry, cx + rx, top + ry], outline=ACCENT, width=stroke)
    draw.line([(cx - rx, top), (cx - rx, top + band * 2)], fill=ACCENT, width=stroke)
    draw.line([(cx + rx, top), (cx + rx, top + band * 2)], fill=ACCENT, width=stroke)
    for center_y in (top + band, top + band * 2):
        draw.arc(
            [cx - rx, center_y - ry, cx + rx, center_y + ry],
            start=0,
            end=180,
            fill=ACCENT,
            width=stroke,
        )

    # Down arrow (downloads).
    draw.line([(cx, 23 * scale), (cx, 41 * scale)], fill=PAPER, width=stroke)
    draw.line(
        [(cx - 6 * scale, 35 * scale), (cx, 41 * scale), (cx + 6 * scale, 35 * scale)],
        fill=PAPER,
        width=stroke,
        joint="curve",
    )

    out = assets_dir / "logo.png"
    img.save(out, "PNG", optimize=True)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return out


def generate_og(assets_dir: Path) -> Path:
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

    out = assets_dir / "og.png"
    img.save(out, "PNG", optimize=True)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return out


def main() -> None:
    assets_dir = Path(__file__).resolve().parent.parent / "website" / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    generate_logo(assets_dir)
    generate_og(assets_dir)


if __name__ == "__main__":
    main()
