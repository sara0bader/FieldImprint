"""Generate LocalVision's original, fictional demo photographs.

Only asset generation requires Pillow and the DejaVu Sans font family.
Set LOCALVISION_DEMO_FONTS to the directory containing the font files.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

IMAGE_DIR = Path(__file__).resolve().parents[1] / "src/localvision/demo/images"
FONT_DIR = Path(os.environ.get("LOCALVISION_DEMO_FONTS", "/usr/share/fonts/truetype/dejavu"))
WIDTH, HEIGHT = 900, 600


def font(size: int, face: str = "Sans") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / f"DejaVu{face}.ttf"), size)


def backdrop(seed: int, base: tuple[int, int, int]) -> Image.Image:
    randomizer = random.Random(seed)
    pixels = []
    for y in range(HEIGHT):
        for x in range(WIDTH):
            brightness = round(15 - 22 * x / WIDTH - 10 * y / HEIGHT)
            brightness += randomizer.randrange(-3, 4)
            pixels.append(tuple(max(0, min(255, channel + brightness)) for channel in base))
    image = Image.new("RGB", (WIDTH, HEIGHT))
    image.putdata(pixels)
    return image.convert("RGBA")


def card(
    canvas: Image.Image,
    panel: Image.Image,
    location: tuple[int, int],
    angle: float = 0,
    softness: float = 0,
) -> Image.Image:
    if softness:
        panel = panel.filter(ImageFilter.GaussianBlur(softness))
    if angle:
        panel = panel.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    mask = panel.getchannel("A")
    shadow = Image.new("RGBA", canvas.size)
    shadow.paste((13, 16, 20, 118), (location[0] + 8, location[1] + 15), mask)
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(21)))
    canvas.alpha_composite(panel, location)
    return canvas


def write(image: Image.Image, name: str) -> None:
    image.convert("RGB").save(IMAGE_DIR / f"{name}.jpg", quality=91, optimize=True)


def nameplate(name: str, serial: str, *, seed: int) -> None:
    panel = Image.new("RGBA", (656, 308))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 655, 307), radius=30, fill="#edf1f0", outline="#c1cdca", width=4)
    for x in (29, 627):
        for y in (28, 279):
            draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill="#dce4e1", outline="#c9d5d1", width=2)
            draw.line((x - 4, y - 3, x + 4, y + 3), fill="#c9d5d1", width=2)
    draw.text((64, 56), "MOTOR CONTROLLER", fill="#26443e", font=font(33, "Sans-Bold"))
    draw.line((64, 116, 592, 116), fill="#b9c9c4", width=3)
    draw.text((65, 141), f"SERIAL: {serial}", fill="#192c28", font=font(38, "SansMono-Bold"))
    draw.text((65, 211), "MODEL: AX-24", fill="#395047", font=font(32, "SansMono"))
    write(card(backdrop(seed, (53, 78, 71)), panel, (122, 145)), name)


def receipt(name: str, date: str, total: str, *, seed: int, rotated: bool = False) -> None:
    panel = Image.new("RGBA", (490, 494))
    draw = ImageDraw.Draw(panel)
    teeth = [(x, 484 if x % 20 else 493) for x in range(490, -1, -10)]
    draw.polygon([(0, 0), (490, 0), *teeth], fill="#fffdf3")
    ink = "#2d3331"
    draw.text((53, 39), "JUNIPER SUPPLY", fill=ink, font=font(36, "SansMono-Bold"))
    draw.text((53, 103), f"DATE: {date}", fill=ink, font=font(29, "SansMono"))
    draw.line((53, 167, 432, 167), fill="#aabaaf", width=3)
    subtotal, tax, gross = total.split("/")
    draw.text((53, 202), f"SUBTOTAL: ${subtotal}", fill=ink, font=font(28, "SansMono"))
    draw.text((53, 264), f"TAX: ${tax}", fill=ink, font=font(28, "SansMono"))
    draw.line((53, 331, 432, 331), fill="#aabaaf", width=3)
    draw.text((53, 367), f"TOTAL: ${gross}", fill=ink, font=font(37, "SansMono-Bold"))
    image = card(backdrop(seed, (79, 104, 89)), panel, (205, 51))
    if rotated:
        image = image.transpose(Image.Transpose.ROTATE_270)
    write(image, name)


def package() -> None:
    panel = Image.new("RGBA", (660, 394))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 659, 393), radius=43, fill="#fbf0d7")
    draw.arc((504, 187, 622, 305), 0, 359, fill="#f3e5c4", width=4)
    draw.arc((520, 203, 606, 289), 0, 359, fill="#f3e5c4", width=4)
    draw.text((57, 55), "BOISSON PÉTILLANTE", fill="#593f2b", font=font(35, "Sans-Bold"))
    draw.text((57, 121), "Arôme citron", fill="#593f2b", font=font(35))
    draw.text((57, 198), "VOLUME: 330 mL", fill="#55321e", font=font(41, "Sans-Bold"))
    draw.text((57, 277), "LOT: FR-028", fill="#593f2b", font=font(34, "SansMono"))
    write(card(backdrop(17, (164, 101, 57)), panel, (120, 103)), "french-packaging")


def ingredients() -> None:
    panel = Image.new("RGBA", (704, 360))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 703, 359), radius=37, fill="#f3f6e8")
    draw.text((49, 50), "OAT & SEED CRACKERS", fill="#244735", font=font(35, "Sans-Bold"))
    draw.line((49, 116, 654, 116), fill="#a7bb91", width=4)
    draw.text((49, 154), "INGREDIENTS: oats, flax, sea salt", fill="#244735", font=font(31))
    draw.text((49, 231), "NET WT: 125 g", fill="#244735", font=font(38, "SansMono-Bold"))
    write(card(backdrop(25, (106, 127, 79)), panel, (98, 120)), "ingredient-label")


def composition(name: str, *, ambiguous: bool) -> None:
    panel = Image.new("RGBA", (685, 308))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 684, 307), radius=18, fill="#f7f3e7")
    draw.rectangle((18, 19, 666, 289), outline="#d1c5ae", width=2)
    draw.text((51, 49), "FIBER CONTENT", fill="#49382a", font=font(34, "Sans-Bold"))
    if ambiguous:
        draw.text((51, 114), "WOOL / POLYESTER", fill="#302b26", font=font(39, "Sans-Bold"))
        draw.text((51, 197), "10% / 90%", fill="#302b26", font=font(39, "Sans-Bold"))
    else:
        draw.text((51, 136), "10% WOOL  90% POLYESTER", fill="#302b26", font=font(34, "Sans-Bold"))
        draw.text((51, 215), "MADE FOR COLD WEATHER", fill="#49382a", font=font(28))
    write(card(backdrop(34 + ambiguous, (106, 86, 74)), panel, (107, 146)), name)


def work_order(name: str, wording: str, spelling: str, *, imperfect: bool = False) -> None:
    panel = Image.new("RGBA", (668, 332))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 667, 331), radius=24, fill="#ebf2fa")
    draw.text((48, 37), "FILTER INSPECTION", fill="#243d5a", font=font(41, "Sans-Bold"))
    draw.line((48, 112, 620, 112), fill="#819fc2", width=4)
    draw.text((48, 155), wording, fill="#243d5a", font=font(35))
    draw.text((48, 226), spelling, fill="#243d5a", font=font(35))
    angle, softness = (5, 1.7) if imperfect else (0, 0)
    image = card(
        backdrop(77 + imperfect, (70, 81, 113)),
        panel,
        (100, 104 if imperfect else 133),
        angle=angle,
        softness=softness,
    )
    if imperfect:
        lighting = Image.new("L", image.size)
        shadow = [round(72 * (x / WIDTH) ** 2 + 19 * (y / HEIGHT)) for y in range(HEIGHT) for x in range(WIDTH)]
        lighting.putdata(shadow)
        shade = Image.new("RGBA", image.size, "#12172b")
        shade.putalpha(lighting)
        image = Image.alpha_composite(image, shade)
    write(image, name)


def unreadable() -> None:
    panel = Image.new("RGBA", (668, 290))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, 667, 289), radius=22, fill="#c6bdaf")
    draw.text((55, 65), "SERIAL: NX-402817", fill="#887f70", font=font(40, "SansMono-Bold"))
    draw.text((55, 153), "MODEL: AX-24", fill="#887f70", font=font(38, "SansMono-Bold"))
    image = card(backdrop(91, (72, 81, 88)), panel, (114, 155), angle=-9, softness=34)
    write(image, "unreadable-label")


def main() -> None:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    nameplate("serial-match", "NX-402817", seed=3)
    nameplate("serial-mismatch", "NX-402873", seed=5)
    receipt("receipt", "2025-03-19", "16.00/1.28/17.28", seed=9)
    receipt("rotated-receipt", "2025-10-07", "26.50/2.12/28.62", seed=11, rotated=True)
    ingredients()
    package()
    composition("fiber-label", ambiguous=False)
    composition("ambiguous-fiber-label", ambiguous=True)
    work_order("work-order", "Calibration due", "Colour inspection")
    work_order("imperfect-work-order", "Calibraton due", "Color check", imperfect=True)
    unreadable()


if __name__ == "__main__":
    main()
