"""Pictures and captions of scripts/demo_gif.sh -> one GIF: demo_gif.py <pictures> <file.gif>."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BAR = 44
LIMIT_SECONDS = 40


def main(pictures: Path, target: Path) -> None:
    scenes = json.loads((pictures / "scenes.json").read_text(encoding="utf-8"))
    font = ImageFont.load_default(size=22)
    frames: list[Image.Image] = []
    for scene in scenes:
        shot = Image.open(pictures / scene["file"]).convert("RGB")
        frame = Image.new("RGB", (shot.width, shot.height + BAR), "#111827")
        frame.paste(shot, (0, 0))
        ImageDraw.Draw(frame).text((16, shot.height + 8), scene["caption"], "white", font)
        frames.append(frame.quantize(128, dither=Image.Dither.NONE))
    milliseconds = [int(scene["seconds"] * 1000) for scene in scenes]
    if sum(milliseconds) >= LIMIT_SECONDS * 1000:
        raise SystemExit(f"demo_gif: longer than {LIMIT_SECONDS} s")
    frames[0].save(
        target,
        save_all=True,
        append_images=frames[1:],
        duration=milliseconds,
        loop=0,
        optimize=True,
    )
    size = target.stat().st_size / 1e6
    print(
        f"demo_gif: {target}, {len(frames)} pictures, {sum(milliseconds) / 1000} s, {size:.2f} MB"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
