"""What an attachment bubble in an open chat is (pure: no Viber, no OCR calls of its own).

Viber's UI tree shows a file, video, voice message, sticker, ... only by the small round buttons
beside the bubble (forward, like, select), centred on its height: no text, name or type. A photo
often has no more than that either. In the newest messages each bubble's parts are under a row
(`FeedDelegate`); once scrolled, they are loose under the chat pane. What it is comes from what the bubble shows: its OCR'd lines (file name,
size, length) and, when there are none, its pixels. Whatever can't be told stays "attachment":
it's reported as unrecognised, never dropped.
"""

from __future__ import annotations

import difflib
import re

UNKNOWN = "attachment"
# The buttons beside a bubble (forward, like, delivered) are ~20-26 px; bigger ones are inside it.
_SIDE_BUTTON_MAX = 40
_BUBBLE_MARGIN = 16      # between my bubbles and the pane's right edge
_TALL = 110              # a file or voice bubble is ~76 px high; photos and videos are taller

_EXT = (r"pdf|docx?|dotx?|xlsx?|xlsm|csv|pptx?|ppsx?|txt|rtf|odt|ods|odp|pages|numbers|key|zip|rar|7z|"
        r"jpe?g|png|gif|webp|heic|bmp|tiff?|svg|psd|ai|eps|dwg|dxf|skp|kmz|kml|mp4|mov|avi|mkv|3gp|"
        r"webm|mp3|m4a|wav|ogg|aac|amr|html?|xml|json|apk|exe|msi|eml|msg|vcf|ics")
_FILE_NAME = re.compile(rf"^(.*\S)\s?\.\s?({_EXT})$", re.I)
_SIZE = re.compile(r"^(\d+(?:[.,]\d+)?)\s?(bytes|[KMG]?B)$", re.I)
# A bubble's own time as OCR gives it: "5:28 PM V/" (the ticks), "- 1:49 PM", "227 PM", "9.S6AM".
_TIME = r"\d{1,2}[:.]?[\dS]{2}\s?[AP]\.?M\b"
_CLOCK = re.compile(rf"^\W{{0,3}}{_TIME}\W*\w?\W*$", re.I)
_MORE = re.compile(r"^\+\s?(\d{1,3})$")   # over an album's last visible photo
_LENGTH_NO_COLON = re.compile(r"^(\d{1,2})([0-5]\d)$")
_LENGTH = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}$")
_CALL = re.compile(r"\b(missed|incoming|outgoing|cancell?ed|declined|unanswered)\b.*\bcall\b", re.I)
DELETED = re.compile(r"\bdeleted this message\b|\bmessage (was|has been) deleted\b", re.I)
_LOCATION = re.compile(r"^(my |shared |live )?location$", re.I)
_CONTACT = re.compile(r"^(shared )?contact$", re.I)


def side_buttons(kids: list[dict]):
    """The box around the small buttons beside a row's bubble, or None."""
    rects = [k["rect"] for k in kids if is_side_button(k)]
    return _union(rects) if rects else None


def is_side_button(e: dict) -> bool:
    l, t, r, b = e["rect"]
    return (e["class"] in ("RoundIconButton", "AbstractButton", "QQuickLoader")
            and r - l <= _SIDE_BUTTON_MAX and b - t <= _SIDE_BUTTON_MAX)


def _union(rects) -> list:
    return [min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects)]


def clusters(elements: list[dict]) -> list[dict]:
    """Loose side buttons grouped per bubble, top to bottom: {"rect", "forward"}. One bubble's are
    level with each other, or (My Notes) the select circle sits just above the forward button."""
    out: list[dict] = []
    for e in sorted((e for e in elements if is_side_button(e)), key=lambda e: e["rect"][1] + e["rect"][3]):
        rect, circle = e["rect"], e["class"] == "AbstractButton"
        last = out[-1] if out else None
        if last is not None:
            level = abs(_cy(last["rect"]) - _cy(rect)) <= 4
            stacked = last["circle"] != circle and rect[1] - last["rect"][3] <= 6
            if level or stacked:
                last["rect"] = _union([last["rect"], rect])
                last["forward"] |= e["class"] == "RoundIconButton"
                continue
        out.append({"rect": list(rect), "circle": circle, "forward": e["class"] == "RoundIconButton"})
    return out


def _cy(rect) -> float:
    return (rect[1] + rect[3]) / 2


def assign(items: list[tuple], groups: list[dict], bottom_edge: float = float("inf")) -> tuple[list, list[dict]]:
    """Which buttons belong to which text/photo: ([buttons or None per item], the groups left
    over, which are bubbles with neither). `items` are (top, bottom, is a photo), top to bottom. An
    item stands at the bottom of its bubble and the buttons at the bubble's middle, so an item's
    buttons are the last ones no lower than its own bottom. The own buttons of a text reaching
    below `bottom_edge` may be off the window: then the ones above it are another bubble's."""
    left = list(groups)
    mine: list = []
    above = float("-inf")
    for top, bottom, photo in items:
        found = [g for g in left if above < _cy(g["rect"]) <= bottom + 8]
        if found and not photo and bottom > bottom_edge and found[-1]["forward"] and _cy(found[-1]["rect"]) < top - 10:
            found = []
        mine.append(found[-1] if found else None)
        if found:
            left.remove(found[-1])
        above = bottom + 8
    return mine, left


def card_buttons(text: list, others: list[list], groups: list[dict]) -> dict | None:
    """The buttons of the link card whose text (rect) reaches below the feed: the card's picture
    is above it, so they stand above the text too. A card's text is 16-24 px from the
    buttons, and nothing else is inside the bubble they are the middle of."""
    above = [g for g in groups if _cy(g["rect"]) < text[1]]
    if not above or not above[-1]["forward"]:
        return None
    group = above[-1]
    (l, _, r, _), middle = group["rect"], _cy(group["rect"])
    if min(abs(text[0] - r - 20), abs(l - text[2] - 20)) > 10:
        return None
    top, bottom = 2 * middle - text[3] - 10, text[3] + 10
    inside = [_cy(g["rect"]) for g in groups if g is not group] + [o[3] for o in others]
    return None if any(top < y < bottom for y in inside) else group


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
    """Do the buttons leave room for a bubble on one side only? Then `looks_mine` is right."""
    if buttons is None:
        return False
    mine, theirs = pane[2] - _BUBBLE_MARGIN - buttons[2], buttons[0] - pane[0] - 52
    return min(mine, theirs) < 60 or max(mine, theirs) > 500


def side_of(lines: list[dict], buttons) -> bool | None:
    """True = the bubble's text is right of its buttons (mine), False = left, None = can't tell."""
    if buttons is None:
        return None
    left = sum(o["w"] for o in lines if o["x"] + o["w"] <= buttons[0] + 4)
    right = sum(o["w"] for o in lines if o["x"] >= buttons[2] - 4)
    return None if left == right else right > left


def join_line(lines: list[dict]) -> list[dict]:
    """OCR pieces of one printed line put back together: OCR splits "Lease - Final copy.docx" at
    its wide gaps, which left only "copy.docx" as the name."""
    out: list[dict] = []
    for o in sorted(lines, key=lambda o: o["x"]):
        last = next((p for p in out if abs((p["y"] + p["h"] / 2) - (o["y"] + o["h"] / 2)) <= 5
                     and -4 <= o["x"] - (p["x"] + p["w"]) <= 40), None)
        if last is None:
            out.append(dict(o))
        else:
            last["text"] += " " + o["text"]
            last["w"] = o["x"] + o["w"] - last["x"]
    return sorted(out, key=lambda o: o["y"])


def classify(lines: list[str], height: float, corner: str = "") -> dict:
    """{"kind", "name"?, "size"?, "length"?, "seen"?} from the lines drawn in a bubble (top to
    bottom). `corner` = the line in its top left corner, where a video shows its length.
    "attachment" = can't tell; `seen` is then what could be read in it."""
    lines = [" ".join(s.split()) for s in lines if s.strip()]
    clocks = sum(bool(_CLOCK.match(s)) for s in lines)
    lines = [s for s in lines if not _CLOCK.match(s)]
    name = next((m for s in lines if (m := _FILE_NAME.match(s))), None)
    sizes = [s for s in lines if _SIZE.match(s)]
    if name:
        # OCR reads the "(1)" of a second copy as "(l)".
        stem = re.sub(r"\(([\dlI|]{1,2})\)$", lambda m: f"({re.sub('[lI|]', '1', m.group(1))})", name.group(1))
        out = {"kind": "file", "name": f"{stem}.{name.group(2)}"}
        return {**out, "size": sizes[0]} if sizes else out
    whole = " ".join(lines)
    if _CALL.search(whole):
        return {"kind": "call", "seen": whole}
    if height >= _TALL:
        corner = _LENGTH_NO_COLON.sub(r"\1:\2", corner.strip())  # "0:22" is often read "022"
        if _LENGTH.match(corner):
            return {"kind": "video", "length": corner}
        if clocks > 1:  # an album: every photo has its own time
            more = next((int(m.group(1)) for s in lines if (m := _MORE.match(s))), 0)
            return {"kind": "image", "count": clocks + more}
    length = next((s for s in lines if _LENGTH.match(s)), None)
    # Without AM/PM on the row's own time, "17:28" could be that time and not a length.
    if length and clocks and height < _TALL:
        return {"kind": "voice", "length": length}
    if sizes and height < _TALL:  # a file whose name has no extension, or one OCR lost
        other = [s for s in lines if s not in sizes and sum(c.isalnum() for c in s) > 2]
        return {"kind": "file", **({"name": other[-1]} if other else {}), "size": sizes[0]}
    if corner.upper() == "GIF" or any(s.upper() == "GIF" for s in lines):
        return {"kind": "gif"}
    if any(_LOCATION.match(s) for s in lines):
        return {"kind": "location", "seen": whole}
    if any(_CONTACT.match(s) for s in lines):
        return {"kind": "contact", "seen": whole}
    return {"kind": UNKNOWN, **({"seen": whole} if whole else {})}


def background(img, pane, view):
    """The chat's background colour: the commonest one in the strip at the pane's right edge,
    which no bubble reaches. The background can have a pattern (thin grey doodles on black)."""
    l, t, r, b = (round(v) for v in (pane[2] - 14, view[1], pane[2] - 4, view[3]))
    l, t, r, b = max(0, l), max(0, t), min(r, img.width), min(b, img.height)
    if r <= l or b <= t:
        return None
    colours = img.crop((l, t, r, b)).convert("RGB").getcolors((r - l) * (b - t))
    return max(colours)[1]


def _bare(data: bytes, bg) -> float:
    """How much of these RGB pixels is the background's own colour. At least 60% of a patch of
    chat background is, whatever its pattern; of a bubble or a picture next to nothing."""
    near = sum(abs(data[i] - bg[0]) <= 3 and abs(data[i + 1] - bg[1]) <= 3 and abs(data[i + 2] - bg[2]) <= 3
               for i in range(0, len(data), 3))
    return near * 3 / len(data)


def _patch_drawn(img, bg, x, y, w, h) -> bool | None:
    x, y = round(x), round(y)
    if bg is None or x < 0 or y < 0 or x + w > img.width or y + h > img.height:
        return None
    return _bare(img.crop((x, y, x + w, y + h)).convert("RGB").tobytes(), bg) < 0.35


def side_drawn(img, buttons, bg, view) -> bool | None:
    """True = a bubble is drawn right of the buttons (mine), False = left, None = can't tell."""
    y = min(_cy(buttons) - 8, view[3] - 18)
    right = _patch_drawn(img, bg, buttons[2] + 10, y, 14, 16)
    left = _patch_drawn(img, bg, buttons[0] - 24, y, 14, 16)
    return None if None in (right, left) or right == left else right


def extent(img, buttons, mine: bool, view, bg) -> tuple[float, float] | None:
    """(top, bottom) of the bubble beside the buttons, by its pixels: up and down from its middle
    until the chat's background shows. None when nothing is drawn there. A bubble reaching out
    of `view` gets its true end from its other half (the buttons are at its middle)."""
    x = round(buttons[2] + 16 if mine else buttons[0] - 48)
    top, bottom = max(0, round(view[1])), min(img.height, round(view[3]))
    middle = round(_cy(buttons))
    if bg is None or x < 0 or x + 32 > img.width or not top < middle < bottom:
        return None
    data = img.crop((x, top, x + 32, bottom)).convert("RGB").tobytes()

    def reach(step):
        end, blank, y = middle, 0, middle
        while top <= y < bottom and blank < 3:  # two bubbles are 4 px apart
            if _bare(data[(y - top) * 96:(y - top + 1) * 96], bg) < 0.35:
                end, blank = y, 0
            else:
                blank += 1
            y += step
        # (how far, did it run out of the view). Live: the view's last 5 rows are the message
        # box's border, so a cut bubble seems to end just above them.
        return abs(end - middle), blank < 3 or (step > 0 and bottom - end <= 8)
    (up, up_out), (down, down_out) = reach(-1), reach(1)
    half = max(up, down) if up_out or down_out else min(up, down)
    return (middle - half, middle + half) if half >= 8 else None


def shift_error(before, after, box, dy: float) -> float:
    """How badly `after` fits `before` moved down by `dy` px, inside `box` (0 = exactly)."""
    from PIL import ImageChops, ImageStat
    l, t, r, b = (round(v) for v in box)
    dy = round(dy)
    if b - t - dy < 40:
        return 255.0
    a = before.crop((l, t, r, b - dy)).convert("L")
    c = after.crop((l, t + dy, r, b)).convert("L")
    return ImageStat.Stat(ImageChops.difference(a, c)).mean[0]


def picture_kind(img, box, bg) -> str | None:
    """"image" when `box` of the screenshot is filled by a picture, "sticker" when a picture
    stands there on the chat's own background `bg`, None when it's neither. `box` must be a
    bubble that is fully on screen."""
    l, t, r, b = (round(v) for v in box)
    if bg is None or b - t < _TALL or r - l < _TALL or l < 0 or t < 0 or r > img.width or b > img.height:
        return None
    inside = img.crop((l + 12, t + 12, r - 12, b - 12)).convert("RGB").resize((48, 48)).tobytes()
    colours = len({tuple(v >> 4 for v in inside[i:i + 3]) for i in range(0, len(inside), 3)})
    if colours < 24:  # a card: a few flat colours
        return None
    differ = sum(bool(_patch_drawn(img, bg, x, y, 8, 8)) for x in (l + 14, r - 22) for y in (t + 14, b - 22))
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


def surely_same(a: dict, b: dict) -> bool:
    """`same`, and by its words: a photo or a cut-off file could be any other."""
    return same(a, b) and bool(a["text"] or (a.get("name") and b.get("name") and not (a.get("cut") or b.get("cut"))))


def better(a: dict, b: dict) -> dict:
    """Of two readings of one message, the one that saw more of it."""
    def score(m):
        return (not m.get("cut"), not m.get("from_unsure"), UNKNOWN not in (m["kind"], m.get("attachment")), bool(m.get("name")), bool(m.get("size")), m.get("count", 0))
    return b if score(b) > score(a) else a


def label(m: dict) -> str:
    """A message in a few words, for results: its text, else "(file: plan.pdf)"."""
    if m["text"]:
        return m["text"]
    return f"({m['kind']}: {m['name']})" if m.get("name") else f"({m['kind']})"
