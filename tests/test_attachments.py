"""Attachments in an open chat: every one is listed, with what it is when that can be read.

Regression, 2026-12-28 and 2027-01-02: backread_chat left out PDFs and every other file. Viber's
UI tree gives such a message only a row (FeedDelegate) with the buttons beside the bubble, and
_messages kept only rows with a text or a "Remix image" button. Row shapes and rects below are
from the live app (1101x967 window)."""
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import viber_attachments as att  # noqa: E402
import viber_crm  # noqa: E402
import viber_ui  # noqa: E402

PANE = [308, 71, 1093, 959]
W, H = 1101, 967


def _ui(kind, cls, rect, parent=None, text=""):
    return {"type": kind, "name": "", "class": cls, "text": text, "parent": parent, "rect": list(rect)}


# Viber's dark theme: a black chat background with a pattern of thin grey doodles.
BG, MINE, THEIRS = (0, 0, 0), (83, 69, 174), (31, 36, 43)


def _chat():
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    for x in range(-H, W, 23):
        draw.line([(x, 0), (x + H, H)], fill=(52, 52, 52), width=2)
        draw.line([(x + H, 0), (x, H)], fill=(35, 35, 35), width=1)
    return img


def _noise(size, seed=0):
    w, h = size
    img = Image.new("RGB", size)
    img.putdata([(30 + (x * 7 + seed * 31) % 200, 20 + (y * 5 + seed * 17) % 200, (x * (y + seed)) % 200)
                 for y in range(h) for x in range(w)])
    return img


class Feed:
    """A chat built from rows: (height, kind, content, mine). Each scroll up moves everything down
    by `step`. OCR sees only what is on screen, and the bubbles are drawn. Once scrolled, the
    parts of a bubble are `loose` under the chat pane, as on the live app."""
    TOP, BOTTOM = 143, 888

    def __init__(self, rows, step=300, loose=True):
        self.rows, self.step, self.offset, self.clicks, self.ocr_reads = rows, step, 0, [], 0
        self.loose = loose

    def _laid_out(self):
        bottom = self.BOTTOM + self.offset
        for n, (height, kind, content, mine) in reversed(list(enumerate(self.rows))):
            box = [755, bottom - height + 4, 1077, bottom - 4] if mine else [360, bottom - height + 4, 682, bottom - 4]
            yield n, box, kind, content, mine
            bottom -= height

    def elements(self):
        els = [_ui("Pane", "StackView", PANE), _ui("Edit", "QQuickTextEdit", [320, 900, 760, 940], 0)]
        loose = self.loose and self.offset
        for n, (l, t, r, b), kind, content, mine in self._laid_out():
            if b < 71 or t > (1100 if loose and kind == "text" else 959):
                continue
            row, mid = (0 if loose else len(els)), (t + b) / 2
            if not loose:
                els.append(_ui("Group", "FeedDelegate", [308, t - 4, 1093, b + 4], 0))
            if kind == "notice":
                continue
            if kind == "text":
                els.append(_ui("Edit", "TextEditItem", [l + 12, t + 8, r - 12, b - 20], row, content))
            heart, forward = (725, 691) if mine else (686, 720)
            if 71 < mid < 959:
                els.append(_ui("Group", "QQuickLoader", [heart, mid - 13, heart + 26, mid + 13], row))
            if kind == "photo" and n % 2 and b < 959:  # only some have it, and only on screen
                els.append(_ui("Button", "RemixImageButton", [l + 12, b - 32, l + 115, b - 8], row))
            if kind != "text" and 71 < mid < 959:
                els.append(_ui("Button", "RoundIconButton", [forward, mid - 13, forward + 26, mid + 13], row))
        return els

    def observe(self, region=None):
        self.ocr_reads += 1
        out = []
        for _, (l, t, _, _), kind, content, _ in self._laid_out():
            for i, line in enumerate(content if kind == "file" else []):
                y = t + 8 + i * 20
                if self.TOP <= y and y + 14 <= self.BOTTOM:
                    out.append({"text": line, "x": (l + 60) / W, "y": y / H, "w": 200 / W, "h": 14 / H})
        return out

    def screenshot(self):
        img = _chat()
        for n, (l, t, r, b), kind, _, mine in self._laid_out():
            if kind == "photo":
                img.paste(_noise((r - l, b - t), n), (l, t))
            elif kind != "notice":
                img.paste(MINE if mine else THEIRS, (l, t, r, b))
        return img

    def scroll(self, area, notches):
        total = sum(r[0] for r in self.rows)
        by = self.step or 81 * notches     # the live app moves 81 px a notch
        self.offset = max(0, min(self.offset + (by if notches > 0 else -10 ** 6),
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


def photo(mine=False, height=210):
    return (height, "photo", "", mine)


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
    assert out["messages"][-1]["kind"] == "attachment" and out["last_from"] == "them"


def test_an_attachment_of_unknown_side_is_never_deleted(use, monkeypatch):
    fake = use(Feed([text("a"), STICKER]))
    monkeypatch.setattr(fake, "screenshot", lambda: _chat())
    assert viber_ui.list_messages()["messages"][-1]["from_unsure"]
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


@pytest.mark.parametrize("loose", [True, False])
@pytest.mark.parametrize("step", [170, 310, None])
def test_backread_keeps_every_attachment_once_and_in_order(use, loose, step):
    # Live 2027-01-02: once scrolled, the parts of a bubble are loose, so a PDF further up was
    # still missed; and a run of photos collapsed into fewer.
    rows = [DATE, text("first")]
    for i in range(14):
        rows.append(pdf(f"Plan for unit {chr(65 + i) * 6}.pdf", mine=i % 3 == 0))
    rows += [text("middle"), *(photo() for _ in range(7)), text("after"), STICKER, pdf("Last one.docx"),
             photo(True), photo(True, 160), *(text(f"t{i}", i % 2 == 0) for i in range(12))]
    use(Feed(rows, step=step, loose=loose))
    out = viber_ui.backread()
    got = [(m["from"], m.get("name") or m["text"] or m["kind"]) for m in out["messages"]]
    want = [("me" if r[3] else "them", {"file": r[2] and r[2][0], "photo": "image", "blank": "attachment"}.get(r[1], r[2]))
            for r in rows if r[1] != "notice"]
    assert got == want and out["reached_top"] and out["gaps"] == 0
    assert not any("cut" in m or "y" in m for m in out["messages"])


def test_a_message_keeps_its_number_for_the_actions(use):
    fake = use(Feed([text("old"), pdf("x.pdf"), text("new")]))
    assert viber_ui._message(1)["text"] == "new" and viber_ui._message(3)["text"] == "old"
    m = viber_ui._message(2)
    x, y = viber_ui._press_point(m)
    assert 360 < x < 695 and m["row"][1] < y < m["row"][3] and fake.clicks == []


def _lines(*rows):
    """OCR lines as the live app gave them: text, x, y, w, h, normalized."""
    return [{"text": t, "x": x * W, "y": y * H, "w": w * W, "h": h * H} for t, x, y, w, h in rows]


NARROW = [308, 71, 792, 959]                     # the chat pane with the info panel open


def _read(els, lines, bubbles, pane=NARROW):
    """The messages of a captured screen; `bubbles` = (rect, colour or None for a picture)."""
    img = _chat()
    for (l, t, r, b), colour in bubbles:
        img.paste(colour or _noise((r - l, b - t)), (l, t) if colour is None else (l, t, r, b))
    msgs = viber_ui._messages([_ui("Pane", "StackView", pane), *els])
    for m in msgs:
        if m.get("row"):
            viber_ui._identify(m, lines, img)
    return [{**viber_ui._row(m)} for m in msgs]


def _btn(cls, *rect, parent=0):
    return _ui("Button" if "Button" in cls else "Group", cls, rect, parent)


def test_live_scrolled_up_pdf_under_deleted_notices():
    got = _read([_btn("RoundIconButton", 445, 312, 471, 338), _btn("QQuickLoader", 479, 312, 505, 338)],
                _lines(("You deleted this message", .5740, .2720, .1203, .0124), ("Lease.pdf", .5177, .3092, .1762, .0150),
                       ("1.3 MB", .5177, .3314, .0391, .0114), ("5:28 PM V/", .6381, .3547, .0554, .0098)),
                [([600, 251, 776, 283], MINE), ([509, 287, 776, 363], MINE)])
    assert got == [{"from": "me", "kind": "file", "text": "", "name": "Lease.pdf", "size": "1.3 MB"}]


def test_live_album_is_one_message_and_its_empty_rows_are_not():
    row = [308, 357, 792, 855]
    els = [_ui("Group", "FeedDelegate", [308, 855, 792, 2517], 0), _ui("Group", "FeedDelegate", row, 0),
           *(_ui("Group", "FeedDelegate", [308, 357, 792, 2019], 0) for _ in range(4)),
           _btn("RoundIconButton", 416, 595, 442, 621, parent=2)]
    clock = [("1:49 PM", x, y, .04, .01) for x, y in
             ((.6362, .5243), (.4877, .6939), (.6367, .6939), (.4877, .8635), (.6362, .8635))]
    assert _read(els, _lines(*clock), [([446, 361, 776, 855], None)]) == [
        {"from": "me", "kind": "image", "text": "", "count": 5}]


def test_live_videos_with_the_length_read_without_its_colon():
    theirs = [_ui("Group", "FeedDelegate", [308, 284, 792, 562], 0), _btn("RoundIconButton", 583, 412, 609, 438, parent=1),
              _btn("QQuickLoader", 523, 412, 549, 438, parent=1), _btn("QQuickLoader", 553, 412, 567, 438, parent=1)]
    got = _read(theirs, _lines(("022", .3551, .3139, .0182, .0093), ("\u2022 1243 AM", .4087, .5579, .0477, .0103)),
                [([360, 289, 519, 561], None)])
    assert got == [{"from": "them", "kind": "video", "text": "", "length": "0:22"}]
    ours = [_ui("Group", "FeedDelegate", [308, 507, 792, 639], 0), _btn("RoundIconButton", 506, 566, 532, 592, parent=1),
            _btn("QQuickLoader", 540, 566, 566, 592, parent=1)]
    got = _read(ours, _lines(("546", .5472, .5527, .0177, .0093)), [([570, 519, 776, 639], None)])
    assert got == [{"from": "me", "kind": "video", "text": "", "length": "5:46"}]


@pytest.mark.parametrize("words, side", [("Outgoing call", "me"), ("Missed call", "them"), ("Incoming call", "them")])
def test_live_call_pill_says_whose_it_was(words, side):
    got = _read([_ui("Group", "FeedDelegate", [308, 756, 792, 821], 0), _btn("RoundIconButton", 606, 781, 634, 809, parent=1)],
                _lines((words, .4260, .8066, .0745, .0155), ("7 11:13AM", .4269, .8268, .0613, .0114)),
                [([453, 768, 646, 821], THEIRS)])
    assert got[0]["kind"] == "call" and got[0]["from"] == side


def test_live_scrolled_up_photos():
    # My Notes: a select circle stacked on the forward button, no "Remix image" button.
    got = _read([_btn("AbstractButton", 543, 318, 563, 338), _btn("RoundIconButton", 540, 342, 566, 368)],
                _lines(("( 1205 AM W", .6194, .4074, .0708, .0165)), [([570, 265, 776, 421], None)])
    assert got == [{"from": "me", "kind": "image", "text": ""}]
    # With the button and a caption: one message, not two; the buttons are at its middle.
    got = _read([_btn("RemixImageButton", 582, 599, 685, 623), _ui("Edit", "TextEditItem", [570, 632, 772, 699], 0, "3BR unit"),
                 _btn("RoundIconButton", 480, 495, 506, 521), _btn("QQuickLoader", 514, 495, 540, 521),
                 _ui("Group", "FeedDelegate", [308, 940, 792, 1258], 0)], [], [])
    assert got == [{"from": "me", "kind": "image", "text": "3BR unit"}]


WIDE = [308, 71, 1093, 959]


def test_live_text_right_under_a_photo_is_its_own_message():
    got = _read([_btn("RemixImageButton", 372, 370, 475, 394), _btn("RoundIconButton", 694, 245, 720, 271),
                 _btn("QQuickLoader", 660, 245, 686, 271), _ui("Edit", "TextEditItem", [372, 414, 509, 433], 0, "ok po"),
                 _btn("QQuickLoader", 525, 423, 551, 449)], [], [], WIDE)
    assert [(m["kind"], m["text"]) for m in got] == [("image", ""), ("text", "ok po")]


def test_live_big_album_counts_the_ones_behind_the_plus():
    times = [("- 1:49 PM" if not i else "1:49 PM", x, y, .04, .01) for i, (x, y) in enumerate(
        (x, y) for y in (.6184, .7311, .8438) for x in (.3778, .4768, .5758))]
    got = _read([_btn("RoundIconButton", 693, 659, 719, 685)], _lines(*times, ("+6", .5640, .7999, .0241, .0186)),
                [([360, 508, 690, 836], None)], WIDE)
    assert got == [{"from": "them", "kind": "image", "text": "", "count": 15}]


def test_live_pdf_cut_by_the_feeds_bottom_with_a_text_below_the_window():
    got = _read([_ui("Edit", "TextEditItem", [372, 967, 819, 1005], 0, "next one"), _ui("Edit", "QQuickTextEdit", [400, 919, 900, 940], 0),
                 _btn("RoundIconButton", 746, 873, 772, 899), _btn("QQuickLoader", 780, 873, 806, 899)],
                _lines(("Lease.pd(", .7911, .8893, .1530, .0150), ("1.3 MB", .7911, .9116, .0391, .0114)),
                [([810, 848, 1077, 924], MINE)], WIDE)
    assert got == [{"from": "me", "kind": "file", "text": "", "name": "Lease.pd(", "size": "1.3 MB", "cut": True}]


@pytest.mark.parametrize("down", [0, 9, 60])      # the text's top just inside the feed, or below it
def test_live_link_card_cut_by_the_feeds_bottom_is_one_message(down):
    # Live 2027-01-02: the card's picture was listed as a photo of ours, and the text lost its link.
    els = [_ui("Edit", "QQuickTextEdit", [320, 924, 760, 950], 0),
           _btn("RoundIconButton", 689, 813 + down, 715, 839 + down),
           _btn("QQuickLoader", 723, 813 + down, 749, 839 + down),
           _btn("QQuickLoader", 753, 813 + down, 767, 839 + down),
           _ui("Edit", "TextEditItem", [791, 909 + down, 1061, 1042 + down], 0, "see https://example.com/a")]
    assert _read(els, [], [([771, 600 + down, 1077, 907], None)], PANE) == [
        {"from": "me", "kind": "text", "text": "see https://example.com/a", "attachment": "link"}]


def test_a_file_above_a_separate_link_text_stays_a_file():
    els = [_ui("Edit", "QQuickTextEdit", [320, 924, 760, 950], 0),
           _ui("Edit", "TextEditItem", [791, 780, 1061, 808], 0, "here po"),
           _btn("RoundIconButton", 689, 850, 715, 876), _btn("QQuickLoader", 723, 850, 749, 876),
           _ui("Edit", "TextEditItem", [791, 915, 1061, 1042], 0, "see https://example.com/a")]
    got = _read(els, [], [([771, 825, 1077, 901], MINE)], PANE)
    assert [m["kind"] for m in got] == ["text", "attachment"]


def test_a_picture_cut_by_the_message_boxs_border_is_cut():
    img = _chat()
    img.paste(_noise((306, 307)), (771, 600))
    img.paste((42, 46, 50), (308, 907, 1093, 908))
    img.paste(BG, (308, 908, 1093, 912))
    got = att.extent(img, [689, 813, 767, 839], True, (308, 143, 1093, 912), BG)
    assert got[1] > 912


def test_live_scrolled_up_link_card_keeps_its_link():
    got = _read([_ui("Edit", "TextEditItem", [497, 364, 764, 611], 0, "here po https://drive.google.com/x"),
                 _btn("RoundIconButton", 421, 439, 447, 465), _btn("QQuickLoader", 455, 439, 481, 465)], [], [])
    assert [(m["kind"], m["attachment"]) for m in got] == [("text", "link")]


def test_a_file_name_split_by_ocr_is_put_together():
    got = att.join_line(_lines(("Ana Cruz -", .3479, .7828, .07, .0150), ("Lease draft.docx", .435, .7830, .09, .0150),
                               ("13.0 KB", .3488, .8056, .0418, .0109)))
    assert [o["text"] for o in got] == ["Ana Cruz - Lease draft.docx", "13.0 KB"]


def test_a_wide_bubble_of_theirs_isnt_mine():
    # A wide bubble in a small window puts its buttons past the middle of the pane.
    els = [_ui("Group", "FeedDelegate", [308, 400, 792, 480], 0), _btn("QQuickLoader", 700, 427, 726, 453, parent=1)]
    got = _read(els, _lines(("Quotation.xlsx", .36, .425, .27, .0150)), [([360, 404, 696, 476], THEIRS)])
    assert got == [{"from": "them", "kind": "file", "text": "", "name": "Quotation.xlsx"}]


@pytest.mark.parametrize("lines, height, want", [
    (["Contract.pdf", "1.3 MB", "5:28 PM"], 76, {"kind": "file", "name": "Contract.pdf", "size": "1.3 MB"}),
    (["Floor plan . DWG", "820 KB"], 76, {"kind": "file", "name": "Floor plan.DWG", "size": "820 KB"}),
    (["README", "12 KB", "5:28 PM"], 76, {"kind": "file", "name": "README", "size": "12 KB"}),
    (["0:34"], 250, {"kind": "attachment", "seen": "0:34"}),       # not in the corner: in the picture
    (["0:07", "5:28 PM"], 60, {"kind": "voice", "length": "0:07"}),
    (["17:28"], 60, {"kind": "attachment", "seen": "17:28"}),      # maybe just the time
    (["Missed call", "219 PM"], 60, {"kind": "call", "seen": "Missed call"}),
    (["Site plan (l).pdf"], 76, {"kind": "file", "name": "Site plan (1).pdf"}),
    (["GIF"], 200, {"kind": "gif"}),
    (["Location"], 200, {"kind": "location", "seen": "Location"}),
    (["5:28 PM"], 200, {"kind": "attachment"}),
    ([], 200, {"kind": "attachment"}),
])
def test_classify(lines, height, want):
    assert att.classify(lines, height) == want


def test_picture_or_sticker():
    box = (781, 323, 1077, 571)
    img = _chat()
    assert att.picture_kind(img, box, BG) is None                    # an empty bubble
    img.paste(_noise((296, 248)), (781, 323))
    assert att.picture_kind(img, box, BG) == "image"
    img = _chat()
    img.paste(_noise((200, 160)), (830, 365))                        # a picture with the chat around it
    assert att.picture_kind(img, box, BG) == "sticker"
    assert att.picture_kind(img, (781, -40, 1077, 200), BG) is None  # cut off: can't tell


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
