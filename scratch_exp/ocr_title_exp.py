"""Throwaway experiment 2 (not shipped): which preprocessing makes Windows OCR read header
titles with a thousands comma, without hurting ordinary titles? Synthetic names only."""
import difflib
import re
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

sys.path.insert(0, ".")
from backends.windows import _ocr_image  # noqa: E402

HARD = ["TESTA-WH-(1,250SQM, BATANGAS)", "DEMO-WH-(2,500SQM, CAVITE)", "SAMPLE-WH-(1,100SQM, QC)",
        "TS-WH-(1,200SQM, NOVALICHES)", "LONGNAME-CS-(10,000SQM, QUEZON CITY)"]
EASY = ["DEMO-WH-(1000SQM, DASMARINAS)", "DEMO-CS-(30SQM, MANILA)", "SAMPLE-OS-(50-100SQM, PASIG)",
        "PETER-WH-(500+, QC/CALOOCAN)", "My Notes", "Group", "Boyet Dela Vega", "+63 917 555 0101",
        "Sir Mark/Sean", "APR LISTING ONLY"]
FONT = "C:/Windows/Fonts/segoeui.ttf"
FOLD = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})


def fold(s):
    return re.sub(r"[^a-z0-9]", "", s.translate(FOLD).lower())


def title_row(title, size=18):
    img = Image.new("RGB", (640, 34), (0, 0, 0))
    ImageDraw.Draw(img).text((12, 4), title, font=ImageFont.truetype(FONT, size), fill=(255, 255, 255))
    return img


def spaced(img, extra):
    """Insert `extra` background columns into every gap between glyph columns."""
    g = img.convert("L")
    w, h = g.size
    px = g.load()
    ink = [any(px[x, y] > 40 for y in range(h)) for x in range(w)]
    cols = []
    for x in range(w):
        cols.append(x)
        if x + 1 < w and ink[x] and not ink[x + 1]:
            cols.extend([-1] * extra)
    out = Image.new("RGB", (len(cols), h), (0, 0, 0))
    for nx, x in enumerate(cols):
        if x >= 0:
            out.paste(img.crop((x, 0, x + 1, h)), (nx, 0))
    return out


def sc(img, sx, sy, how=Image.BICUBIC):
    return img.resize((int(img.width * sx), int(img.height * sy)), how)


VARIANTS = {
    "x2 (current)": lambda i: sc(i, 2, 2),
    "3x2": lambda i: sc(i, 3, 2),
    "4x2": lambda i: sc(i, 4, 2),
    "5x2": lambda i: sc(i, 5, 2),
    "4x3": lambda i: sc(i, 4, 3),
    "6x3": lambda i: sc(i, 6, 3),
    "3x1.5": lambda i: sc(i, 3, 1.5),
    "4x2 lanczos": lambda i: sc(i, 4, 2, Image.LANCZOS),
    "spaced1 x2": lambda i: sc(spaced(i, 1), 2, 2),
    "spaced2 x2": lambda i: sc(spaced(i, 2), 2, 2),
    "spaced3 x2": lambda i: sc(spaced(i, 3), 2, 2),
    "spaced2 x3": lambda i: sc(spaced(i, 2), 3, 3),
    "spaced4 x2": lambda i: sc(spaced(i, 4), 2, 2),
    "x2 bold": lambda i: sc(i, 2, 2).filter(ImageFilter.MaxFilter(3)),
    "x3 bold": lambda i: sc(i, 3, 3).filter(ImageFilter.MaxFilter(3)),
    "x2 binar inv": lambda i: ImageOps.invert(sc(i, 2, 2).convert("L").point(lambda v: 255 if v > 110 else 0).convert("RGB")),
    "x2 blur": lambda i: sc(i, 2, 2).filter(ImageFilter.GaussianBlur(0.8)),
    "x3 nearest": lambda i: sc(i, 3, 3, Image.NEAREST),
}


def read(img):
    return " | ".join(" ".join(w[0] for w in line) for line in _ocr_image(img))


scores = {}
for name, fn in VARIANTS.items():
    print(f"\n### {name}")
    ok_hard = ok_easy = 0
    for group, titles in (("hard", HARD), ("easy", EASY)):
        for title in titles:
            got = read(fn(title_row(title)))
            same = fold(got) == fold(title)
            ratio = difflib.SequenceMatcher(None, fold(got), fold(title)).ratio()
            if group == "hard":
                ok_hard += same
            else:
                ok_easy += same
            mark = "OK " if same else f"{ratio:.2f}"
            print(f"  {mark} {title!r:42} -> {got!r}")
    scores[name] = (ok_hard, ok_easy)
print("\n### summary (hard exact of %d, easy exact of %d)" % (len(HARD), len(EASY)))
for name, (h, e) in sorted(scores.items(), key=lambda kv: (-kv[1][0], -kv[1][1])):
    print(f"  {name:16} hard {h}  easy {e}")
