"""Draw the three synthetic images of the vision cases (M3.9): shapes and text only, no photo,
no real company, `.example` data.

    uv run python -m evals.classifier.make_images

The committed PNG bytes are part of the cassette key (`request_key` hashes the image), so
regenerate only on purpose: a different Pillow version may encode different bytes, which means
re-recording `vis-001`..`vis-003`.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

IMAGES_DIR = Path(__file__).resolve().parent / "images"
SIZE = (640, 480)

CARDBOARD, CARDBOARD_DARK, CARDBOARD_LIGHT = (196, 148, 92), (150, 108, 62), (214, 172, 120)
INK = (30, 30, 30)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def damage() -> Image.Image:
    """A crushed, torn shipping carton with broken pieces on a warehouse floor."""
    img = Image.new("RGB", SIZE, (176, 180, 184))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 640, 250), fill=(206, 210, 214))  # wall
    d.line((0, 250, 640, 250), fill=(120, 124, 128), width=3)
    # wooden pallet
    d.rectangle((90, 392, 560, 412), fill=(160, 120, 70), outline=(100, 72, 40))
    for x in (100, 300, 510):
        d.rectangle((x, 412, x + 40, 440), fill=(140, 102, 58), outline=(100, 72, 40))
    # the carton: front face caved in, top collapsed, side buckled
    front = [(150, 392), (150, 250), (205, 228), (262, 262), (318, 218), (396, 246), (408, 392)]
    d.polygon(front, fill=CARDBOARD, outline=CARDBOARD_DARK)
    side = [(408, 392), (396, 246), (470, 214), (498, 300), (478, 372)]
    d.polygon(side, fill=CARDBOARD_DARK, outline=(110, 78, 44))
    top = [(205, 228), (262, 262), (318, 218), (396, 246), (470, 214), (380, 190), (290, 204)]
    d.polygon(top, fill=CARDBOARD_LIGHT, outline=CARDBOARD_DARK)
    # crease and dent lines
    for line in (
        [(150, 300), (230, 322), (300, 296), (408, 330)],
        [(262, 262), (250, 330), (282, 392)],
        [(318, 218), (336, 300), (322, 392)],
        [(205, 228), (190, 290)],
    ):
        d.line(line, fill=(104, 72, 38), width=3)
    # a torn hole with a jagged edge and dark inside
    hole = [(300, 318), (322, 300), (350, 312), (372, 296), (384, 330), (362, 356), (330, 346)]
    d.polygon(hole, fill=(40, 30, 22), outline=(104, 72, 38))
    # torn flap hanging off the top
    d.polygon([(380, 190), (470, 214), (520, 176), (452, 150)], fill=CARDBOARD_LIGHT)
    d.line([(380, 190), (452, 150), (520, 176), (470, 214)], fill=CARDBOARD_DARK, width=2)
    # ripped packing tape
    d.line([(170, 262), (246, 296)], fill=(222, 206, 150), width=9)
    d.line([(352, 232), (404, 262)], fill=(222, 206, 150), width=9)
    # FRAGILE label, torn through
    d.rectangle((168, 340, 268, 374), fill=(250, 250, 250), outline=(200, 30, 30), width=3)
    d.text((176, 346), "FRAGILE", fill=(200, 30, 30), font=_font(20))
    d.line([(214, 336), (226, 352), (216, 362), (230, 378)], fill=CARDBOARD_DARK, width=4)
    # a wet stain on the floor and broken ceramic pieces
    d.ellipse((400, 420, 600, 462), fill=(138, 144, 152))
    for shard in (
        [(440, 430), (462, 418), (470, 438)],
        [(486, 444), (512, 428), (520, 450), (498, 456)],
        [(540, 424), (556, 416), (566, 436)],
        [(418, 448), (432, 440), (444, 454)],
        [(350, 448), (372, 436), (380, 456)],
    ):
        d.polygon(shard, fill=(245, 245, 240), outline=(90, 110, 160))
    return img


def document() -> Image.Image:
    """A printed packing list: title, parties, references and a table of lines."""
    img = Image.new("RGB", SIZE, (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((14, 14, 626, 466), outline=(60, 60, 60), width=2)
    d.text((30, 26), "PACKING LIST", fill=INK, font=_font(30))
    d.text((430, 30), "No. PL-2026-0412", fill=INK, font=_font(15))
    d.text((430, 50), "Date: 2026-11-28", fill=INK, font=_font(15))
    d.line((30, 72, 610, 72), fill=INK, width=2)
    left = [
        "Shipper: Harborline Trading",
        "docs@harborline.example",
        "Consignee: Nordhavn Interiors ApS",
        "purchasing@nordhavn.example",
    ]
    right = [
        "Sales order: SO-2026-01655",
        "Buyer PO: NH-4471",
        "Container: HLXU4829136",
        "Incoterm: DAP",
    ]
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        d.text((30, 82 + i * 22), a, fill=INK, font=_font(15))
        d.text((360, 82 + i * 22), b, fill=INK, font=_font(15))
    # table
    top, row_h = 184, 32
    cols = (30, 80, 190, 400, 480, 610)
    rows = [
        ("#", "SKU", "Description", "Cartons", "Gross kg"),
        ("1", "85123A", "Shelf unit, oak, 5 tier", "120", "2,880"),
        ("2", "22423", "Ceramic mug, white", "300", "1,950"),
        ("3", "84406B", "Storage box, set of 3", "180", "1,260"),
        ("4", "47566", "Wall hook, steel", "60", "410"),
        ("", "", "Total", "660", "6,500"),
    ]
    d.rectangle((cols[0], top, cols[-1], top + row_h), fill=(225, 225, 225))
    for r, cells in enumerate(rows):
        y = top + r * row_h
        for c, cell in enumerate(cells):
            d.text((cols[c] + 6, y + 8), cell, fill=INK, font=_font(15))
    for r in range(len(rows) + 1):
        d.line((cols[0], top + r * row_h, cols[-1], top + r * row_h), fill=INK, width=1)
    for x in cols:
        d.line((x, top, x, top + len(rows) * row_h), fill=INK, width=1)
    d.text((30, 400), "Packed and checked by: ____________________", fill=INK, font=_font(15))
    d.text((30, 430), "Page 1 of 1", fill=(90, 90, 90), font=_font(13))
    return img


def other() -> Image.Image:
    """A neutral landscape: sky, sun, hills, a lake and trees. No goods, no text."""
    img = Image.new("RGB", SIZE, (150, 200, 240))
    d = ImageDraw.Draw(img)
    d.ellipse((480, 50, 570, 140), fill=(255, 224, 110))
    for x, y in ((90, 70), (250, 110)):
        d.ellipse((x, y, x + 110, y + 40), fill=(255, 255, 255))
        d.ellipse((x + 50, y - 18, x + 150, y + 34), fill=(255, 255, 255))
    d.polygon([(0, 300), (150, 150), (300, 300)], fill=(120, 130, 150))
    d.polygon([(200, 300), (400, 120), (600, 300)], fill=(100, 112, 134))
    snow = [(370, 148), (400, 120), (432, 150), (410, 160), (396, 148), (384, 160)]
    d.polygon(snow, fill="white")
    d.rectangle((0, 300, 640, 480), fill=(96, 168, 90))
    d.ellipse((60, 340, 400, 450), fill=(80, 150, 210))
    for x in (460, 530, 590):
        d.rectangle((x - 6, 330, x + 6, 390), fill=(110, 76, 44))
        d.polygon([(x - 36, 340), (x, 250), (x + 36, 340)], fill=(40, 110, 60))
    return img


IMAGES = {"damage.png": damage, "document.png": document, "other.png": other}


def main() -> int:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    for name, draw in IMAGES.items():
        path = IMAGES_DIR / name
        draw().save(path, format="PNG", optimize=True)
        print(f"{path.name}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
