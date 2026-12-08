"""The comma-free second read of header-sized regions (backends/_winlogic.py, pure).

Windows OCR drops a whole token that mixes letters with a number holding a thousands comma:
the header "AEROS-WH-(1,250SQM, BATANGAS)" was read as "BATANGAS)" (live, 2026-12-08), so
search_and_open, current_chat and every expect_chat guard failed on such GCs."""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backends import _winlogic as wl  # noqa: E402

BASE, CAP = 30, 13          # baseline y and capital height of the drawn "text"


def _glyph(d, x, w=8, top=BASE - CAP, bottom=BASE):
    d.rectangle((x, top, x + w - 1, bottom - 1), fill=(255, 255, 255))
    return x + w + 2


def _line(marks):
    """A drawn line: letters as blocks, with the named small marks between them."""
    img = Image.new("RGB", (220, 44), (0, 0, 0))
    d = ImageDraw.Draw(img)
    x = 10
    for mark in marks:
        x = _glyph(d, x)
        if mark == "comma":
            d.rectangle((x, BASE - 3, x + 2, BASE + 2), fill=(255, 255, 255)); x += 5
        elif mark == "stop":
            d.rectangle((x, BASE - 2, x + 1, BASE - 1), fill=(255, 255, 255)); x += 4
        elif mark == "hyphen":
            d.rectangle((x, BASE - 7, x + 4, BASE - 6), fill=(255, 255, 255)); x += 7
        elif mark == "apostrophe":
            d.rectangle((x, BASE - CAP, x + 1, BASE - CAP + 3), fill=(255, 255, 255)); x += 4
        elif mark == "bracket":
            d.rectangle((x, BASE - CAP - 2, x + 2, BASE + 3), fill=(255, 255, 255)); x += 5
    _glyph(d, x)
    return img


def _ink(img):
    return sum(1 for v in img.convert("L").tobytes() if v > 60)


def test_only_commas_and_full_stops_are_painted_out():
    for mark, gone in (("comma", True), ("stop", True), ("hyphen", False), ("apostrophe", False),
                       ("bracket", False)):
        img = _line([mark])
        out = wl.without_low_marks(img)
        assert (out is not None) == gone, mark
        if gone:
            assert _ink(out) < _ink(img)
            # The letters on both sides are untouched.
            assert out.crop((10, 0, 18, 44)).tobytes() == img.crop((10, 0, 18, 44)).tobytes()


def test_a_title_keeps_everything_but_its_commas():
    img = _line(["hyphen", "bracket", "comma", "comma", "bracket"])      # "X-(1,250, Y)"
    out = wl.without_low_marks(img)
    before = wl._components(_rows(img))
    after = wl._components(_rows(out))
    assert len(before) - len(after) == 2


def test_light_theme_text_is_handled_too():
    dark = _line(["comma"])
    light = Image.eval(dark, lambda v: 255 - v)                           # dark text on white
    out = wl.without_low_marks(light)
    assert out is not None and out.getpixel((0, 0)) == (255, 255, 255)


def test_nothing_to_paint_means_no_second_read():
    assert wl.without_low_marks(_line(["hyphen", "apostrophe"])) is None
    assert wl.without_low_marks(Image.new("RGB", (100, 30), (0, 0, 0))) is None


def _rows(img):
    mask = img.convert("L").point(lambda v: 255 if v > 60 else 0)
    data, width = mask.tobytes(), mask.width
    return [data[y * width:(y + 1) * width] for y in range(mask.height)]


def _o(text, x, y, w=0.2, h=0.1):
    return {"text": text, "x": x, "y": y, "w": w, "h": h}


def test_merge_puts_back_the_front_of_a_title_the_first_read_lost():
    first = [_o("BATANGAS)", 0.50, 0.60, w=0.08), _o("8 participants", 0.35, 0.78, w=0.09)]
    second = [_o("AEROS-WH-(1250SQM BATANGAS)", 0.35, 0.60, w=0.23), _o("8 participants", 0.35, 0.78, w=0.09)]
    out = wl.merge_passes(first, second)
    assert [o["text"] for o in out] == ["AEROS-WH-(1250SQM BATANGAS)", "8 participants"]
    assert out[0]["x"] == 0.35                     # the title's own left edge, for the x filters


def test_merge_adds_a_line_the_first_read_dropped_whole():
    first = [_o("8 participants", 0.35, 0.78, w=0.09)]
    second = [_o("SAMPLE-WH-(1100SQM QC)", 0.35, 0.60, w=0.2), _o("8 participants", 0.35, 0.78, w=0.09)]
    assert [o["text"] for o in wl.merge_passes(first, second)] == ["SAMPLE-WH-(1100SQM QC)", "8 participants"]


def test_merge_never_replaces_what_the_first_read_got_whole():
    # The second read sees the text without its stops and commas: it must not win.
    first = [_o("Dr. Ana Cruz, MD", 0.35, 0.60), _o("Last seen today at 2:07 PM", 0.35, 0.78)]
    second = [_o("Dr Ana Cruz MD", 0.35, 0.60), _o("Last seen today at 2'07 PM", 0.35, 0.78)]
    assert wl.merge_passes(first, second) == first
    # A different text that merely is longer isn't "the same title with its front back".
    first = [_o("CAVITE)", 0.50, 0.60, w=0.06)]
    second = [_o("Something else entirely", 0.35, 0.60, w=0.25)]
    assert [o["text"] for o in wl.merge_passes(first, second)] == ["CAVITE)"]


def test_merge_folds_ocr_lookalikes_when_comparing():
    first = [_o("QUEZON CITY)", 0.50, 0.60, w=0.1)]
    second = [_o("LONG-CS-(1O,OOOSQM, QUEZ0N CITY)", 0.35, 0.60, w=0.3)]
    assert wl.merge_passes(first, second)[0]["text"].startswith("LONG-CS-(")


def test_merge_leaves_two_lines_side_by_side_alone():
    # Sidebar text and the header on one row: a wide second-read line spanning both is unsafe.
    first = [_o("Chats", 0.02, 0.60, w=0.04), _o("CAVITE)", 0.50, 0.60, w=0.06)]
    second = [_o("Chats IDEA-WH-(2500SQM CAVITE)", 0.02, 0.60, w=0.54)]
    assert [o["text"] for o in wl.merge_passes(first, second)] == ["Chats", "CAVITE)"]


def test_merge_joins_the_front_and_tail_the_first_read_got_of_one_title():
    # At 16 px: "BEN-WH-(1,000-2,000SQM, RIZAL)" came back as "BEN-WH-(1" and "RIZAL)".
    first = [_o("BEN-WH-(1", 0.35, 0.60, w=0.07), _o("RIZAL)", 0.52, 0.60, w=0.05),
             _o("8 participants", 0.35, 0.78, w=0.09)]
    second = [_o("BEN-WH-(1 000-2 OOOSQM RIZAL)", 0.35, 0.60, w=0.22), _o("8 participants", 0.35, 0.78, w=0.09)]
    assert [o["text"] for o in wl.merge_passes(first, second)] == ["BEN-WH-(1 000-2 OOOSQM RIZAL)", "8 participants"]
    # Pieces that the second read doesn't hold in that order are left alone.
    second = [_o("RIZAL) something BEN-WH-(1", 0.35, 0.60, w=0.22)]
    assert [o["text"] for o in wl.merge_passes(first, second)][:2] == ["BEN-WH-(1", "RIZAL)"]
