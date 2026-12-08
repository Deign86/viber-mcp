"""Throwaway experiment (not shipped): how does Windows OCR read chat-header titles that hold a
thousands comma ("NAME-WH-(1,250SQM, CITY)")? Synthetic names only. Prints the words per variant."""
import sys
from PIL import Image, ImageDraw, ImageFont, ImageOps

sys.path.insert(0, ".")
from backends.windows import _ocr_image  # noqa: E402

TITLES = [
    "TESTA-WH-(1,250SQM, BATANGAS)",
    "DEMO-WH-(2,500SQM, CAVITE)",
    "DEMO-WH-(1000SQM, DASMARINAS)",
    "DEMO-CS-(30SQM, MANILA)",
    "SAMPLE-WH-(1,100SQM, QC)",
    "SAMPLE-OS-(50-100SQM, PASIG)",
]
FONTS = ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]


def band(title, font_path, size=18):
    img = Image.new("RGB", (1101, 145), (0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((324, 83, 372, 131), fill=(38, 40, 46))
    d.text((384, 86), title, font=ImageFont.truetype(font_path, size), fill=(255, 255, 255))
    d.text((384, 113), "8 participants", font=ImageFont.truetype(font_path, 14), fill=(124, 110, 230))
    d.text((80, 48), "Search...", font=ImageFont.truetype(font_path, 14), fill=(150, 150, 150))
    return img


def words(img):
    return [" ".join(w[0] for w in line) for line in _ocr_image(img)]


def variants(img):
    w, h = img.size
    yield "x1", img
    yield "x2 (current)", img.resize((w * 2, h * 2))
    yield "x3", img.resize((w * 3, h * 3))
    yield "x4", img.resize((w * 4, h * 4))
    yield "x2 lanczos", img.resize((w * 2, h * 2), Image.LANCZOS)
    yield "x2 inverted", ImageOps.invert(img.resize((w * 2, h * 2)))
    yield "x3 inverted", ImageOps.invert(img.resize((w * 3, h * 3)))
    yield "x2 gray", img.resize((w * 2, h * 2)).convert("L").convert("RGB")
    tight = img.crop((310, 78, 800, 110))
    yield "title row x2", tight.resize((tight.width * 2, tight.height * 2))
    yield "title row x3", tight.resize((tight.width * 3, tight.height * 3))
    yield "title row x3 inverted", ImageOps.invert(tight.resize((tight.width * 3, tight.height * 3)))
    padded = ImageOps.expand(tight, border=24, fill=(0, 0, 0))
    yield "title row padded x3", padded.resize((padded.width * 3, padded.height * 3))
    wide = tight.resize((tight.width * 4, tight.height * 2))
    yield "title row stretched 4x2", wide


for font in FONTS:
    for title in TITLES:
        print(f"\n=== {title}  [{font.rsplit('/', 1)[-1]}]")
        img = band(title, font)
        for name, variant in variants(img):
            try:
                print(f"  {name:26s} -> {words(variant)}")
            except Exception as exc:  # noqa: BLE001
                print(f"  {name:26s} !! {exc!r}")
