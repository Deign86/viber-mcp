"""Templates are typed by hand in many shapes — parsing must adapt, not demand one format."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import viber_gc_logic as logic  # noqa: E402

# Raphael's real template: no emoji, "Viber No:", "Pasig or along C5", no Listing line.
RAFAEL = ("Name: Rafael Esquivel\nType of Property: Commercial\nPreferred SQM: 60-70\n"
          "Preferred Budget: Not specified\nPreferred Location: Pasig or along C5\n"
          "Viber No: ⁨09175177830⁩\n\nIntern: Raphael\nDate: 14 October 2026")


def test_rafael_template_parses_and_names():
    fields = logic.parse_template(RAFAEL)
    assert logic.viber_e164(fields["viber"]) == "+639175177830"
    naming = logic.gc_name(fields)
    assert naming["gc_name"] == "RAFAEL-CS-(60-70SQM, PASIG)"
    assert naming["uncertain"] == []


def test_rafael_template_counts_as_pending_template():
    assert logic.is_template(RAFAEL)
    assert logic.pending_templates(["DONE-DAVE-WH-(177SQM, MAKATI)", RAFAEL]) == [1]


def test_rafael_client_message_keeps_number_and_drops_intern_and_date():
    message = logic.client_message(RAFAEL)
    assert "Viber No:" in message and "09175177830" in message
    assert "Intern" not in message and "October" not in message


def test_number_label_variants():
    for label in ("Viber No", "Viber No.", "Viber #", "Viber Number", "Contact No", "Contact #",
                  "Mobile", "Mobile No", "Phone", "Cellphone No", "CP No"):
        text = f"Name: Ana\nType of Property: Warehouse\nPreferred SQM: 100\n{label}: 0917 123 4567"
        assert logic.parse_template(text)["viber"].replace(" ", "") == "09171234567", label


def test_unlabeled_number_in_client_lines_is_found():
    text = "Name: Ana\nWarehouse 100 sqm in Taguig\n0917-123-4567\n\nListing:\nTaguig, 0999 Street"
    assert logic.viber_e164(logic.parse_template(text)["viber"]) == "+639171234567"


def test_numbers_in_listing_or_links_are_never_taken_as_the_client():
    text = ("Name: Ana\nType of Property: Warehouse\nPreferred SQM: 100\n\nListing:\n"
            "Makati, 260 — call 0927 555 5803\nhttps://example.com/09171234567")
    assert logic.parse_template(text)["viber"] == ""


def test_location_variants_pick_the_first_real_place():
    cases = {
        "Pasig or along C5": "PASIG",
        "Makati / BGC": "MAKATI",
        "Valenzuela, Bulacan": "BULACAN",
        "Quezon City and Caloocan": "QC",
        "Pasig City, preferably near Ortigas": "PASIG",
        "along EDSA or Mandaluyong": "MANDALUYONG",
        "taguig(north village)": "TAGUIG",
    }
    for raw, expected in cases.items():
        loc, issue = logic._location_part(raw)
        assert (loc, issue) == (expected, None), raw


def test_location_with_no_place_is_still_flagged():
    loc, issue = logic._location_part("Along Sucat Road")
    assert loc == "?" and issue


def test_other_label_variants():
    text = ("Client Name: Bea Cruz\nProperty: office space\nSize: 120 sqm\nBudget: 80k\n"
            "Location: Ortigas, Pasig\nContact #: 09181112222")
    fields = logic.parse_template(text)
    assert logic.gc_name(fields)["gc_name"] == "BEA-OS-(120SQM, ORTIGAS)"
    assert logic.viber_e164(fields["viber"]) == "+639181112222"


# Dec 21, 2026: an intern template named the client only as "FB NAME: Lim Subrio"; the intro
# greeted "Hello po Fb!" and the name line was dropped from the GC template, so the template got
# reposted with "👤 Name:" — which staff don't want (the original must stay as posted).
INTERN_FB_NAME = """🏢 Company: ~
🏗️ Type of Property: Warehouse
📐 Preferred SQM: 200 - 500 sqm
💰 Preferred Budget: ~
📍 Preferred Location: Cavite
📱 Viber: \u206809202602424\u2069
FB NAME: Lim Subrio

listing: \u2068https://docs.google.com/document/d/1C_II82MZIeNegJAjX42y9vJOV4UQX4XhfHJGu0jnRHw/edit?usp=sharing\u2069

INTERN: CLAIRE"""


def test_fb_name_label_is_the_client_name():
    f = logic.infer_fields(INTERN_FB_NAME, logic.parse_template(INTERN_FB_NAME))
    assert f["name"] == "Lim Subrio"
    assert logic.intro_message(f).startswith("Hello po Lim!")
    assert logic.gc_name(f)["parts"]["name"] == "LIM"


def test_fb_name_kept_in_gc_template_and_internal_lines_dropped():
    msg = logic.client_message(INTERN_FB_NAME)
    assert "FB NAME: Lim Subrio" in msg
    assert "docs.google.com" not in msg and "INTERN" not in msg
    assert msg.splitlines()[0] == "🏢 Company: ~"


def test_viber_label_still_the_number_not_a_name():
    f = logic.parse_template("Viber: 09202602424\nFacebook name: Ana Cruz")
    assert f["viber"] == "09202602424" and f["name"] == "Ana Cruz"


# ------------------------------------------ "Listing: <Drive folder link>" (format since 2026-12-23)

LINKED = ("🏢 Company Name: ~\n👤 Name: Ana Cruz\n🏗️ Type of Property: Warehouse\n📐 Preferred SQM: ~\n"
          "💰 Preferred Budget: ~\n📍 Preferred Location: Marikina\n📱Viber: 09171234567\n\n"
          "Listing: https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp?usp=sharing\n\nDeign")
FOLDERS = [{"folder_id": "1AbCdEfGhIjKlMnOp", "name": "Marikina, 800 Concepcion", "category": "WAREHOUSE"},
           {"folder_id": "1SoldSoldSoldSold", "name": "Marikina, 500 Tumana", "category": "SOLD"}]


def test_listing_link_gives_the_folder_id():
    assert logic.listing_link_id(LINKED) == "1AbCdEfGhIjKlMnOp"
    on_next_line = LINKED.replace("Listing: https", "Listing:\n\nhttps").replace("/drive/folders", "/drive/u/1/folders")
    assert logic.listing_link_id(on_next_line) == "1AbCdEfGhIjKlMnOp"


def test_a_drive_link_outside_the_listing_section_is_not_the_listing():
    text = "Requirements: https://drive.google.com/drive/folders/1OtherOtherOther\n" + LINKED.split("\n\n")[0]
    assert logic.listing_link_id(text) == ""
    assert logic.listing_link_id(LINKED.replace("https://drive.google.com/drive/folders/", "https://example.com/")) == ""


def test_the_link_never_reaches_the_client():
    assert "drive.google" not in logic.client_message(LINKED) and "Deign" not in logic.client_message(LINKED)


def test_linked_listing_must_be_ours_and_not_sold():
    assert logic.choose_linked_listing("1AbCdEfGhIjKlMnOp", FOLDERS)["listing"]["name"] == "Marikina, 800 Concepcion"
    sold = logic.choose_linked_listing("1SoldSoldSoldSold", FOLDERS)
    assert sold["listing"] is None and "SOLD" in sold["problem"]
    unknown = logic.choose_linked_listing("1NotOneOfOurs", FOLDERS)
    assert unknown["listing"] is None and unknown["problem"]


def test_gc_plan_uses_the_linked_listing(monkeypatch):
    # Before: the link was dropped as a bare URL and the GC was planned without a listing.
    import viber_drive
    import viber_gc
    import viber_send
    import viber_ui

    monkeypatch.setattr(viber_gc, "_config", lambda: {"members": ["+639170000001"], "self": "", "templates_chat": "APG CLIENTS"})
    monkeypatch.setattr(viber_drive, "_property_folders", lambda: [dict(f) for f in FOLDERS])
    monkeypatch.setattr(viber_drive, "website_url", lambda folder_id: "")
    monkeypatch.setattr(viber_ui, "_backend", lambda: type("B", (), {"elements": lambda self: []})())
    monkeypatch.setattr(viber_ui, "_messages", lambda els: [])
    monkeypatch.setattr(viber_gc, "gc_exists", lambda name: (False, False))
    monkeypatch.setattr(viber_send, "search_and_open", lambda chat: {})
    listing = {"doc": "*Marikina, 800", "client_text": "Warehouse\n800 sqm\nMarikina", "photos": [], "videos": []}
    monkeypatch.setattr(viber_drive, "get_listing", lambda folder_id: listing)
    plan = viber_gc.plan_client_gc(1, template_text=LINKED)
    assert plan["listing"]["folder_id"] == "1AbCdEfGhIjKlMnOp" and not plan["listing_note"]
    assert plan["gc_name"] == "ANA-WH-(800SQM, MARIKINA)" and plan["ready"], plan["problems"]
    # A doc that can't go to the client stops the plan, before any group exists.
    listing["client_text"] += "\nRate is negotiable"
    plan = viber_gc.plan_client_gc(1, template_text=LINKED)
    assert not plan["ready"] and "negotiable" in plan["problems"][0]
