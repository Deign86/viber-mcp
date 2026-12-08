"""Throwaway experiment 3 (not shipped): the real WindowsBackend.observe on a drawn Viber
window, with and without the comma-free second read. Synthetic names only."""
import re
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, ".")
from backends import _winlogic as wl  # noqa: E402
from backends import windows as win  # noqa: E402

HARD = ["TESTA-WH-(1,250SQM, BATANGAS)", "DEMO-WH-(2,500SQM, CAVITE)", "SAMPLE-WH-(1,100SQM, QC)",
        "TS-WH-(1,200SQM, NOVALICHES)", "LONGNAME-CS-(10,000SQM, QUEZON CITY)", "A-WH-(1,000SQM, QC)",
        "KRISTA-WH-(1,500SQM, PASAY)", "JOSE-CS-(2,000SQM, TAGUIG)", "IDEA-WH-(2,500SQM, CAVITE)",
        "AERO-WH-(1,250SQM, BATANGAS)", "UNKNOWN-WH-(3,000SQM, LAGUNA)", "MARIA-LOT-(5,000SQM, BULACAN)",
        "BEN-WH-(1,000-2,000SQM, RIZAL)", "CO-OS-(1,200SQM)", "X-WH-(12,500SQM, PAMPANGA)"]
EASY = ["DEMO-WH-(1000SQM, DASMARINAS)", "DEMO-CS-(30SQM, MANILA)", "SAMPLE-OS-(50-100SQM, PASIG)",
        "PETER-WH-(500+, QC/CALOOCAN)", "My Notes", "Group", "Boyet Dela Vega", "+63 917 555 0101",
        "Sir Mark/Sean", "APR LISTING ONLY", "Dr. Ana Cruz, MD", "Unknown", "J. Santos", "ANNA-CS-(~, TAYTAY)",
        "Alpha Premier Group"]
SUBS = ["8 participants", "Last seen today at 2:07 PM", "+639175550101", "Active"]
FONT = "C:/Windows/Fonts/segoeui.ttf"
FOLD = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})


def fold(s):
    return re.sub(r"[^a-z0-9]", "", s.translate(FOLD).lower())


def window(title, sub, width=1101, size=18):
    img = Image.new("RGB", (width, 907), (0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((17, 8), "Rakuten Viber", font=ImageFont.truetype(FONT, 12), fill=(200, 200, 200))
    d.rounded_rectangle((52, 43, 296, 71), radius=14, outline=(90, 90, 90))
    d.text((92, 49), "Search...", font=ImageFont.truetype(FONT, 14), fill=(150, 150, 150))
    d.ellipse((324, 83, 372, 131), fill=(38, 40, 46))
    d.text((384, 86), title, font=ImageFont.truetype(FONT, size), fill=(255, 255, 255))
    d.text((384, 113), sub, font=ImageFont.truetype(FONT, 14), fill=(124, 110, 230))
    for x in (181, 144, 108, 73, 36):
        d.ellipse((width - x - 10, 97, width - x + 10, 117), outline=(190, 190, 190))
    d.text((20, 150), "Chats", font=ImageFont.truetype(FONT, 14), fill=(255, 255, 255))
    d.text((372, 205), "Hello po, good morning. 1,250 sqm po ba ito?", font=ImageFont.truetype(FONT, 14), fill=(255, 255, 255))
    return img


def read(img, repair):
    """Title and subtitle as current_chat would pick them, from the shipping observe()."""
    backend = object.__new__(win.WindowsBackend)
    backend.grab = lambda: (img, (0, 0, img.width, img.height))
    orig = win.WindowsBackend.__dict__["_repaired"]
    if not repair:
        win.WindowsBackend._repaired = staticmethod(lambda obs, band, scale: obs)
    try:
        obs = backend.observe(region=(0, 0, 1, 0.16))
    finally:
        win.WindowsBackend._repaired = orig
    lines = [o["text"].strip() for o in sorted(obs, key=lambda o: o["y"])
             if 370 / img.width <= o["x"] < 0.6 and o["y"] > 0.08 and len(o["text"].strip()) > 1]
    return (lines + ["", ""])[:2]


import time
for width in (1101, 1600, 1920):
    for size in (16, 17, 18, 19, 20, 22):
        row = {}
        for repair in (False, True):
            hard = easy = subs = 0
            bad = []
            start = time.perf_counter()
            for group, titles in (("hard", HARD), ("easy", EASY)):
                for n, title in enumerate(titles):
                    sub = SUBS[n % len(SUBS)]
                    got = read(window(title, sub, width, size), repair)
                    ok = fold(got[0]) == fold(title)
                    subs += fold(got[1]) == fold(sub)
                    hard += ok and group == "hard"
                    easy += ok and group == "easy"
                    if not ok and repair:
                        bad.append(f"{title} -> {got[0]!r}")
            row[repair] = (hard, easy, subs, (time.perf_counter() - start) / 30 * 1000, bad)
        b, a = row[False], row[True]
        print(f"width {width} size {size}: hard {b[0]:2} -> {a[0]:2} /15   easy {b[1]:2} -> {a[1]:2} /15   "
              f"subs {b[2]:2} -> {a[2]:2} /30   ms per read {b[3]:.0f} -> {a[3]:.0f}")
        for line in a[4]:
            print("      ", line)
