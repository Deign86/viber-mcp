"""Pure-Python helpers for the Windows backend (no OS imports, so unit-testable anywhere)."""

from __future__ import annotations

import math


def normalize_viber_url(url: str) -> str:
    """Windows Viber wants the '+' in `number=+63...` percent-encoded."""
    return url.replace("number=+", "number=%2B")


def exe_from_command(command: str) -> str | None:
    """The program in a registry shell command such as the viber:// handler's
    `"C:\\Users\\me\\AppData\\Local\\Viber\\Viber.exe" "%1"` (quoted or not); None if it
    doesn't name an .exe."""
    command = (command or "").strip()
    if command.startswith('"'):
        exe = command[1:].split('"', 1)[0]
    else:
        lowered = command.lower()
        end = lowered.find(".exe")
        exe = command[:end + 4] if end >= 0 else ""
    return exe if exe.lower().endswith(".exe") else None


def split_line(words, gap_factor: float = 3.0):
    """Split one OCR line into segments wherever there's a big horizontal gap.

    Windows OCR can join the sidebar and the conversation into a single "line" when they sit
    at the same height; the domain logic filters by x-position, so they must be separate.

    `words`: iterable of (text, x, y, w, h) in pixels, left to right.
    Returns a list of (text, x, y, w, h).
    """
    segs: list[dict] = []
    cur: dict | None = None
    for text, x, y, w, h in words:
        if cur is None:
            cur = {"text": text, "l": x, "t": y, "r": x + w, "b": y + h, "h": h}
            continue
        gap = x - cur["r"]
        if gap > gap_factor * max(h, cur["h"]):
            segs.append(cur)
            cur = {"text": text, "l": x, "t": y, "r": x + w, "b": y + h, "h": h}
        else:
            cur["text"] += " " + text
            cur["r"] = max(cur["r"], x + w)
            cur["t"] = min(cur["t"], y)
            cur["b"] = max(cur["b"], y + h)
            cur["h"] = max(cur["h"], h)
    if cur is not None:
        segs.append(cur)
    return [(s["text"], s["l"], s["t"], s["r"] - s["l"], s["b"] - s["t"]) for s in segs]


def to_observations(segments, img_w: float, img_h: float) -> list[dict]:
    """Convert pixel segments to the Backend contract: normalized {text, x, y} (+ w, h)."""
    obs = [
        {"text": t, "x": x / img_w, "y": y / img_h, "w": w / img_w, "h": h / img_h}
        for t, x, y, w, h in segments
        if t.strip()
    ]
    obs.sort(key=lambda o: (o["y"], o["x"]))
    return obs


def region_box(region, img_w: int, img_h: int, min_side: int = 48):
    """Pixel crop box (l, t, r, b) for a normalized `region` of a `img_w` x `img_h` capture, or
    None for the whole image (no region, a region covering it, or one too small to OCR)."""
    if region is None:
        return None
    l, t, r, b = region
    box = (max(0, math.floor(l * img_w)), max(0, math.floor(t * img_h)),
           min(img_w, math.ceil(r * img_w)), min(img_h, math.ceil(b * img_h)))
    if box == (0, 0, img_w, img_h):
        return None
    if box[2] - box[0] < min_side or box[3] - box[1] < min_side:
        return None
    return box


def offset_observations(obs: list[dict], box, img_w: int, img_h: int) -> list[dict]:
    """Map observations normalized over the crop `box` back to the whole `img_w` x `img_h`
    capture, so callers see the same coordinates whether or not a region was used."""
    l, t, r, b = box
    sx, sy = (r - l) / img_w, (b - t) / img_h
    ox, oy = l / img_w, t / img_h
    return [{**o, "x": ox + o["x"] * sx, "y": oy + o["y"] * sy,
             "w": o.get("w", 0) * sx, "h": o.get("h", 0) * sy} for o in obs]


def ad_close_point(elements: list[dict]) -> tuple[float, float] | None:
    """The ✕ of Viber's "Sponsored" ad box (bottom of the chat list), or None if no ad shows.
    While it shows, Qt's UIA tree loops back on itself and drops the chat pane, so the message
    box, send button and messages can't be found ("No chat is open"). The ✕ sits 24px in from the
    ad's right edge, 16px below its top; the flag (report ad) is further left — never click that."""
    ad = next((e for e in elements if e["type"] == "Document" and e["class"] == "QObject"
               and 280 <= e["rect"][2] - e["rect"][0] <= 320
               and 230 <= e["rect"][3] - e["rect"][1] <= 270), None)
    return (ad["rect"][2] - 24, ad["rect"][1] + 16) if ad else None


def is_remix_later(control_type: str, cls: str, name: str) -> bool:
    """Viber's ChatGPT "Remix your image" pop-up's "Maybe later" button. The pop-up shows after
    photos are posted and covers the window, so the search click never reaches the search box
    ("No matching contact/chat found for 'APG CLIENTS'"). Only ever "Maybe later" — "Remix image"
    sends the picture to ChatGPT."""
    return (control_type in ("Button", "ButtonControl") and cls.startswith("ModalButton")
            and name.strip().lower() == "maybe later")


def remix_close_point(elements: list[dict]) -> tuple[float, float] | None:
    """Where to click "Maybe later" on the Remix image pop-up (see is_remix_later), or None."""
    later = next((e for e in elements if is_remix_later(e["type"], e["class"], e["name"])), None)
    if later is None:
        return None
    r = later["rect"]
    return (r[0] + r[2]) / 2, (r[1] + r[3]) / 2


def promo_close_point(elements: list[dict]) -> tuple[float, float] | None:
    """The ✕ of Viber's "Discover a Premium Experience" (Viber Plus) pop-up, or None. Closing the
    Sponsored ad opens it, and it covers the chat so every later click misses. Recognised by its
    "Take me there" button; the ✕ is the pop-up's icon button (never "Take me there")."""
    for i, e in enumerate(elements):
        if e["type"] != "Window" or e["class"] != "QQuickPopupItem":
            continue
        kids = [k for k in elements if k["parent"] == i]
        if any(k["type"] == "Button" and k["name"].strip().lower() == "take me there" for k in kids):
            close = next((k for k in kids if k["type"] == "Button" and k["class"] == "IconButton"), None)
            if close:
                r = close["rect"]
                return (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
    return None


# Size Viber gets when it has to be moved onto the main screen (its usual desktop layout).
HOME_SIZE = (1100, 967)


def placement_on_primary(win_rect, primary_work, min_share: float = 0.5):
    """Where to put Viber's window so it's on the main screen, or None if it already is.

    win_rect / primary_work are (left, top, right, bottom) screen rects; primary_work is the
    main monitor's work area (taskbar excluded). A window with less than `min_share` of its area
    on the main screen (on a second monitor, a disconnected or switched-off one, or off screen
    after a display change) is moved there, centred, at HOME_SIZE capped to the work area.
    Viber drawn on a monitor that's off captured black (2026-12-05), so every tool failed.
    """
    l, t, r, b = win_rect
    pl, pt, pr, pb = primary_work
    area = max(0, r - l) * max(0, b - t)
    ix = max(0, min(r, pr) - max(l, pl))
    iy = max(0, min(b, pb) - max(t, pt))
    if area and ix * iy >= min_share * area:
        return None
    w = min(HOME_SIZE[0], pr - pl)
    h = min(HOME_SIZE[1], pb - pt)
    x = pl + (pr - pl - w) // 2
    y = pt + (pb - pt - h) // 2
    return x, y, w, h


# A whole-window capture whose every channel stays at or below this is "black": Viber always
# draws text, icons or its purple splash, so that's never a real frame.
BLANK_MAX = 12

DISPLAY_OFF = ("Viber's window captured black: the PC's display is off or asleep{locked}, so "
               "Viber isn't drawing. It was woken up but stayed black. Wake the PC, turn the "
               "monitor on{unlock}, then try again (restarting Viber won't help).")


def blank_capture(extrema) -> bool:
    """True for an all-black capture, from PIL's `Image.getextrema()`: per band (min, max) for a
    multi-band image, one (min, max) for a single band. With the display off or asleep Qt draws
    nothing and PrintWindow returns black (2026-12-06, 2026-12-08: every tool failed and a
    Viber restart didn't help)."""
    if not extrema:
        return False
    bands = [extrema] if isinstance(extrema[0], (int, float)) else list(extrema)
    return all(hi <= BLANK_MAX for _, hi in bands)


def display_off_message(locked: bool) -> str:
    return DISPLAY_OFF.format(locked=" or the PC is locked" if locked else "",
                              unlock=" and unlock it" if locked else "")


# ---- Header titles Windows OCR drops ------------------------------------------------------
# Windows OCR throws away a whole token that mixes letters with a number holding a thousands
# comma: the header "AEROS-WH-(1,250SQM, BATANGAS)" came back as just "BATANGAS)" (live,
# 2026-12-08, and the same on a CI runner with a rendered title), at every scale and inverted.
# Without the commas the same title reads (0 of 15 such titles before, 15 of 15 after, ordinary
# titles and the line under them unchanged). So small regions are read twice, the second time
# from a copy with the commas painted out, and `merge_passes` takes from that copy only what
# the first read lost.
_OCR_FOLD = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})


def _fold(text: str) -> str:
    return "".join(ch for ch in text.translate(_OCR_FOLD).lower() if ch.isalnum())


def _components(mask_rows: list[bytes]) -> list[tuple[int, int, int, int]]:
    """Bounding boxes (l, t, r, b), right/bottom exclusive, of the 8-connected ink blobs in
    `mask_rows` (one bytes object per row, non-zero = ink). Run-based, so a 1100 x 150 band
    takes a few milliseconds."""
    parent: list[int] = []
    boxes: list[list[int]] = []

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    prev: list[tuple[int, int, int]] = []
    for y, row in enumerate(mask_rows):
        cur: list[tuple[int, int, int]] = []
        x, width = 0, len(row)
        while True:
            start = _next_ink(row, x, width)
            if start < 0:
                break
            end = start
            while end < width and row[end]:
                end += 1
            label = len(parent)
            parent.append(label)
            boxes.append([start, y, end, y + 1])
            for p_start, p_end, p_label in prev:
                if p_start <= end and p_end >= start:      # touching, diagonals included
                    a, b = find(label), find(p_label)
                    if a != b:
                        parent[a] = b
            cur.append((start, end, label))
            x = end
        prev = cur
    merged: dict[int, list[int]] = {}
    for label, (l, t, r, b) in enumerate(boxes):
        root = find(label)
        box = merged.get(root)
        if box is None:
            merged[root] = [l, t, r, b]
        else:
            box[0], box[1], box[2], box[3] = min(box[0], l), min(box[1], t), max(box[2], r), max(box[3], b)
    return [tuple(box) for box in merged.values()]


def _next_ink(row: bytes, start: int, width: int) -> int:
    stripped = row[start:].lstrip(b"\x00")
    return -1 if not stripped else width - len(stripped)


def low_mark_boxes(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """The commas and full stops among glyph `boxes`: a small blob that sits on the baseline of
    the glyph to its left (its top below that glyph's middle, its bottom at or under the
    glyph's bottom). Hyphens (mid-height), apostrophes and the dots of i and j (high) and
    brackets (tall) are not."""
    glyphs = sorted(boxes)
    marks = []
    for l, t, r, b in glyphs:
        w, h = r - l, b - t
        best = None
        for gl, gt, gr, gb in glyphs:
            gh = gb - gt
            if gh < 8 or gr > l + 1 or l - gr > max(6, gh // 2):
                continue
            if gb < t or gt > b:                       # not on the same line of text
                continue
            if best is None or gr > best[2]:
                best = (gl, gt, gr, gb)
        if best is None:
            continue
        gh = best[3] - best[1]
        if w <= max(3, gh * 0.4) and h <= gh * 0.6 and t >= best[1] + gh * 0.55 \
                and best[3] - 1 <= b <= best[3] + gh * 0.45:
            marks.append((l, t, r, b))
    return marks


def without_low_marks(img, threshold: int = 100):
    """A copy of PIL image `img` with every comma and full stop painted over in the background
    colour, or None when there's none to paint. `threshold` is how far from the background a
    pixel must be to count as ink: at 60 the soft edge of a "2" joins the comma after it and
    "(2,500SQM" stayed unread; 90-120 read 15 of 15 such titles at 16-24 px on a CI runner."""
    gray = img.convert("L")
    histogram = gray.histogram()
    background = max(range(256), key=histogram.__getitem__)
    mask = gray.point(lambda v: 255 if abs(v - background) > threshold else 0)
    width, height = mask.size
    data = mask.tobytes()
    rows = [data[y * width:(y + 1) * width] for y in range(height)]
    marks = low_mark_boxes(_components(rows))
    if not marks:
        return None
    out = img.copy()
    fill = _background_colour(img, background)
    for l, t, r, b in marks:
        out.paste(fill, (max(0, l - 1), max(0, t - 1), min(width, r + 1), min(height, b + 1)))
    return out


def _background_colour(img, gray_level: int):
    if img.mode == "L":
        return gray_level
    return (gray_level,) * 3 + ((255,) if img.mode == "RGBA" else ())


def merge_passes(first: list[dict], second: list[dict], max_gap: float = 0.2) -> list[dict]:
    """Observations of the normal read, repaired from the read without commas. Only this is
    taken from `second`: a line whose text ends with what `first` read at that place and has
    more before it (the dropped front of a title), a line that joins the pieces `first` read
    of it (front and tail, the middle dropped; pieces at most `max_gap` of the width apart, so
    never the sidebar and the header), and a line where `first` read nothing. Everything
    `first` read whole stays as it was."""
    out = [dict(o) for o in first]
    for extra in second:
        ex0, ex1 = extra["x"], extra["x"] + extra.get("w", 0)
        ey = extra["y"] + extra.get("h", 0) / 2
        near = sorted((o for o in out
                       if abs((o["y"] + o.get("h", 0) / 2) - ey)
                       <= max(o.get("h", 0), extra.get("h", 0), 1e-6) * 0.6
                       and o["x"] < ex1 and o["x"] + o.get("w", 0) > ex0), key=lambda o: o["x"])
        if not near:
            out.append(dict(extra))
            continue
        more = _fold(extra["text"])
        pieces = [_fold(o["text"]) for o in near]
        if not all(pieces) or len(more) <= sum(map(len, pieces)):
            continue
        if len(near) == 1:
            joins = more.endswith(pieces[0])
        else:
            gaps = [b["x"] - (a["x"] + a.get("w", 0)) for a, b in zip(near, near[1:])]
            at, joins = 0, more.startswith(pieces[0]) and more.endswith(pieces[-1]) \
                and max(gaps) <= max_gap
            for piece in pieces:                       # every piece, in order
                at = more.find(piece, at)
                if at < 0:
                    joins = False
                    break
                at += len(piece)
        if joins:
            for o in near[1:]:
                out.remove(o)
            near[0].update(extra)
    out.sort(key=lambda o: (o["y"], o["x"]))
    return out
