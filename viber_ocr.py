"""Read the visible Viber conversation via the platform backend's window capture + OCR.

Platform-neutral: all capture/OCR lives in the backend; this module just formats the
observations into the shapes the tools return.
"""

from __future__ import annotations

import re
import time
from itertools import pairwise

from backends import OCRError, get_backend

__all__ = ["OCRError", "observe", "read_open_chat", "read_chat_list", "scroll_and_read",
           "chat_rows", "row_stamp"]

# The chat-list sidebar occupies roughly the left third of the window (a fixed pixel width, so
# the fraction shrinks on wide windows: `_sidebar_fraction` reads the real edge when it can).
_SIDEBAR_MAX_X = 0.30


def observe(region=None) -> list[dict]:
    """Return OCR observations of the Viber window: [{"text", "x", "y"}], top-to-bottom.
    `region` (normalized l, t, r, b) lets the backend OCR only that part — a hint, so filter."""
    return get_backend().observe(region)


def read_open_chat() -> dict:
    """OCR the visible Viber window; return its recognized lines and joined text."""
    obs = observe()
    lines = [o["text"] for o in obs]
    return {"line_count": len(lines), "lines": lines, "text": "\n".join(lines)}


# OCR mangles the colon ("1243 PM", "1-25 PM", "9.49 AM"), so it's optional.
_ROW_TIME = re.compile(r"(\d{1,2}[:.\-]?\d{2}\s*[AP]M|yesterday|monday|tuesday|wednesday|thursday|"
                       r"friday|saturday|sunday|\d{1,2}/\d{1,2}/\d{4})$", re.I)


# OCR look-alikes inside a clock time ("5:0TPM" for 5:01 PM): only the digit positions are folded.
_TIME_LOOKALIKE = re.compile(r"([0-9OoIlT|S]{1,2})([:.\-]?)([0-9OoIlT|S]{2})(\s*[AP]M)$", re.I)
_DIGIT_FOLD = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "T": "1", "|": "1", "S": "5"})
_DAYS = ("yesterday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _day_lookalike(word: str) -> str | None:
    """A day stamp OCR'd with a letter or two wrong ("Yosterday", "Yostorday" on macOS, 2026-10-28):
    same length and first letter as the day, at most 2 letters off. Only the long days: a short
    one is too close to ordinary words ("Sundae")."""
    w = word.lower()
    for day in _DAYS:
        if len(day) >= 7 and len(w) == len(day) and w[0] == day[0] \
                and sum(a != b for a, b in zip(w, day)) <= 2:
            return day.capitalize()
    return None


def row_stamp(text: str) -> str | None:
    """The time/day stamp of a chat-list / search-result row ("11:02 AM", "Yesterday"), ignoring
    a short prefix such as the OCR'd read tick ("W 10:13 AM", "v'/ 12:43 PM"); None if it isn't one.
    A time OCR'd with look-alike letters for digits ("5:0TPM") is read as the time it shows."""
    t = text.strip()
    m = _ROW_TIME.search(t)
    if m and m.start() <= 4:
        return m.group(1)
    m = _TIME_LOOKALIKE.search(t)
    if m and m.start() <= 4 and any(c.isdigit() for c in m.group(1) + m.group(3)):
        h, sep, mm, ampm = m.groups()
        folded = f"{h.translate(_DIGIT_FOLD)}{sep}{mm.translate(_DIGIT_FOLD)}{ampm}"
        if _ROW_TIME.fullmatch(folded):
            return folded
    words = t.split()
    if words and len(t) - len(words[-1]) <= 4:
        return _day_lookalike(words[-1])
    return None


_TICK_WORDS = {"w", "v", "vv", "ww", "v'", "v/", "v'/"}


def _ticked(stamp: dict, line: list[dict]) -> bool:
    """Does the row's stamp line carry the sent/read tick Viber draws only on OUR last message?
    OCR renders it as a short prefix on the stamp ("W 12:28 PM") or as its own tiny word ("w")
    between the name and the time."""
    t = stamp["text"].strip()
    m = _ROW_TIME.search(t)
    if m and m.start() > 0 and t[:m.start()].strip():
        return True
    return any(o is not stamp and o["x"] < stamp["x"] and o["text"].strip().lower() in _TICK_WORDS
               for o in line)


def split_name_stamps(obs: list[dict], stamp_x: float, right_x: float) -> list[dict]:
    """Split OCR pieces that read a row's name and its time stamp as one line ("Mark Anthony
    Sant... ~/ 7:59 PM", seen with Vision on macOS) into a name piece and a stamp piece, so the
    row grouping sees the stamp. Only pieces that start left of `stamp_x` and reach the stamp
    column (`right_x`) are split, and never a preview: a line just under a real stamp (the row's
    second line) or one with a "Sender:" prefix. A tick between the name and the time stays on
    the stamp (it marks our own last message). Pure."""
    stamps_y = [o["y"] for o in obs if o["x"] >= stamp_x and row_stamp(o["text"])]
    out = []
    for o in obs:
        t = o["text"].strip()
        m = _ROW_TIME.search(t)
        w = o.get("w", 0.0)
        if m is None or m.start() <= 4 or o["x"] >= stamp_x or o["x"] + w < right_x \
                or any(0 < o["y"] - y <= 0.035 for y in stamps_y):
            out.append(o)
            continue
        head = t[:m.start()].rstrip()
        if ":" in head.split()[0] if head.split() else False:  # "Kru: …", "Me: …" — a preview
            out.append(o)
            continue
        tick = re.search(r"(?:^|\s)(\S{1,3})$", head)
        if tick and (not any(c.isalnum() for c in tick.group(1)) or tick.group(1).lower() in _TICK_WORDS):
            name, stamp = head[:tick.start(1)].rstrip(), f"{tick.group(1)} {m.group(1)}"
        else:
            name, stamp = head, m.group(1)
        if not name:
            out.append(o)
            continue
        frac = len(name) / len(t)
        sx = max(o["x"] + w * frac, stamp_x + 0.001)
        out.append({**o, "text": name, "w": w * frac})
        out.append({**o, "text": stamp, "x": sx, "w": max(0.0, o["x"] + w - sx)})
    return out


_ROW_H = 0.085       # a chat-list row's height as a fraction of the window (about 73 pt)
_LIST_TOP_Y = 0.18   # below the search box, folder icons and the All/Unread filter pills
_BADGE_RE = re.compile(r"^\d{1,3}$")


# A preview in our own voice: staff introduce the company; the other side never does.
_OUR_VOICE = re.compile(r"\balpha\s+prem|\bi'?m\s+the\s+admin\b|\badmin\s+po\s+ng\b", re.I)
_NOT_A_NAME = {"unknown", "group", "the", "and", "mam", "sir"}


def _addresses(preview: str, name: str) -> bool:
    """Does `preview` speak to the row's own contact by name ("Noted po, Ms. Rita.")? Only we do
    that in their chat. Whole words of 3+ letters; placeholder names don't count."""
    words = {w for w in re.findall(r"[a-zà-ÿ]{3,}", name.lower())} - _NOT_A_NAME
    said = set(re.findall(r"[a-zà-ÿ]{3,}", preview.lower()))
    return bool(words & said)


def _row(name: str, stamp: dict | None, line: list[dict], under: list[dict], y: float,
         sidebar_right: float, text_x: float | None = None) -> dict:
    """One chat row from its name line's OCR pieces and the lines under it (see chat_rows).
    `text_x` is where the list's text column starts: short pieces left of it are what OCR made
    of the avatar ("O", "V"), not part of the preview."""
    badge = next((o for o in under if o["x"] > sidebar_right * 0.75
                  and _BADGE_RE.match(o["text"].strip())), None)
    preview = " ".join(o["text"].strip() for o in under
                       if o is not badge and o["x"] < sidebar_right * 0.85
                       and not (text_x is not None and o["x"] < text_x - 0.012
                                and len(o["text"].strip()) <= 2))
    # The sent/read tick is tiny and OCR sometimes drops it (live, 2026-12-08: "Rita ·
    # Noted po, Ms. Rita. Thank you…" came back as theirs). What the text proves still holds:
    # a preview that names the contact or introduces the company is ours.
    ours_by_text = bool(_OUR_VOICE.search(preview)) or (":" not in preview[:30] and _addresses(preview, name))
    if preview.lower().startswith("me:"):
        last_from = "me"
    elif stamp is not None:
        last_from = "me" if _ticked(stamp, line) or ours_by_text else "them"
    else:  # the tick sits by the hidden time: only a lone tick OCR'd on its own says it's ours
        last_from = "me" if ours_by_text or any(o["text"].strip().lower() in _TICK_WORDS for o in line) else None
    return {"name": name, "time": row_stamp(stamp["text"]) if stamp else None, "preview": preview,
            "unread": int(badge["text"]) if badge else 0, "last_from": last_from, "y": y}


def _split_rows(below: list[dict], top: float, pitch: float | None) -> list[list[dict]]:
    """Split the lines under a row's name line (top to bottom) wherever the next row height
    starts: [this row's own lines, then each unstamped row's lines]. One part without a pitch."""
    parts = [[]]
    for o in below:
        if pitch and o["y"] - top >= 0.75 * pitch:
            top = o["y"]
            parts.append([])
        parts[-1].append(o)
    return parts


def chat_rows(obs: list[dict], sidebar_right: float = _SIDEBAR_MAX_X) -> list[dict]:
    """Group the sidebar's OCR lines into chat rows: {name, time, preview, unread, last_from, y}.

    A row starts at a line that ends with a time/day stamp near the sidebar's right edge; the
    name is the leftmost text on that line and the preview is the lines under it until the next
    stamp. Rows are all one height (the smallest gap between stamps), so text a row height or
    more under a name line is the next row even when OCR saw no stamp there: Viber's floating
    "back to top" button covers the bottom row's time (live, 2026-10-31: that row merged into
    the preview above). Such a row has `time` None. `unread` is the badge count (a bare number
    at the right edge, 0 if none). `last_from` is "me" when the preview starts with "Me:" or
    the stamp carries our sent/read tick, else "them" — None for a row whose time is hidden
    (its tick is too) — best-effort from OCR. `y` is the name line's normalized top, for
    clicks. Pure."""
    # Viber's "Sponsored" ad box covers the bottom of the list (the Windows backend closes it,
    # macOS shows it): nothing from its label down belongs to a chat.
    ad = min((o["y"] for o in obs if o["text"].strip().lower() == "sponsored"
              and o["x"] < sidebar_right * 0.6 and o["y"] > _LIST_TOP_Y), default=None)
    left = sorted((o for o in split_name_stamps(obs, sidebar_right * 0.55, sidebar_right * 0.8)
                   if o["x"] < sidebar_right and o["y"] > _LIST_TOP_Y
                   and (ad is None or o["y"] < ad - 0.005)),
                  key=lambda o: o["y"])
    stamps = [o for o in left if o["x"] > sidebar_right * 0.55 and row_stamp(o["text"])]
    gaps = [b["y"] - a["y"] for a, b in pairwise(stamps) if b["y"] - a["y"] > 0.024]
    pitch = min(gaps) if gaps else None
    # Where the text column starts (names and previews share it; the avatar is left of it):
    # the usual x of the long names. A short name ("kim", "Ana") is told from the tick and the
    # avatar's junk by starting there.
    long_names = sorted(min((o for o in left if abs(o["y"] - st["y"]) < 0.012 and o["x"] < st["x"]
                             and len(o["text"].strip()) > 3), key=lambda o: o["x"], default=st)["x"]
                        for st in stamps)
    long_names = [x for x in long_names if x < sidebar_right * 0.55]
    text_x = long_names[len(long_names) // 2] if long_names else None
    rows = []
    for i, stamp in enumerate(stamps):
        end = stamps[i + 1]["y"] - 0.012 if i + 1 < len(stamps) else 1.0
        line = [o for o in left if abs(o["y"] - stamp["y"]) < 0.012]
        names = [o for o in line if o["x"] < stamp["x"] and (
            len(o["text"].strip()) > 3
            or (text_x is not None and abs(o["x"] - text_x) <= 0.012 and len(o["text"].strip()) >= 2
                and o["text"].strip().lower() not in _TICK_WORDS))]
        first = min(names, key=lambda o: o["x"]) if names else stamp
        below = [o for o in left if stamp["y"] + 0.012 <= o["y"] < end]
        own, *unstamped = _split_rows(below, first["y"], pitch)
        rows.append(_row(first["text"].strip() if names else "", stamp, line, own, first["y"],
                         sidebar_right, text_x))
        for part in unstamped:
            top = part[0]["y"]
            line = [o for o in part if o["y"] - top < 0.012]
            name = min((o for o in line if o["x"] < sidebar_right * 0.55),
                       key=lambda o: o["x"], default=None)
            if name is not None:  # nothing at the name's place: the floating button, not a row
                rows.append(_row(name["text"].strip(), None, line,
                                 [o for o in part if o["y"] - top >= 0.012], name["y"], sidebar_right,
                                 text_x))
    if ad is not None:
        # A row the ad cuts off may have its unread badge or preview hidden: leave it out
        # (scroll_chat_list brings it into view whole).
        rows = [r for r in rows if r["y"] < ad - _ROW_H]
    return rows


def mark_staff(rows: list[dict], staff: list[str]) -> list[dict]:
    """`rows` of chat_rows with last_from "staff" where the preview names a colleague as the
    sender ("Bea Santos: ito po photos"): in a GC that's us, not the client (live, 2026-12-09:
    such a row read as "them"). `staff` are the colleagues' Viber names; a name the sidebar
    cut short still matches by its start (5+ characters). Pure."""
    keys = [k for k in (_name_key(n) for n in staff) if k]
    out = []
    for row in rows:
        sender, colon, _ = (row.get("preview") or "")[:40].partition(":")
        key = _name_key(sender) if colon else ""
        if key and row.get("last_from") != "me" and any(
                key == k or (len(key) >= 5 and k.startswith(key)) for k in keys):
            row = {**row, "last_from": "staff"}
        out.append(row)
    return out


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.translate(_LOOKALIKE).lower())


_LOOKALIKE = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})


def _chat_pane(elements: list[dict]):
    """The element whose left edge is where the chat list ends: the SplitView (Windows), else the
    chat pane's StackView (macOS's accessibility tree has no SplitView)."""
    return (next((e for e in elements if e["class"] == "SplitView"), None)
            or next((e for e in elements if e["class"] == "StackView"), None))


def _win_size(b) -> tuple[int, int]:
    """(width, height) of the Viber window, using window_size() when available."""
    if hasattr(b, "window_size"):
        return b.window_size()
    img = b.screenshot()
    return img.width, img.height


def _sidebar_fraction() -> float:
    """The sidebar's right edge as a fraction of the window, from the chat pane's UIA rect
    (the sidebar is a fixed pixel width); the usual fraction where UIA isn't available."""
    b = get_backend()
    try:
        pane = _chat_pane(b.elements())
        width, _ = _win_size(b)
    except (NotImplementedError, AttributeError, OCRError):
        return _SIDEBAR_MAX_X
    if pane is None or not width:
        return _SIDEBAR_MAX_X
    return pane["rect"][0] / width


_FILTER_REGION = (0, 0, 0.34, 0.25)
_FOLD = str.maketrans({"l": "i", "1": "i", "|": "i", "0": "o"})


def _click_filter(label: str) -> None:
    """Click one of the chat list's filter pills ("All", "Unread") at its OCR'd position."""
    want = label.lower().translate(_FOLD)

    def find():
        return next((o for o in observe(region=_FILTER_REGION)
                     if o["x"] < 0.2 and o["y"] < _FILTER_REGION[3]  # macOS: the pills sit at ~0.23
                     and o["text"].strip().lower().translate(_FOLD) == want), None)
    # Right after a search closes the chat list is still redrawing: look again for a moment.
    pill = find()
    deadline = time.monotonic() + 3.0
    while pill is None and time.monotonic() < deadline:
        time.sleep(0.3)
        pill = find()
    if pill is None:
        raise OCRError(f"The chat list's '{label}' filter isn't on screen (is the chat list showing?).")
    b = get_backend()
    w, h = _win_size(b)
    b.click_at((pill["x"] + pill.get("w", 0.03) / 2) * w,
               (pill["y"] + pill.get("h", 0.01) / 2) * h)
    b.wait_still()


def _leave_search() -> None:
    """Close a search left open (search box still holding text): the sidebar then shows search
    results, not the chat list. macOS keeps the search after a result is opened, so a list_chats
    after search_and_open / open_my_notes found no "Unread" pill and no chat rows."""
    b = get_backend()
    try:
        box = next((e for e in b.elements() if e["type"] == "Edit"
                    and e["class"].startswith("TextFieldItem")), None)
    except (NotImplementedError, AttributeError, OCRError):
        return
    if box is None or not box["text"].strip():
        return
    b.click_search()
    b.delete()
    if not (getattr(b, "avoid_spare_escape", False) and search_closed(b)):
        b.press_key("escape")
    b.wait_still()


def search_closed(b) -> bool:
    """No search results showing: the result-type tabs under the search box are gone."""
    try:
        return not any(e["class"] == "TabComponent" for e in b.elements())
    except (NotImplementedError, AttributeError, OCRError):
        return False


def read_chat_list(unread_only: bool = False) -> dict:
    """The left-sidebar chat list: its raw text lines plus structured rows (`chats`: name, time,
    preview, unread badge, who sent the last message). Filters OCR to the left column so the
    open conversation's text isn't mixed in. With unread_only, switches the list to Viber's
    "Unread" filter for the read and back to "All" afterwards."""
    _leave_search()
    if unread_only:
        _click_filter("Unread")
    try:
        sidebar = _sidebar_fraction()
        obs = [o for o in observe(region=(0, 0, sidebar + 0.04, 1)) if o["x"] < sidebar]
    finally:
        if unread_only:
            _click_filter("All")
    lines = [o["text"] for o in obs]
    rows = chat_rows(obs, sidebar)
    return {"line_count": len(lines), "lines": lines, "text": "\n".join(lines),
            "chats": [{k: v for k, v in r.items() if k != "y"} for r in rows],
            "filter": "unread" if unread_only else "all"}


def scroll_and_read(area: str, direction: str, amount: int) -> dict:
    """Scroll the open conversation (`area="chat"`) or the chat list (`"chats"`), then return
    what is visible there afterwards. `amount` is mouse-wheel notches (about 3 lines each)."""
    if area not in ("chat", "chats"):
        raise ValueError("area must be 'chat' or 'chats'")
    if direction not in ("up", "down"):
        raise ValueError("direction must be 'up' or 'down'")
    amount = max(1, min(int(amount), 50))
    if area == "chats":
        _leave_search()  # otherwise this scrolls the search results
    get_backend().scroll(area, amount if direction == "up" else -amount)
    time.sleep(0.8)  # let Viber load and render the newly exposed messages/rows
    result = read_chat_list() if area == "chats" else read_open_chat()
    result["scrolled"] = {"area": area, "direction": direction, "amount": amount}
    return result
