"""viber_crm.snapshot: the CRM digest of a backread (pure), and the crm_snapshot tool."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402
import viber_crm  # noqa: E402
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
    assert out["mentions"] == {"ocular": True, "loi": False, "says_broker": False}
    assert out["their_latest"] == ["pwede po ba ocular sa friday"]
    assert out["our_latest"][-1] == "sige po, i-confirm po namin"
    assert all("FOR LEASE" not in t for t in out["our_latest"])
    assert out["counts"] == {"ours": 5, "theirs": 1, "photos": 1}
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
