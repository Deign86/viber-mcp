"""viber_crm.snapshot: the CRM digest of a backread (pure), and the crm_snapshot tool."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402
import viber_crm  # noqa: E402
import viber_gc  # noqa: E402
import viber_send  # noqa: E402
import viber_ui  # noqa: E402

TEMPLATE = ("Name: Anna Cruz\nCompany Name: Bake House\nType of Property: Commercial Space\n"
            "Preferred SQM: 100\nBudget: 80k\nPreferred Location: Pasig\nViber Number: 0917 123 4567")
LISTING = "COMMERCIAL SPACE FOR LEASE – PASIG CITY\n\nFLOOR AREA: 100 sqm\nRENTAL RATE: 80,000"


def _backread(*rows, reached_top=True, gaps=0):
    return {"reached_top": reached_top, "gaps": gaps,
            "messages": [{"i": i, "from": f, "kind": k, "text": t}
                         for i, (f, k, t) in enumerate(rows, start=1)]}


def test_gc_name_parts():
    assert viber_crm.gc_name_parts("ANNA-CS-(100SQM, PASIG)") == {
        "client": "ANNA", "type": "Commercial Space", "detail": "100SQM, PASIG"}
    assert viber_crm.gc_name_parts("PETER-WH-(500+, QC/CALOOCAN)")["type"] == "Warehouse"
    # The header is OCR and long names are cut off.
    assert viber_crm.gc_name_parts("ANNA-CS-(100SQM, PA")["client"] == "ANNA"
    assert viber_crm.gc_name_parts("APG CLIENTS") == {}
    assert viber_crm.gc_name_parts("+63 917 123 4567") == {}
    assert viber_crm.gc_name_parts("Jean-Marie (work)") == {}


def test_snapshot_of_a_client_gc():
    chat = {"title": "ANNA-CS-(100SQM, PASIG)", "is_group": True, "number": ""}
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", TEMPLATE),
        ("me", "text", LISTING),
        ("me", "image", ""),
        ("me", "text", LISTING),                       # sent twice: listed once
        ("them", "text", "pwede po ba ocular sa friday"),
        ("me", "text", "sige po, i-confirm po namin")))
    assert out["kind"] == "client_gc"
    assert out["gc"]["client"] == "ANNA"
    assert out["template"]["name"] == "Anna Cruz"
    assert out["template"]["budget"] == "80k"
    assert out["listings_sent"] == ["COMMERCIAL SPACE FOR LEASE – PASIG CITY"]
    assert out["last_from"] == "us" and out["they_replied"]
    assert out["mentions"] == {"ocular": True, "loi": False, "says_broker": False, "broker_question": False}
    assert out["their_latest"] == ["pwede po ba ocular sa friday"]
    assert out["our_latest"][-1] == "sige po, i-confirm po namin"
    assert all("FOR LEASE" not in t for t in out["our_latest"])
    assert out["counts"] == {"ours": 5, "theirs": 1, "theirs_staff": 0, "photos": 1}
    assert out["complete"]


def test_snapshot_of_an_owner_chat_with_no_reply():
    chat = {"title": "+63 917 890 0890", "is_group": False, "number": "+639178900890"}
    out = viber_crm.snapshot(chat, _backread(("me", "text", "good afternoon po"), reached_top=False))
    assert out["kind"] == "one_to_one" and out["number"] == "+639178900890"
    assert out["gc"] == {} and out["template"] == {} and out["listings_sent"] == []
    assert out["last_from"] == "us" and not out["they_replied"]
    assert not out["complete"]


def test_snapshot_flags_a_broker_only_from_their_messages():
    chat = {"title": "DAN-CS-(50SQM, QC)", "is_group": True}
    ours = viber_crm.snapshot(chat, _backread(("me", "text", "broker po ako")))
    theirs = viber_crm.snapshot(chat, _backread(("them", "text", "Broker po ako, may client ako")))
    assert not ours["mentions"]["says_broker"]
    assert theirs["mentions"]["says_broker"]


def test_snapshot_shortens_long_messages_and_keeps_the_newest():
    chat = {"title": "X", "is_group": False}
    rows = [("them", "text", f"msg {i} " + "x" * 400) for i in range(10)]
    out = viber_crm.snapshot(chat, _backread(*rows))
    assert len(out["their_latest"]) == viber_crm.TAIL
    assert out["their_latest"][-1].startswith("msg 9")
    assert all(len(t) <= viber_crm.MAX_CHARS for t in out["their_latest"])


def test_snapshot_of_an_empty_chat():
    out = viber_crm.snapshot({"title": "", "is_group": False}, _backread())
    assert out["last_from"] is None and not out["they_replied"]


def test_tool_reads_the_open_chat_without_searching(monkeypatch):
    monkeypatch.setattr(viber_send, "search_and_open",
                        lambda name: (_ for _ in ()).throw(AssertionError("searched")))
    monkeypatch.setattr(viber_send, "current_chat", lambda: {"title": "ANNA-CS-(1, A)", "is_group": True})
    monkeypatch.setattr(viber_ui, "backread", lambda screens=40, until="": _backread(("them", "text", "hi")))
    monkeypatch.setattr(viber_gc, "staff_names", lambda: ["Rosa Alpha"])
    out = getattr(server.crm_snapshot, "__wrapped__", server.crm_snapshot)()
    assert out["chat"] == "ANNA-CS-(1, A)" and "matched" not in out


def test_tool_reads_nothing_when_the_chat_name_is_ambiguous(monkeypatch):
    monkeypatch.setattr(viber_send, "search_and_open",
                        lambda name: {"matched": "Divya", "low_confidence": True})
    monkeypatch.setattr(viber_ui, "backread",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("read the wrong chat")))
    fn = getattr(server.crm_snapshot, "__wrapped__", server.crm_snapshot)
    out = fn("Ivy")
    assert out == {"opened": False, "low_confidence": True, "matched": "Divya", "note": out["note"]}


# ---- Found on the live app, 2026-12-08 (names and numbers here are made up) ----------------
STAFF = ["Rosa Alpha", "Ben Alpha", "Alpha Premier Group"]
GC_TEMPLATE = ("Kindly fill this up:\n🏢 Company Name: Fit Lab\n👤 Name: Carlo Reyes\n"
               "🏗️ Type of Property: Warehouse\n📐 Preferred SQM: 200–400 sqm\n💰 Preferred Budget: ~\n"
               "📍 Preferred Location: Parañaque City\n📱 Viber: (0917) 555 0101\n"
               "LISTING: Parañaque City, 200 San Isidro")
GC_LISTING = ("Warehouse for lease -Parañaque City\nReady for Occupancy!\nProperty Details:\n"
              "Floor Area: 200sqm\nLease Rate: ₱60,000 / Month\nInquiries & Viewing Appointments:\n"
              "Alpha Premier Realty\n0915 888 9482 | 0921 217 4555 | 0927 555 5803")


def test_title_read_by_ocr_gets_its_size_digits_back():
    # crm_snapshot("MICO-WH") returned chat "MICO-WH-(IOOOSQM, DASMARINAS)" for a 1000 sqm GC.
    assert viber_crm.repair_title("MICO-WH-(IOOOSQM, DASMARINAS)") == "MICO-WH-(1000SQM, DASMARINAS)"
    assert viber_crm.repair_title("OLIVER-WH-(6OO-1OOOSQM, QC)") == "OLIVER-WH-(600-1000SQM, QC)"
    assert viber_crm.repair_title("LEO-CS-(lOOSQM, QC)") == "LEO-CS-(100SQM, QC)"
    assert viber_crm.gc_name_parts("MICO-WH-(IOOOSQM, DASMARINAS)")["detail"] == "1000SQM, DASMARINAS"
    # Letters of a name or a place stay letters, and a correct title is untouched.
    for title in ("ANNA-CS-(100SQM, PASIG)", "OLIO-CS-(SOLOSQM)", "LOLO-WH-(500+, ILOILO)", "My Notes",
                  "AEROS-WH-(1,250SQM, BATANGAS)", "BEN-WH-(1,000-2,000SQM, RIZAL)", "PETER-WH-(500+, QC/CALOOCAN)",
                  "Unit 3 104 SQM office", "IO OOO SQM lot owner"):
        assert viber_crm.repair_title(title) == title


def test_title_from_the_comma_free_header_read_gets_its_commas_back():
    # What the Windows header read returns for GCs with a thousands comma (CI runner, 2026-12-08).
    fix = viber_crm.repair_title
    assert fix("TESTA-WH-(1 250SQM BATANGAS)") == "TESTA-WH-(1,250SQM, BATANGAS)"
    assert fix("SAMPLE-WH-(1 IOOSQM QC)") == "SAMPLE-WH-(1,100SQM, QC)"
    assert fix("LONGNAME-CS-(IO OOOSQM QUEZON CITY)") == "LONGNAME-CS-(10,000SQM, QUEZON CITY)"
    assert fix("BEN-WH-(1 000-2 OOOSQM RIZAL)") == "BEN-WH-(1,000-2,000SQM, RIZAL)"
    assert fix("X-WH-(12 500SQM PAMPANGA)") == "X-WH-(12,500SQM, PAMPANGA)"
    assert fix("CO-OS-(1 200SQM)") == "CO-OS-(1,200SQM)"
    assert viber_crm.gc_name_parts("TESTA-WH-(1 250SQM BATANGAS)") == {
        "client": "TESTA", "type": "Warehouse", "detail": "1,250SQM, BATANGAS"}


def test_listings_and_greetings_a_colleague_posted_are_ours_not_the_clients():
    # A GC where colleagues posted the template, the listing and the greeting, and the client
    # never wrote: it was reported as they_replied=True, last_from="them", no listing sent.
    chat = {"title": "Group", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(
        ("them", "text", GC_TEMPLATE),
        ("them", "text", GC_LISTING),
        ("them", "image", ""),
        ("them", "text", "Hello po @\u2068Unknown\u2069")), staff=STAFF)
    assert out["listings_sent"] == ["Warehouse for lease -Parañaque City"]
    assert not out["they_replied"] and out["last_from"] == "us"
    assert out["their_latest"] == []
    assert out["counts"]["theirs"] == 0 and out["counts"]["theirs_staff"] == 4   # the listing's photo too
    assert out["template"]["name"] == "Carlo Reyes"


def test_a_greeting_that_mentions_the_client_is_a_colleagues():
    chat = {"title": "CARLO-WH-(IOOOSQM, PARANAQUE)", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", GC_TEMPLATE),
        ("me", "text", GC_LISTING),
        ("me", "text", "Hello po, @Carlo reyes ! Please check the listing above po."),
        ("them", "text", "meron po kayo sa alabang, warehouse for sale 3,000 sqm"),
        ("them", "text", "will check po"),
        ("them", "text", "Hello po @\u2068Carlo reyes\u2069")), staff=STAFF)
    assert out["chat"] == "CARLO-WH-(1000SQM, PARANAQUE)"
    assert out["last_from"] == "us"                       # the greeting is a colleague's
    assert out["they_replied"]
    assert "Hello po @Carlo reyes" not in out["their_latest"]
    # "will check po" is a colleague's too, but nothing in the text proves it: the note says so.
    assert out["their_latest"] == ["meron po kayo sa alabang, warehouse for sale 3,000 sqm", "will check po"]
    assert "no sender names" in out["note"]
    # The template isn't one of "our latest messages".
    assert out["our_latest"] == ["Hello po, @Carlo reyes ! Please check the listing above po."]


def test_a_client_who_mentions_a_staff_member_is_still_the_client():
    chat = {"title": "CARLO-WH-(200SQM, PARANAQUE)", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", GC_TEMPLATE),
        ("them", "text", "Pasuyo po mam @\u2068Rosa Alpha\u2069 tysm po")), staff=STAFF)
    assert out["last_from"] == "them" and out["their_latest"] == ["Pasuyo po mam @Rosa Alpha tysm po"]
    # Without the staff list a mention of someone who isn't the client proves nothing either.
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", GC_TEMPLATE),
        ("them", "text", "Team @Alpha Premier Group pasend details")))
    assert out["last_from"] == "them"


def test_a_photo_the_client_sends_is_the_clients():
    chat = {"title": "CARLO-WH-(200SQM, PARANAQUE)", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(
        ("them", "text", GC_LISTING),
        ("them", "image", ""),                              # the listing's photo
        ("them", "text", "ganito po sana, parang dito"),
        ("them", "image", "")), staff=STAFF)                # the client's own photo
    assert out["counts"]["theirs"] == 2 and out["counts"]["theirs_staff"] == 2
    assert out["last_from"] == "them" and out["they_replied"]


def test_an_owner_who_pastes_a_listing_in_a_one_to_one_chat_is_not_us():
    chat = {"title": "Lita Owner", "is_group": False, "number": "+639170000001"}
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", "good afternoon po, available pa po ba?"),
        ("them", "text", GC_LISTING)), staff=STAFF)
    assert out["last_from"] == "them" and out["they_replied"]
    assert out["listings_sent"] == [] and out["counts"]["theirs_staff"] == 0


def test_broker_who_answers_yes_when_asked_or_speaks_of_their_client():
    chat = {"title": "DINA-WH-(1,250SQM, BATANGAS)", "is_group": True}
    asked = viber_crm.snapshot(chat, _backread(
        ("me", "text", "agent po kayo ma'am?"),
        ("them", "text", "Opo")), staff=STAFF)
    assert asked["mentions"]["says_broker"] and asked["mentions"]["broker_question"]
    denied = viber_crm.snapshot(chat, _backread(
        ("me", "text", "broker po ba kayo?"), ("them", "text", "hindi po, kami mismo")))
    assert not denied["mentions"]["says_broker"] and denied["mentions"]["broker_question"]
    spoke = viber_crm.snapshot(chat, _backread(
        ("them", "text", "can I offer this po to our client?")))
    assert spoke["mentions"]["says_broker"]
    budget = viber_crm.snapshot(chat, _backread(("them", "text", "90 per sqm lang po budget ni client")))
    assert budget["mentions"]["says_broker"]


def test_a_broker_question_between_others_is_pointed_at_not_decided():
    # Seen live: a colleague asked "agent po kayo ma'am?" and the client said "Opo". The same
    # two lines are also a client asking us and a colleague answering, and the UI tree doesn't
    # say who wrote which: the digest flags the question and leaves the verdict to a read.
    chat = {"title": "DINA-WH-(1,250SQM, BATANGAS)", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(
        ("them", "text", "agent po kayo ma'am?"),
        ("them", "text", "Opo"),
        ("them", "text", "sorry po direct client lang po kami")), staff=STAFF)
    assert out["mentions"]["broker_question"] and not out["mentions"]["says_broker"]


def test_a_one_letter_mention_proves_nothing():
    chat = {"title": "CARLO-WH-(200SQM, PARANAQUE)", "is_group": True}
    out = viber_crm.snapshot(chat, _backread(("me", "text", GC_TEMPLATE), ("them", "text", "ok @c")), staff=STAFF)
    assert out["last_from"] == "them"


def test_note_says_incomplete_only_when_it_is():
    chat = {"title": "+63 917 000 0002", "is_group": False}
    whole = viber_crm.snapshot(chat, _backread(("me", "text", "hello po")))
    partial = viber_crm.snapshot(chat, _backread(("me", "text", "hello po"), reached_top=False))
    assert whole["complete"] and "complete=false" not in whole["note"]
    assert not partial["complete"] and "complete=false" in partial["note"]
    assert "no sender names" not in whole["note"]          # a 1:1 chat has one other sender


def test_tool_gives_the_digest_the_staff_names(monkeypatch):
    seen = {}
    monkeypatch.setattr(viber_send, "current_chat", lambda: {"title": "Group", "is_group": True})
    monkeypatch.setattr(viber_ui, "backread", lambda screens=40, until="": _backread(("them", "text", "hi")))
    monkeypatch.setattr(viber_gc, "staff_names", lambda: STAFF)
    monkeypatch.setattr(viber_crm, "snapshot",
                        lambda chat, backread, staff=None: seen.update(staff=staff) or {})
    getattr(server.crm_snapshot, "__wrapped__", server.crm_snapshot)()
    assert seen["staff"] == STAFF


def test_staff_names_without_the_members_file(tmp_path, monkeypatch):
    monkeypatch.setattr(viber_gc, "CONFIG", tmp_path / "missing.json")
    assert viber_gc.staff_names() == []
    cfg = tmp_path / "gc_members.json"
    cfg.write_text('{"self": "Me Alpha", "members": [{"name": "Rosa Alpha", "number": "+639170000001"}, "Ben Alpha"]}', encoding="utf-8")
    monkeypatch.setattr(viber_gc, "CONFIG", cfg)
    assert viber_gc.staff_names() == ["Rosa Alpha", "Ben Alpha", "Me Alpha"]


def test_listing_titles_as_the_staff_really_write_them():
    title = viber_crm.listing_title
    assert title("🏭  Dasmariñas, Cavite - Warehouse for SALE\n\nLot Area: 1,000 sqm") == \
        "Dasmariñas, Cavite - Warehouse for SALE"
    assert title("## WAREHOUSE FOR RENT/LEASE IN MABALACAT CITY, PAMPANGA\nTotal Area: 329 sqm") == \
        "WAREHOUSE FOR RENT/LEASE IN MABALACAT CITY, PAMPANGA"
    assert title("🏢 FOR LEASE |Eastwood office space \n\n📍 11th Floor") == "FOR LEASE |Eastwood office space"
    # The title is split over two lines.
    assert title("OFFICE SPACE / WAREHOUSE/ PRODUCTION AREA\nFOR RENT\nFairview, Quezon City") == \
        "OFFICE SPACE / WAREHOUSE/ PRODUCTION AREA FOR RENT"
    assert title("BRAND NEW WAREHOUSE FOR LEASE\n(Pulilan,Bulacan)\nRentable Space: 1,531 sqm") == \
        "BRAND NEW WAREHOUSE FOR LEASE (Pulilan,Bulacan)"
    assert title("*COMMERCIAL SPACE FOR LEASE – PASIG CITY*\nFLOOR AREA: 100") == \
        "COMMERCIAL SPACE FOR LEASE – PASIG CITY"
    # Ordinary messages that say "for lease" deep in a sentence aren't listings.
    assert title("hello po\nmay tanong lang\nano po address\nnung warehouse for lease") == ""


def test_a_question_that_says_for_lease_is_not_a_listing_sent():
    chat = {"title": "+63 917 000 0003", "is_group": False}
    out = viber_crm.snapshot(chat, _backread(
        ("me", "text", "good morning po, available pa po ba yung warehouse for lease sa Taytay?"),
        ("them", "text", "meron po kayo warehouse for sale 3,000 sqm")))
    assert out["listings_sent"] == []
    assert out["our_latest"] == ["good morning po, available pa po ba yung warehouse for lease sa Taytay?"]
