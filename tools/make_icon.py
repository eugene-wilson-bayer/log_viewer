"""Generate assets/log_viewer.ico: a log page with coloured rows and a magnifying glass.

Usage: py tools/make_icon.py   (requires Pillow: py -m pip install pillow)

Each icon size is drawn separately at 4x and downsampled, so the small sizes stay sharp.
Sizes of 24 px and below use a simplified design without the magnifying glass.
The generated .ico is committed, so building the app doesn't need Pillow.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUTPUT = Path(__file__).resolve().parent.parent / "assets" / "log_viewer.ico"
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
SUPERSAMPLE = 4

PAGE = "#ffffff"
PAGE_BORDER = "#3c4a5c"
HEADER = "#3c4a5c"
TIMESTAMP = "#a0a8b4"
GREEN = "#00a000"
AMBER = "#e09000"
RED = "#d00000"
LENS = (205, 228, 255, 200)
GLASS_FRAME = "#2b3440"


def draw_icon(size: int) -> Image.Image:
    simple = size <= 24
    canvas = size * SUPERSAMPLE
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def s(v: float) -> int:
        """Scale a coordinate from the 256-unit design grid."""
        return round(v * canvas / 256)

    # Page with a dark header bar, like a log window.
    left, top, right, bottom = (8, 16, 248, 240) if simple else (12, 18, 220, 238)
    border = 16 if simple else 10
    radius = 28 if simple else 22
    draw.rounded_rectangle((s(left), s(top), s(right), s(bottom)), radius=s(radius),
                           fill=PAGE, outline=PAGE_BORDER, width=s(border))
    header_bottom = top + (48 if simple else 40)
    draw.rounded_rectangle((s(left), s(top), s(right), s(header_bottom)), radius=s(radius), fill=HEADER)
    draw.rectangle((s(left), s(header_bottom - radius), s(right), s(header_bottom)), fill=HEADER)

    # Log rows: a grey timestamp followed by a message coloured by level.
    if simple:
        rows = [(GREEN, 196), (AMBER, 160), (RED, 210)]
        row_top, row_height, row_gap, ts_width = header_bottom + 28, 30, 22, 0
    else:
        rows = [(GREEN, 186), (GREEN, 150), (AMBER, 170), (GREEN, 120), (RED, 160)]
        row_top, row_height, row_gap, ts_width = header_bottom + 20, 16, 16, 44
    x0 = left + border + (20 if simple else 14)
    for i, (color, row_right) in enumerate(rows):
        y = row_top + i * (row_height + row_gap)
        x = x0
        if ts_width:
            draw.rounded_rectangle((s(x), s(y), s(x + ts_width), s(y + row_height)),
                                   radius=s(row_height / 2), fill=TIMESTAMP)
            x += ts_width + 10
        draw.rounded_rectangle((s(x), s(y), s(row_right), s(y + row_height)),
                               radius=s(row_height / 2), fill=color)

    if not simple:
        # Magnifying glass over the bottom-right corner.
        cx, cy, r, ring = 170, 170, 50, 16
        handle_start, handle_end = (cx + 36, cy + 36), (244, 244)
        draw.line((s(handle_start[0]), s(handle_start[1]), s(handle_end[0]), s(handle_end[1])),
                  fill=GLASS_FRAME, width=s(28))
        draw.ellipse((s(handle_end[0] - 14), s(handle_end[1] - 14), s(handle_end[0] + 14), s(handle_end[1] + 14)),
                     fill=GLASS_FRAME)
        lens = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(lens).ellipse((s(cx - r), s(cy - r), s(cx + r), s(cy + r)), fill=LENS)
        img.alpha_composite(lens)
        draw.ellipse((s(cx - r), s(cy - r), s(cx + r), s(cy + r)), outline=GLASS_FRAME, width=s(ring))

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    images = [draw_icon(size) for size in SIZES]
    OUTPUT.parent.mkdir(exist_ok=True)
    largest = images[-1]
    largest.save(OUTPUT, format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    print(f"Wrote {OUTPUT}")


if __name__ == "__main__":
    main()
