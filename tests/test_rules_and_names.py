"""Similar names never pass as the right chat, and the sending tools refuse rule breaks themselves."""
import asyncio

import pytest

import server
import viber_gc
import viber_rules
import viber_send
import viber_ui
from test_regressions import _obs, _open_chat_with
from test_right_chat import HeaderBackend, _install
from viber_send import SendError, _title_is

GC = "JANE-WH-(240SQM, LAS PINAS)"


def _header(name):
    return [_obs(name, 0.35, 0.083), _obs("Last seen today at 12:55 PM", 0.35, 0.106)]


# ------------------------------------------------------------------- similar names


@pytest.mark.parametrize("shown, wanted", [
    ("Mark Santos", "Mark"), ("Mark", "Mark Santos"), ("Marko", "Mark"),
    ("JANE-WH-(240SQM, PASIG)", "JANE-WH"), ("JANE-WH-(240SQM, PASIG)", "JANE-WH-(240"),
    ("Maria Cristina Santos Reyes", "Maria Cristina Santos"), ("Maria Cristina San...", "Maria Cristina Santos"),
])
def test_a_similar_name_is_not_the_chat(monkeypatch, shown, wanted):
    # Found by reading the code, 2026-12-28: any prefix counted, so with "Mark Santos" open a
    # message for "Mark" was sent to him.
    fake = _install(monkeypatch, HeaderBackend(_header(shown)))
    with pytest.raises(SendError, match="only similar.*full name or number"):
        viber_send.reply("hello po", expect_chat=wanted)
    assert fake.calls == [] and fake.messages == []


def test_a_client_gc_name_viber_cut_off_is_still_the_chat():
    full = "TESTCLIENT-WH-(300SQM, PASIG CITY)"
    assert _title_is("TESTCLIENT-WH-(300S...", full)
    assert _title_is("TESTCLIENT-WH-(300SQ", full)       # OCR missed the dots
    assert _title_is(full, "TESTCLIENT-WH-(3…")          # copied from the chat list
    assert not _title_is("Mar...", "Jean Alpha")
    assert _title_is("Mark Santos", "Mark", loose=True) and not _title_is("Mark Santos", "Jean", loose=True)


def test_a_virtual_office_gc_name_viber_cut_off_is_still_the_chat(monkeypatch):
    # Live 2026-12-28: this GC's own full name was refused, because its name has no "(".
    full = "CLIENT-VIRTUALOFFICE"
    _install(monkeypatch, HeaderBackend(_header("CLIENT-VIRTUALOFF...")))
    assert viber_send.require_open_chat(full)["open"]
    assert _title_is("CLIENT-VIRTUALOFF", full)          # OCR missed the dots
    assert _title_is(full, "CLIENT-VIRTUAL…")            # copied from the chat list
    assert not _title_is("CLIENT-VIRTUALOFF...", "CLIENT")
    assert not _title_is("CLIENT-VIRTUALOFF...", "CLIENTS-VIRTUALOFFICE")
    assert not _title_is("CLIENT-V...", full)            # too little of the type to tell
    assert not _title_is(full, full + " 2")
    with pytest.raises(SendError, match="'CLIENT-VIRTUALOFF...' works too"):
        viber_send.require_open_chat("CLIENT")


def test_a_search_row_that_was_cut_off_returns_the_whole_name(monkeypatch):
    # The whole name is what expect_chat needs next.
    _install(monkeypatch, HeaderBackend(_header("Maria Cristina Santos Reyes")))
    monkeypatch.setattr(viber_send, "type_search_query", lambda name: None)
    monkeypatch.setattr(viber_send, "_await_results", lambda name: ([], ("Maria Cristina Sant...", 0.2, 5)))
    monkeypatch.setattr(viber_send.backend, "click_result", lambda y: None, raising=False)
    assert viber_send._search_open("Maria Cristina") == ("Maria Cristina Santos Reyes", 5)


def _open_mark(monkeypatch, pages):
    fake, clock = _open_chat_with(monkeypatch, pages, "+639170000000")
    monkeypatch.setattr(viber_send, "resolve_recipient", lambda to: ("+639170000000", "Mark"))
    return clock


def test_a_contact_is_the_number_not_whoever_has_that_name(monkeypatch):
    # The viber:// link didn't navigate and the open chat has the same (or a longer) name.
    for name in ("Mark", "Mark Santos"):
        _open_mark(monkeypatch, [_header(name)])
        with pytest.raises(SendError, match="didn't change"):
            viber_send.open_chat("Mark")


def test_a_contact_opens_once_the_title_changed_to_their_name(monkeypatch):
    clock = _open_mark(monkeypatch, [_header("Jean Alpha"), _header("Jean Alpha"), _header("Mark")])
    assert viber_send.open_chat("Mark") == "+639170000000"
    assert clock[0] < 2.0  # no settle period


def test_search_names_the_other_chats_that_fit_as_well():
    rows = [_obs("Mark Santos", 0.08, 0.2), _obs("Mark Reyes", 0.08, 0.3), _obs("Marko Cruz", 0.08, 0.4)]
    assert viber_send._other_matches("Mark", rows, "Mark Santos") == ["Mark Reyes"]
    assert viber_send._other_matches("Mark Santos", rows, "Mark Santos") == []


# ------------------------------------------------------------- rules checked by the tools


@pytest.mark.parametrize("text, chat, why", [
    ("okay po 😊", "Jean Alpha", "emoji"),
    ("negotiable pa po 'yung rate", GC, "negotiable"),
    ("tawag na lang po kayo sa 0917 123 4567", GC, "company line"),
    ("tawag na lang po kayo sa +63 917-123-4567", GC, "company line"),
    ("Warehouse, 240 sqm\n━━━━━━━━━━━━\nOwner's Information: someone", GC, "internal part"),
])
def test_broken_rules_are_named(text, chat, why):
    assert why in viber_rules.broken(text, chat)


@pytest.mark.parametrize("text, chat", [
    ("available pa po 'yung 240 sqm, ₱50,000/month po", GC),
    ("message lang po kayo sa 0927 555 5803", GC),                     # the company's
    ("si Ma'am Ana po sasama, 0917 000 0001", GC),                     # a colleague's
    ("🏢 Company Name: ~\n👤 Name: Jane\n🏗️ Type: WH\n📱Viber: 0917 123 4567", GC),  # her own template
    ("negotiable daw po, owner 0917 123 4567", "Sir Mark/Sean"),       # internal chat
    ("negotiable po ba 'yung rate?", "+639171234567"),                 # an owner
])
def test_good_messages_pass(text, chat):
    assert viber_rules.broken(text, chat, ["+639170000001"]) == ""


@pytest.mark.parametrize("text", ["240 sqm warehouse\nRate is negotiable\nPasig",
                                  "240 sqm warehouse\nPasig\nCall 0917 123 4567"])
def test_a_listing_doc_is_checked_before_it_goes_to_a_client(monkeypatch, text):
    import viber_drive
    fake = _install(monkeypatch, HeaderBackend(_header(GC)))
    monkeypatch.setattr(viber_gc, "staff_numbers", lambda: [])
    monkeypatch.setattr(viber_drive, "get_listing", lambda fid: {
        "doc": "*Pasig, 240", "client_text": text, "photos": [{"id": "p", "name": "p.jpg"}], "videos": []})
    monkeypatch.setattr(viber_drive, "download", lambda ids: pytest.fail("nothing may be downloaded"))
    with pytest.raises(viber_drive.DriveError, match="Nothing was sent.*Pasig, 240.*Fix the doc"):
        viber_drive.send_listing("folder", expect_chat=GC)
    assert fake.calls == []


def test_client_gcs_are_told_from_other_chats():
    for name in (GC, "TPEHCARE-HOUSE-(~, QC)", "ANA-VIRTUALOFFICE", "MON-CONDO-(30SQM, MAKATI)"):
        assert viber_rules.is_client_gc(name), name
    for name in ("APG CLIENTS", "APR LISTING ONLY", "Hazel- Franchise", "Team Deign", "+639171234567"):
        assert not viber_rules.is_client_gc(name), name


def test_every_writer_checks_before_it_touches_viber(monkeypatch):
    def touched(*a, **k):
        raise AssertionError("Viber was touched")
    monkeypatch.setattr(viber_gc, "staff_numbers", lambda: [])
    for name in ("send_message", "reply", "paste_into_open_chat", "require_open_chat"):
        monkeypatch.setattr(viber_send, name, touched)
    for name in ("send_files", "reply_to_message", "edit_message", "mention"):
        monkeypatch.setattr(viber_ui, name, touched)
    bad = "sige po 😊"
    calls = {
        "send_message": {"to": "+639171234567", "text": bad}, "reply": {"text": bad}, "put_draft": {"text": bad},
        "reply_to_message": {"n": 1, "text": bad}, "edit_message": {"n": 1, "text": bad},
        "send_files": {"paths": ["x.jpg"], "caption": bad},
        "greet_with_mention": {"display_name": "Jane", "greeting": bad},
    }
    for name, args in calls.items():
        fn = getattr(server, name).__wrapped__
        extra = {} if name == "send_message" else {"expect_chat": GC}
        with pytest.raises(SendError, match="emoji"):
            fn(**args, **extra)
        if extra:
            with pytest.raises(SendError, match="Pass expect_chat"):
                fn(**{**args, "expect_chat": "  "})


def test_the_writing_rules_are_read_before_writing_and_stay_short():
    tools = {t.name: t.description for t in asyncio.run(server.mcp.list_tools())}
    for name in ("send_message", "reply", "reply_to_message", "put_draft"):
        assert viber_rules.TEXT_RULES in tools[name], name
    assert len(viber_rules.TEXT_RULES) < 400
    for word in ("'yung", "'di", "'wag", "'pag", "'to"):
        assert word in viber_rules.TEXT_RULES and word in server.SUMMARY and word in server.rules_for("replies"), word
