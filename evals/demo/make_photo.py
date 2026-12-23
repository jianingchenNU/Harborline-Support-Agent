"""Draw the photo attached to demo email 2 (`emails/d2-damage-claim.eml`): a crushed carton, a
variant of the vision fixture `damage.png` (mirrored, re-coloured, with its own pallet tag), so
its bytes differ from every eval fixture and the cassette of `vis-001` is never keyed by a demo.

    uv run python -m evals.demo.make_photo

Writes `evals/demo/emails/damage-demo-2.png`; the .eml carries the same bytes (base64).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from evals.classifier.make_images import damage

OUT = Path(__file__).resolve().parent / "emails" / "damage-demo-2.png"


def photo() -> Image.Image:
    img = ImageOps.mirror(damage())
    img = ImageEnhance.Color(img).enhance(0.7)
    img = ImageEnhance.Brightness(img).enhance(0.9)
    d = ImageDraw.Draw(img)
    d.rectangle((20, 20, 190, 52), fill=(250, 250, 250), outline=(60, 60, 60), width=2)
    d.text((28, 28), "PALLET 2 OF 6", fill=(30, 30, 30), font=ImageFont.load_default(size=18))
    return img


if __name__ == "__main__":
    photo().save(OUT, format="PNG")
    print(OUT)
