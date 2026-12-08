"""Throwaway experiment (not shipped): chat_rows names from the real WindowsBackend.observe on
a drawn Viber chat list, with and without the comma-free second read. Synthetic names only."""
import re
import sys
import time

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, ".")
from backends import windows as win  # noqa: E402
import viber_ocr  # noqa: E402

HARD = ["TESTA-WH-(1,250SQM, BATANGAS)", "DEMO-WH-(2,500SQM, CAVITE)", "SAMPLE-WH-(1,100SQM, QC)",
        "TS-WH-(1,200SQM, NOVALICHES)", "A-WH-(1,000SQM, QC)", "KRISTA-WH-(1,500SQM, PASAY)",
        "IDEA-WH-(2,500SQM, CAVITE)", "MARIA-LOT-(5,000SQM, BULACAN)"]
EASY = ["DEMO-CS-(30SQM, MANILA)", "SAMPLE-OS-(50-100SQM, PASIG)", "Boyet Dela Vega", "Unknown",
        "Joe R", "Hannah-Operation", "PETER-WH-(400SQM, QC)", "Dr. Ana Cruz, MD"]
PREVIEWS = [("Me: good afternoon po ma'am", "@Demo"), ("Hi po Ma'am, reminder", "lang po, 1,250 sqm po ito."),
            ("Opo",), ("Bea Santos: ito naman po", "photos")]
FONTB, FONT = "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/segoeui.ttf"
FOLD = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})


def fold(s):
    return re.sub(r"[^a-z0-9]", "", s.translate(FOLD).lower())


def fit(d, text, font, room):
    if d.textlength(text, font=font) <= room:
        return text
    while text and d.textlength(text + "..", font=font) > room:
        text = text[:-1]
    return text + ".."


def window(names, width, size, bold):
    side = 310
    img = Image.new("RGB", (width, 907), (18, 18, 20))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, side, 907), fill=(27, 27, 31))
    d.text((17, 8), "Rakuten Viber", font=ImageFont.truetype(FONT, 12), fill=(200, 200, 200))
    d.text((92, 49), "Search...", font=ImageFont.truetype(FONT, 14), fill=(150, 150, 150))
    d.text((20, 96), "Chats", font=ImageFont.truetype(FONTB, 18), fill=(255, 255, 255))
    d.text((384, 86), "My Notes", font=ImageFont.truetype(FONT, 18), fill=(255, 255, 255))
    d.text((372, 205), "Hello po, good morning. 1,250 sqm po ba ito?", font=ImageFont.truetype(FONT, 14), fill=(255, 255, 255))
    nf = ImageFont.truetype(FONTB if bold else FONT, size)
    shown = []
    for i, name in enumerate(names):
        y = 170 + i * 74
        if i == 1:
            d.rectangle((0, y - 8, side, y + 62), fill=(44, 44, 52))       # the open chat's row
        d.ellipse((14, y, 62, y + 48), fill=(70, 60, 140))
        cut = fit(d, name, nf, 150)
        shown.append(cut)
        d.text((76, y), cut, font=nf, fill=(255, 255, 255))
        d.text((232, y + 2), "11/30/2026", font=ImageFont.truetype(FONT, 12), fill=(150, 150, 155))
        for k, line in enumerate(PREVIEWS[i % len(PREVIEWS)]):
            d.text((76, y + 22 + k * 18), line, font=ImageFont.truetype(FONT, 13), fill=(160, 160, 165))
    return img, shown, side / width


def rows(img, sidebar, repair):
    backend = object.__new__(win.WindowsBackend)
    backend.grab = lambda: (img, (0, 0, img.width, img.height))
    orig = win.WindowsBackend.__dict__["_repaired"]
    if not repair:
        win.WindowsBackend._repaired = staticmethod(lambda obs, band, scale: obs)
    try:
        obs = [o for o in backend.observe(region=(0, 0, sidebar + 0.04, 1)) if o["x"] < sidebar]
    finally:
        win.WindowsBackend._repaired = orig
    return viber_ocr.chat_rows(obs, sidebar)


for width in (1101, 1600, 1920):
    for size, bold in ((14, True), (15, True), (16, True), (15, False), (16, False)):
        res = {}
        for repair in (False, True):
            hard = easy = prev = n_rows = 0
            bad = []
            start = time.perf_counter()
            for group, names in (("hard", HARD), ("easy", EASY)):
                img, shown, sidebar = window(names, width, size, bold)
                got = rows(img, sidebar, repair)
                n_rows += len(got)
                for i, cut in enumerate(shown):
                    r = got[i] if i < len(got) else {"name": "", "preview": ""}
                    ok = fold(r["name"]) == fold(cut) and bool(fold(cut))
                    hard += ok and group == "hard"
                    easy += ok and group == "easy"
                    prev += fold(r["preview"]) == fold(" ".join(PREVIEWS[i % len(PREVIEWS)]))
                    if not ok and repair:
                        bad.append(f"{cut} -> {r['name']!r}")
            res[repair] = (hard, easy, prev, n_rows, (time.perf_counter() - start) / 2 * 1000, bad)
        b, a = res[False], res[True]
        print(f"width {width} size {size}{'b' if bold else ''}: hard {b[0]} -> {a[0]} /8   easy {b[1]} -> {a[1]} /8   "
              f"previews {b[2]} -> {a[2]} /16   rows {b[3]} -> {a[3]} /16   ms {b[4]:.0f} -> {a[4]:.0f}")
        for line in a[5]:
            print("      ", line)
