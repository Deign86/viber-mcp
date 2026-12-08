"""CRM digest of a chat (pure): what a CRM row needs from a backread, in a few hundred tokens.

The CRM itself lives in Notion (databases Clients / Owners / Activity Log under the page
"APG Realty CRM (Viber)"); this server can't write there. `snapshot` turns the messages
`viber_ui.backread` returns into the fields of a row, so whoever drives both connectors (Claude)
reads one short result per chat instead of the whole history. Nothing here touches the UI.
"""

from __future__ import annotations

import re

import viber_gc_logic as logic

# "ANNA-CS-(100SQM, PASIG)", "PETER-WH-(500+, QC/CALOOCAN)": name, type code, then the bracket.
_GC_NAME = re.compile(r"^\s*([^-()]{2,40})-([A-Z]{1,4})-?\s*\((.*)\)?\s*$")
_GC_NAME_LOOSE = re.compile(r"^\s*[^-()]{2,40}-[A-Z]{1,4}-?\s*\(")
_TYPE_NAMES = {"CS": "Commercial Space", "WH": "Warehouse", "OS": "Office Space", "LOT": "Lot",
               "L": "Lot", "CONDO": "Condo / House", "H": "Condo / House", "HL": "Condo / House"}
_LISTING_TITLE = re.compile(r"\bFOR\s+(LEASE|RENT|SALE)\b", re.I)
_OCULAR = re.compile(r"\bocular\b|\bsite\s+visit\b|\bviewing\b", re.I)
_LOI = re.compile(r"\bLOI\b|letter\s+of\s+intent", re.I)
_BROKER = re.compile(r"\b(broker|agent)\s+(po\s+)?(ako|here|din|rin)\b|\bi(?:'m| am)\s+an?\s+(broker|agent)\b",
                     re.I)
_TEMPLATE_KEYS = ("name", "company", "line_of_business", "intended_use", "property_type", "sqm",
                  "budget", "location", "viber")
TAIL = 4          # newest messages kept per side
MAX_CHARS = 220   # per kept message


def _short(text: str, limit: int = MAX_CHARS) -> str:
    text = " ".join(logic.clean(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def gc_name_parts(title: str) -> dict:
    """{"client", "type", "detail"} from a client GC's name, or {} when it isn't one. The header
    is OCR, so a cut-off name ("ANNA-CS-(100SQM, PA") still counts."""
    title = logic.clean(title).strip()
    m = _GC_NAME.match(title)
    if not m or not _GC_NAME_LOOSE.match(title):
        return {}
    code = m.group(2).upper()
    return {"client": m.group(1).strip(), "type": _TYPE_NAMES.get(code, code),
            "detail": m.group(3).strip().rstrip(")").strip()}


def listing_title(text: str) -> str:
    """The title line of a listing text ("WAREHOUSE FOR LEASE – PASIG CITY"), else ""."""
    for line in logic.clean(text).split("\n")[:3]:
        line = line.strip().strip("*").strip()
        if line and _LISTING_TITLE.search(line) and len(line) <= 120:
            return line
    return ""


def snapshot(chat: dict, backread: dict, tail: int = TAIL) -> dict:
    """The CRM digest of one chat. `chat` is current_chat()'s result, `backread` is
    viber_ui.backread()'s. Only what was said is reported; nothing is guessed (dates aren't in
    Viber's message elements, so take "last activity" from list_chats)."""
    messages = backread.get("messages") or []
    mine = [m for m in messages if m.get("from") == "me"]
    theirs = [m for m in messages if m.get("from") != "me"]
    title = (chat.get("title") or "").strip()
    parts = gc_name_parts(title)
    template = {}
    for m in messages:
        text = m.get("text") or ""
        if logic.is_template(text):
            fields = logic.parse_template(text)
            template = {k: fields[k] for k in _TEMPLATE_KEYS if fields.get(k)}
            break
    listings: list[str] = []
    for m in mine:
        t = listing_title(m.get("text") or "")
        if t and t not in listings:
            listings.append(t)
    texts = [m.get("text") or "" for m in messages]
    if parts:
        kind = "client_gc"
    elif chat.get("is_group"):
        kind = "group"
    else:
        kind = "one_to_one"
    return {
        "chat": title,
        "kind": kind,
        "number": chat.get("number") or "",
        "gc": parts,
        "template": template,
        "listings_sent": listings,
        "counts": {"ours": len(mine), "theirs": len(theirs),
                   "photos": sum(m.get("kind") == "image" for m in messages)},
        "last_from": "us" if messages and messages[-1].get("from") == "me" else
                     ("them" if messages else None),
        "they_replied": bool(theirs),
        "mentions": {"ocular": any(_OCULAR.search(t) for t in texts),
                     "loi": any(_LOI.search(t) for t in texts),
                     "says_broker": any(_BROKER.search(m.get("text") or "") for m in theirs)},
        "their_latest": [_short(m["text"]) for m in theirs if (m.get("text") or "").strip()][-tail:],
        "our_latest": [_short(m["text"]) for m in mine
                       if (m.get("text") or "").strip() and not listing_title(m["text"])][-tail:],
        "complete": bool(backread.get("reached_top")) and not backread.get("gaps"),
        "note": "complete=false: older messages exist or a scroll skipped some (raise screens, or "
                "backread_chat). Photos and files have no text here. Record this in the Notion "
                "CRM as the guidelines' CRM section says.",
    }
