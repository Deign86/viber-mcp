"""Attachments in an open chat: every one is listed, with what it is when that can be read.

Regression, 2026-12-28 and 2027-01-02: backread_chat left out PDFs and every other file. Viber's
UI tree gives such a message only a row (FeedDelegate) with the buttons beside the bubble, and
_messages kept only rows with a text or a "Remix image" button. Row shapes and rects below are
from the live app (1101x967 window)."""
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import viber_attachments as att  # noqa: E402
import viber_crm  # noqa: E402
import viber_ui  # noqa: E402

PANE = [308, 71, 1093, 959]
W, H = 1101, 967


def _ui(kind, cls, rect, parent=None, text=""):
    return {"type": kind, "name": "", "class": cls, "text": text, "parent": parent, "rect": list(rect)}


class Feed:
    """A chat built from rows: (height, kind, content, mine). `offset` scrolls it: 0 = newest at
    the bottom, each scroll up moves everything down by `step`. OCR sees only what is on screen."""
    TOP, BOTTOM = 143, 888

    def __init__(self, rows, step=300):
        self.rows, self.step, self.offset, self.clicks, self.ocr_reads = rows, step, 0, [], 0

    def _laid_out(self):
        bottom = self.BOTTOM + self.offset
        for height, kind, content, mine in reversed(self.rows):
            yield [308, bottom - height, 1093, bottom], kind, content, mine
            bottom -= height

    def elements(self):
        els = [_ui("Pane", "StackView", PANE), _ui("Edit", "QQuickTextEdit", [320, 900, 760, 940], 0)]
        for (l, t, r, b), kind, content, mine in self._laid_out():
            if b < 71 or t > 959:
                continue
            row, mid = len(els), (t + b) / 2
            els.append(_ui("Group", "FeedDelegate", [l, t, r, b], 0))
            if kind == "notice":
                continue
            x = 751 if mine else 695
            if kind == "text":
                box = [800, t + 10, 1065, b - 10] if mine else [372, t + 10, 660, b - 10]
                els.append(_ui("Edit", "TextEditItem", box, row, content))
                els.append(_ui("Group", "QQuickLoader", [x, mid - 13, x + 26, mid + 13], row))
            else:
                els.append(_ui("Group", "QQuickLoader", [x, mid - 26, x + 20, mid - 6], row))
                els.append(_ui("Button", "RoundIconButton", [x, mid, x + 26, mid + 26], row))
        return els

    def observe(self, region=None):
        self.ocr_reads += 1
        out = []
        for (_, t, _, b), kind, content, mine in self._laid_out():
            if kind != "file":
                continue
            for i, line in enumerate(content):
                y = t + 8 + i * 20
                if self.TOP <= y and y + 14 <= self.BOTTOM:
                    out.append({"text": line, "x": (800 if mine else 400) / W, "y": y / H, "w": 200 / W, "h": 14 / H})
        return out

    def screenshot(self):
        return Image.new("RGB", (W, H), (240, 240, 240))

    def scroll(self, area, notches):
        total = sum(r[0] for r in self.rows)
        self.offset = max(0, min(self.offset + (self.step if notches > 0 else -10 ** 6),
                                 max(0, total - (self.BOTTOM - self.TOP))))

    def click_at(self, x, y, button="left", double=False):
        self.clicks.append((x, y, button))


@pytest.fixture
def use(monkeypatch):
    import backends

    def install(fake):
        clock = [0.0]
        monkeypatch.setattr(backends, "_backend", fake)
        monkeypatch.setattr(viber_ui.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
        monkeypatch.setattr(viber_ui.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(viber_ui.time, "time", lambda: clock[0])
        monkeypatch.setattr(viber_ui, "_sidebar_right_cached", lambda b, size: 308)
        import viber_ocr
        monkeypatch.setattr(viber_ocr, "_win_size", lambda b: (W, H))
        return fake
    return install


def text(t, mine=False):
    return (60, "text", t, mine)


def pdf(name, mine=False):
    return (80, "file", [name, "1.3 MB", "5:28 PM"], mine)


DATE = (32, "notice", "", False)
JOINED = (44, "notice", "", False)
STICKER = (200, "blank", "", False)


def test_a_pdf_is_listed_with_its_name_size_and_side(use):
    use(Feed([DATE, JOINED, text("here po"), pdf("Contract of Lease.pdf"), text("thank you po", True),
              pdf("Signed copy.pdf", True)]))
    out = viber_ui.list_messages()
    assert [(m["from"], m["kind"], m["text"], m.get("name"), m.get("size")) for m in out["messages"]] == [
        ("them", "text", "here po", None, None), ("them", "file", "", "Contract of Lease.pdf", "1.3 MB"),
        ("me", "text", "thank you po", None, None), ("me", "file", "", "Signed copy.pdf", "1.3 MB")]
    assert out["last_from"] == "me"


def test_an_attachment_nobody_can_read_is_reported_not_dropped(use):
    use(Feed([text("a"), STICKER]))
    out = viber_ui.list_messages()
    assert out["messages"][-1]["kind"] == "attachment"
    assert out["messages"][-1]["from_unsure"]                    # its buttons are mid-pane
    with pytest.raises(viber_ui.UIError, match="Nothing was deleted"):
        viber_ui.unsend_message(n=1)


def test_attachments_are_listed_without_ocr_too(use, monkeypatch):
    fake = use(Feed([text("a"), pdf("x.pdf")]))
    monkeypatch.setattr(fake, "observe", lambda region=None: (_ for _ in ()).throw(NotImplementedError()))
    assert [m["kind"] for m in viber_ui.list_messages()["messages"]] == ["text", "attachment"]


def test_a_chat_of_texts_costs_no_ocr(use):
    fake = use(Feed([DATE, text("a"), text("b", True)]))
    viber_ui.list_messages()
    assert fake.ocr_reads == 0


def test_backread_keeps_every_file_once_and_in_order(use):
    # Files cut by the screen's edge, files in a row, and a whole screen of nothing else.
    rows = [DATE, text("first")]
    for i in range(14):
        rows.append(pdf(f"Plan for unit {chr(65 + i) * 6}.pdf", mine=i % 3 == 0))
    rows += [text("middle"), STICKER, pdf("Last one.docx"), *(text(f"t{i}", i % 2 == 0) for i in range(12))]
    use(Feed(rows, step=310))
    out = viber_ui.backread()
    got = [m.get("name") or m["text"] or m["kind"] for m in out["messages"]]
    want = [r[2][0] if r[1] == "file" else r[2] or "attachment" for r in rows if r[1] != "notice"]
    assert got == want and out["reached_top"] and out["gaps"] == 0
    assert not any("cut" in m for m in out["messages"])


def test_a_message_keeps_its_number_for_the_actions(use):
    fake = use(Feed([text("old"), pdf("x.pdf"), text("new")]))
    assert viber_ui._message(1)["text"] == "new" and viber_ui._message(3)["text"] == "old"
    m = viber_ui._message(2)
    x, y = viber_ui._press_point(m)
    assert 360 < x < 695 and m["row"][1] < y < m["row"][3] and fake.clicks == []


def test_a_wide_bubble_of_theirs_isnt_mine(use, monkeypatch):
    # A wide bubble in a small window puts its buttons past the middle of the pane.
    row, buttons = [308, 400, 1093, 480], [835, 420, 861, 460]
    assert att.looks_mine(buttons, PANE)
    m = {"text": "", "mine": True, "view": (308, 143, 1093, 888), "row": row, "buttons": buttons,
         "pane": PANE, "rect": row, "kind": "attachment"}
    lines = [{"text": "Quotation.xlsx", "x": 400, "y": 410, "w": 300, "h": 14}]
    viber_ui._identify(m, lines, Image.new("RGB", (W, H)))
    assert m["mine"] is False and m["name"] == "Quotation.xlsx" and m["rect"][2] < 835


@pytest.mark.parametrize("lines, height, want", [
    (["Contract.pdf", "1.3 MB", "5:28 PM"], 76, {"kind": "file", "name": "Contract.pdf", "size": "1.3 MB"}),
    (["Floor plan . DWG", "820 KB"], 76, {"kind": "file", "name": "Floor plan.DWG", "size": "820 KB"}),
    (["README", "12 KB", "5:28 PM"], 76, {"kind": "file", "name": "README", "size": "12 KB"}),
    (["0:34"], 250, {"kind": "video", "length": "0:34"}),
    (["0:07", "5:28 PM"], 60, {"kind": "voice", "length": "0:07"}),
    (["17:28"], 60, {"kind": "attachment", "seen": "17:28"}),      # maybe just the time
    (["Missed call", "219 PM"], 60, {"kind": "call", "seen": "Missed call"}),
    (["You deleted this message", "5:28 PM"], 50, {"kind": "deleted"}),
    (["GIF"], 200, {"kind": "gif"}),
    (["Location"], 200, {"kind": "location", "seen": "Location"}),
    (["5:28 PM"], 200, {"kind": "attachment"}),
    ([], 200, {"kind": "attachment"}),
])
def test_classify(lines, height, want):
    assert att.classify(lines, height) == want


def _noise(size):
    w, h = size
    img = Image.new("RGB", size)
    img.putdata([((x * 7) % 200, (y * 5) % 200, (x * y) % 200) for y in range(h) for x in range(w)])
    return img


def test_a_photo_without_its_remix_button_is_an_image():
    box = (781, 323, 1077, 571)
    img = Image.new("RGB", (W, H), (240, 240, 240))
    assert att.picture_kind(img, box) is None                    # an empty bubble
    img.paste(_noise((296, 248)), (781, 323))
    assert att.picture_kind(img, box) == "image"
    img = Image.new("RGB", (W, H), (240, 240, 240))
    img.paste(_noise((200, 160)), (830, 365))                    # a picture with the chat around it
    assert att.picture_kind(img, box) == "sticker"
    assert att.picture_kind(img, (781, -40, 1077, 200)) is None  # cut off: can't tell


def test_a_cut_reading_joins_the_whole_one_but_other_files_dont():
    whole = {"from": "them", "kind": "file", "text": "", "name": "Contract.pdf"}
    cut = {"from": "me", "kind": "attachment", "text": "", "cut": True}
    assert att.same(whole, cut) and att.better(cut, whole) is whole
    assert att.same(whole, {**whole, "name": "Contrect.pdf"})    # one letter misread
    assert not att.same(whole, {**whole, "name": "Floor plan.pdf"})
    assert not att.same(whole, {**whole, "kind": "voice"})
    assert not att.same(whole, {"from": "them", "kind": "text", "text": ""})


def test_something_sent_with_a_caption_and_a_link_preview():
    def row(caption, height):
        return [_ui("Pane", "StackView", PANE), _ui("Group", "FeedDelegate", [308, 200, 1093, 200 + height], 0),
                _ui("Edit", "TextEditItem", [372, 200 + height - 40, 660, 200 + height - 20], 1, caption),
                _ui("Button", "RoundIconButton", [700, 250, 726, 276], 1)]
    get = lambda *a: viber_ui._messages(row(*a))[0]  # noqa: E731
    assert get("see https://x.example/a", 300)["attachment"] == "link"
    assert get("ito po yung unit", 300)["attachment"] == "attachment"
    assert "attachment" not in get("ito po yung unit", 60)
    assert get("ito po yung unit", 300)["kind"] == "text"        # callers look texts up by kind


def test_crm_digest_lists_the_files():
    messages = [{"from": "them", "kind": "text", "text": "hi po"}, {"from": "me", "kind": "image", "text": ""},
                {"from": "them", "kind": "file", "text": "", "name": "LOI.pdf", "size": "1 MB"}]
    out = viber_crm.snapshot({"title": "Ana", "is_group": False}, {"messages": messages, "reached_top": True})
    assert out["attachments"] == [{"from": "them", "kind": "file", "name": "LOI.pdf"}]
    assert out["counts"]["photos"] == 1 and out["last_from"] == "them"
