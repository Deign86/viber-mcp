"""What an attachment bubble in an open chat is (pure: no Viber, no OCR calls of its own).

Viber's UI tree shows a file, video, voice message, sticker, ... only as a row (`FeedDelegate`)
holding the small round buttons beside the bubble: no text, name or type. A photo often has no
more than that either. What it is comes from what the bubble shows: its OCR'd lines (file name,
size, length) and, when there are none, its pixels. Whatever can't be told stays "attachment":
it's reported as unrecognised, never dropped.
"""

from __future__ import annotations

import difflib
import re

UNKNOWN = "attachment"
# Rows with no buttons and no text are date separators and notices ("Ana joined"), 32-44 px high.
# Anything as tall as this is a bubble.
NOTICE_MAX = 80
# The buttons beside a bubble (forward, like, delivered) are ~20-26 px; bigger ones are inside it.
_SIDE_BUTTON_MAX = 40
_BUBBLE_MARGIN = 16      # between my bubbles and the pane's right edge
_TALL = 110              # a file or voice bubble is ~76 px high; photos and videos are taller

_EXT = (r"pdf|docx?|dotx?|xlsx?|xlsm|csv|pptx?|ppsx?|txt|rtf|odt|ods|odp|pages|numbers|key|zip|rar|7z|"
        r"jpe?g|png|gif|webp|heic|bmp|tiff?|svg|psd|ai|eps|dwg|dxf|skp|kmz|kml|mp4|mov|avi|mkv|3gp|"
        r"webm|mp3|m4a|wav|ogg|aac|amr|html?|xml|json|apk|exe|msi|eml|msg|vcf|ics")
_FILE_NAME = re.compile(rf"^(.*\S)\s?\.\s?({_EXT})$", re.I)
_SIZE = re.compile(r"^(\d+(?:[.,]\d+)?)\s?(bytes|[KMG]?B)$", re.I)
_CLOCK = re.compile(r"^\d{1,2}[:.]?\d{2}\s?[AP]\.?M\.?$", re.I)
_LENGTH = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}$")
_CALL = re.compile(r"\b(missed|incoming|outgoing|cancell?ed|declined|unanswered)\b.*\bcall\b", re.I)
_DELETED = re.compile(r"\bdeleted this message\b|\bmessage (was|has been) deleted\b", re.I)
_LOCATION = re.compile(r"^(my |shared |live )?location$", re.I)
_CONTACT = re.compile(r"^(shared )?contact$", re.I)


def side_buttons(kids: list[dict]):
    """The box around the small buttons beside a row's bubble, or None."""
    rects = [k["rect"] for k in kids if (k["type"] == "Button" or k["class"] == "QQuickLoader")
             and k["rect"][2] - k["rect"][0] <= _SIDE_BUTTON_MAX
             and k["rect"][3] - k["rect"][1] <= _SIDE_BUTTON_MAX]
    if not rects:
        return None
    return [min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects)]


def bubble(row, buttons, pane, mine: bool) -> list[float]:
    """Where the row's bubble is: my buttons are left of it, other people's right of it."""
    l, t, r, b = row
    if mine:
        return [buttons[2] + 4 if buttons else (pane[0] + pane[2]) / 2, t, pane[2] - _BUBBLE_MARGIN, b]
    return [pane[0] + 52, t, buttons[0] - 4 if buttons else (pane[0] + pane[2]) / 2, b]


def looks_mine(buttons, pane) -> bool:
    """Whose bubble, by its buttons' position alone. A wide bubble in a narrow window puts them
    past the middle, so `side_of` (what's drawn on each side of them) wins when it can tell."""
    return buttons is not None and (buttons[0] + buttons[2]) / 2 > (pane[0] + pane[2]) / 2


def side_is_clear(buttons, pane) -> bool:
    """Are the buttons far enough from the middle for `looks_mine` to be trusted?"""
    return buttons is not None and abs((buttons[0] + buttons[2]) / 2 - (pane[0] + pane[2]) / 2) > 100


def side_of(lines: list[dict], buttons) -> bool | None:
    """True = the bubble's text is right of its buttons (mine), False = left, None = can't tell."""
    if buttons is None:
        return None
    left = sum(o["w"] for o in lines if o["x"] + o["w"] <= buttons[0] + 4)
    right = sum(o["w"] for o in lines if o["x"] >= buttons[2] - 4)
    return None if left == right else right > left


def classify(lines: list[str], height: float) -> dict:
    """{"kind", "name"?, "size"?, "length"?, "seen"?} from the lines drawn in a bubble (top to
    bottom). "attachment" = can't tell; `seen` is then what could be read in it."""
    lines = [" ".join(s.split()) for s in lines if s.strip()]
    clock = any(_CLOCK.match(s) for s in lines)
    lines = [s for s in lines if not _CLOCK.match(s)]
    name = next((m for s in lines if (m := _FILE_NAME.match(s))), None)
    sizes = [s for s in lines if _SIZE.match(s)]
    if name:
        out = {"kind": "file", "name": f"{name.group(1)}.{name.group(2)}"}
        return {**out, "size": sizes[0]} if sizes else out
    whole = " ".join(lines)
    if _DELETED.search(whole):
        return {"kind": "deleted"}
    if _CALL.search(whole):
        return {"kind": "call", "seen": whole}
    length = next((s for s in lines if _LENGTH.match(s)), None)
    if length and height >= _TALL:
        return {"kind": "video", "length": length}
    # Without AM/PM on the row's own time, "17:28" could be that time and not a length.
    if length and clock:
        return {"kind": "voice", "length": length}
    if sizes and height < _TALL:  # a file whose name has no extension, or one OCR lost
        other = [s for s in lines if s not in sizes and sum(c.isalnum() for c in s) > 2]
        return {"kind": "file", **({"name": other[-1]} if other else {}), "size": sizes[0]}
    if any(s.upper() == "GIF" for s in lines):
        return {"kind": "gif"}
    if any(_LOCATION.match(s) for s in lines):
        return {"kind": "location", "seen": whole}
    if any(_CONTACT.match(s) for s in lines):
        return {"kind": "contact", "seen": whole}
    return {"kind": UNKNOWN, **({"seen": whole} if whole else {})}


def picture_kind(img, box) -> str | None:
    """"image" when `box` of the screenshot is filled by a picture, "sticker" when a picture
    stands there on the chat's own background, None when it's neither. `box` must be a bubble
    that is fully on screen."""
    l, t, r, b = (round(v) for v in box)
    if b - t < _TALL or r - l < _TALL or l < 0 or t < 0 or r > img.width or b > img.height:
        return None
    img = img.convert("RGB")

    def mean(x, y, size=8):
        data = img.crop((x, y, x + size, y + size)).tobytes()
        return [sum(data[c::3]) / (size * size) for c in range(3)]

    inside = img.crop((l + 12, t + 12, r - 12, b - 12)).resize((48, 48)).tobytes()
    colours = len({tuple(v >> 4 for v in inside[i:i + 3]) for i in range(0, len(inside), 3)})
    if colours < 24:  # a card: a few flat colours
        return None
    background = mean(l + 14, b + 1) if b + 9 <= img.height else None
    if background is None:
        return None
    corners = [mean(x, y) for x in (l + 14, r - 22) for y in (t + 14, b - 22)]
    differ = sum(max(abs(c[i] - background[i]) for i in range(3)) > 10 for c in corners)
    return "image" if differ >= 3 else "sticker" if differ == 0 else None


def is_attachment(m: dict) -> bool:
    return m["kind"] != "text"


def same(a: dict, b: dict) -> bool:
    """Is it the same message on two screens of a backread? Texts must be equal. An attachment
    cut off by the screen's edge, or read a little differently, still counts."""
    if {k: a.get(k) for k in ("from", "kind", "text")} == {k: b.get(k) for k in ("from", "kind", "text")} \
            and not is_attachment(a):
        return True
    if not (is_attachment(a) and is_attachment(b)) or a["text"] != b["text"]:
        return False
    if a.get("cut") or b.get("cut"):
        return True
    if a["from"] != b["from"] and not (a.get("from_unsure") or b.get("from_unsure")):
        return False
    if UNKNOWN in (a["kind"], b["kind"]):
        return True
    if a["kind"] != b["kind"]:
        return False
    x, y = a.get("name"), b.get("name")
    return not (x and y) or difflib.SequenceMatcher(None, x.lower(), y.lower()).ratio() >= 0.85


def better(a: dict, b: dict) -> dict:
    """Of two readings of one message, the one that saw more of it."""
    def score(m):
        return (not m.get("cut"), not m.get("from_unsure"), UNKNOWN not in (m["kind"], m.get("attachment")), bool(m.get("name")), bool(m.get("size")))
    return b if score(b) > score(a) else a


def label(m: dict) -> str:
    """A message in a few words, for results: its text, else "(file: plan.pdf)"."""
    if m["text"]:
        return m["text"]
    return f"({m['kind']}: {m['name']})" if m.get("name") else f"({m['kind']})"
