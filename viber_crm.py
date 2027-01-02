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
_BROKER = re.compile(r"\b(broker|agent)\s+(po\s+)?(ako|here|din|rin)\b|\bi(?:'m| am)\s+an?\s+(broker|agent)\b"
                     # A broker speaks of "our client" / "budget ni client"; a client never does.
                     r"|\b(our|my)\s+client\b|\bni\s+client\b|\bclient\s+(ko|namin)\b", re.I)
# "agent po kayo ma'am?" ... "Opo": asked by us or a colleague, answered by the other side.
_BROKER_ASK = re.compile(r"\b(broker|agent)\s+(po\s+)?(ba\s+)?(po\s+)?(kayo|ka|sila)\b"
                         r"|\bare\s+you\s+an?\s+(broker|agent)\b", re.I)
_YES = re.compile(r"^\W*(opo|oo|yes|yup|yeah|tama)\b", re.I)
# Our listings end with the company's contact block.
_OUR_CONTACT = re.compile(r"alpha\s*premier|0927[\s-]*555[\s-]*5803|0915[\s-]*888[\s-]*9482"
                          r"|0921[\s-]*217[\s-]*4555", re.I)
_MENTION = re.compile(r"@\s*([^\s@!?,.:;][^@!?,.:;\n]{0,40})")
# The size in a GC name read by OCR: "(IOOOSQM" is "(1000SQM", and a title read without its
# commas ("(1 250SQM BATANGAS)", see backends/_winlogic.py) is "(1,250SQM, BATANGAS)". Only the
# number run right before SQM, and only when it starts the bracket or a word (not a name's tail).
_NUM = r"[0-9IlOo|]+(?:[ ,.][0-9IlOo|]{3})*"
_SQM_RUN = re.compile(rf"(?:(?<=[(\s/])|^)({_NUM}(?:\s?[-–]\s?{_NUM})?\+?)(?=\s*SQM)", re.I)
_DIGIT_LOOKALIKES = str.maketrans({"I": "1", "l": "1", "|": "1", "O": "0", "o": "0"})
_GC_SHAPE = re.compile(r"-[A-Z]{1,4}-?\s*\(")
_TEMPLATE_KEYS = ("name", "company", "line_of_business", "intended_use", "property_type", "sqm",
                  "budget", "location", "viber")
TAIL = 4          # newest messages kept per side
ATTACHMENTS = 10  # newest attachments kept
MAX_CHARS = 220   # per kept message


def _short(text: str, limit: int = MAX_CHARS) -> str:
    text = " ".join(logic.clean(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def repair_title(title: str) -> str:
    """A chat title as OCR read it, with a GC name's size put right: look-alike letters back to
    digits ("MICO-WH-(IOOOSQM, DASMARINAS)" → "…(1000SQM, …") and the commas a comma-free read
    lost ("AERO-WH-(1 250SQM BATANGAS)" → "…(1,250SQM, BATANGAS)"). Only GC-shaped titles."""
    title = logic.clean(title).strip()
    if not _GC_SHAPE.search(title):
        return title

    def number(m: re.Match) -> str:
        return re.sub(r"(?<=\d)[ .](?=\d{3}(?!\d))", ",", m.group(1).translate(_DIGIT_LOOKALIKES))
    title = _SQM_RUN.sub(number, title)
    return re.sub(r"(?i)(?<=SQM) (?=[A-Za-z])", ", ", title)


def _fold(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", logic.clean(s).lower())


def mentioned(text: str) -> list[str]:
    """Folded names after each "@" in a message ("Hello po @Anna Cruz!" → ["annacruz"])."""
    return [f for f in (_fold(m.group(1)) for m in _MENTION.finditer(logic.clean(text))) if f]


def is_our_listing(text: str) -> bool:
    """A listing post of ours, whoever of the staff sent it: a listing title and either our
    contact block or the shape of a listing (several lines)."""
    if not listing_title(text):
        return False
    return bool(_OUR_CONTACT.search(text)) or logic.clean(text).count("\n") >= 3


def staff_wrote(text: str, client_names: list[str], staff: list[str]) -> bool:
    """Is this message, from someone other than this account, evidently a colleague's? Viber's
    UI tree gives no sender names, so only what the text proves counts: the client template, a
    listing of ours, or an @mention of the client (staff greet the client that way; a mention
    of a staff member proves nothing). False means "can't tell", not "the client"."""
    if logic.is_template(text) or is_our_listing(text):
        return True
    targets = mentioned(text)
    if not targets:
        return False
    staff_keys = [_fold(name) for name in staff if _fold(name)]
    client_keys = [k for k in (_fold(name) for name in client_names) if len(k) >= 3] + ["unknown"]
    for target in targets:
        if any(target.startswith(k) or k.startswith(target) for k in staff_keys):
            continue
        if len(target) >= 3 and any(target.startswith(k) or k.startswith(target) for k in client_keys):
            return True
    return False


def gc_name_parts(title: str) -> dict:
    """{"client", "type", "detail"} from a client GC's name, or {} when it isn't one. The header
    is OCR, so a cut-off name ("ANNA-CS-(100SQM, PA") still counts."""
    title = repair_title(title)
    m = _GC_NAME.match(title)
    if not m or not _GC_NAME_LOOSE.match(title):
        return {}
    code = m.group(2).upper()
    return {"client": m.group(1).strip(), "type": _TYPE_NAMES.get(code, code),
            "detail": m.group(3).strip().rstrip(")").strip()}


def listing_title(text: str) -> str:
    """The title of a listing text ("WAREHOUSE FOR LEASE – PASIG CITY"), else "". Leading
    emoji and markdown marks are dropped. A title that is only "FOR RENT" takes the line above
    it, and a place on the next line in brackets ("(Pulilan, Bulacan)") is kept with it."""
    lines = [re.sub(r"^[^\w(]+", "", line).strip().strip("*").strip()
             for line in logic.clean(text).split("\n")]
    lines = [line for line in lines if line][:4]
    for i, line in enumerate(lines[:3]):
        if not _LISTING_TITLE.search(line) or len(line) > 120:
            continue
        if len(line.split()) <= 2 and i > 0:
            line = f"{lines[i - 1]} {line}"
        if i + 1 < len(lines) and lines[i + 1].startswith("(") and len(lines[i + 1]) <= 40:
            line = f"{line} {lines[i + 1]}"
        return line if len(line) <= 120 else ""
    return ""


def snapshot(chat: dict, backread: dict, tail: int = TAIL, staff: list[str] | None = None) -> dict:
    """The CRM digest of one chat. `chat` is current_chat()'s result, `backread` is
    viber_ui.backread()'s, `staff` the colleagues' Viber names (gc_members.json). Only what was
    said is reported; nothing is guessed (dates aren't in Viber's message elements, so take
    "last activity" from list_chats).

    Viber's UI tree has no sender names: a message is this account's ("me") or someone else's.
    In a group "someone else" includes colleagues, so their messages are told apart only where
    the text proves it (`staff_wrote`); `counts.theirs_staff` says how many were."""
    messages = backread.get("messages") or []
    title = repair_title(chat.get("title") or "")
    parts = gc_name_parts(title)
    template = {}
    for m in messages:
        text = m.get("text") or ""
        if logic.is_template(text):
            fields = logic.parse_template(text)
            template = {k: fields[k] for k in _TEMPLATE_KEYS if fields.get(k)}
            break
    client_names = [n for n in (template.get("name"), (template.get("name") or "").split(" ")[0],
                                parts.get("client")) if n]
    is_group = bool(parts) or bool(chat.get("is_group"))

    # Photos carry no text: the ones right after a colleague's listing are that listing's (and
    # its videos). A document there isn't part of a listing, so it may well be the client's.
    colleague: set[int] = set()
    for i, m in enumerate(messages):
        if not is_group or m.get("from") == "me":
            continue
        text = (m.get("text") or "").strip()
        if (staff_wrote(text, client_names, staff or []) if text
                else i > 0 and (i - 1) in colleague
                and m.get("kind") in ("image", "video", "attachment")):
            colleague.add(i)
    index = {id(m): i for i, m in enumerate(messages)}

    def ours(m: dict) -> bool:
        return m.get("from") == "me" or index[id(m)] in colleague

    mine = [m for m in messages if m.get("from") == "me"]
    others = [m for m in messages if m.get("from") != "me"]
    theirs = [m for m in others if not ours(m)]
    listings: list[str] = []   # sent by this account or, in a group, posted by a colleague
    for m in messages:
        text = m.get("text") or ""
        t = listing_title(text) if ours(m) and is_our_listing(text) else ""
        if t and t not in listings:
            listings.append(t)
    texts = [m.get("text") or "" for m in messages]
    # "agent po kayo?" answered yes counts only when this account asked: asked by someone
    # else it may be the client asking us. Either way `broker_question` points at it.
    says_broker = any(_BROKER.search(m.get("text") or "") for m in theirs)
    broker_question = False
    for i, m in enumerate(messages):
        if not _BROKER_ASK.search(m.get("text") or ""):
            continue
        broker_question = True
        if m.get("from") == "me":
            answer = next((n for n in messages[i + 1:] if n.get("from") != "me"
                           and (n.get("text") or "").strip()), None)
            says_broker = says_broker or (answer is not None and bool(_YES.match(answer.get("text") or "")))
    if parts:
        kind = "client_gc"
    elif chat.get("is_group"):
        kind = "group"
    else:
        kind = "one_to_one"
    complete = bool(backread.get("reached_top")) and not backread.get("gaps")
    notes = []
    if not complete:
        notes.append("complete=false: older messages exist or a scroll skipped some (raise "
                     "screens, or backread_chat).")
    if is_group:
        notes.append("Group: Viber shows no sender names to this tool, so their_latest, "
                     "they_replied and last_from=\"them\" can still be a colleague's message; "
                     "list_chats' preview names who wrote last.")
    notes.append("attachments lists everything but photos; kind \"attachment\" is one that couldn't "
                 "be identified (look at the chat). Record this in the Notion CRM as the "
                 "guidelines' CRM section says.")
    return {
        "chat": title,
        "kind": kind,
        "number": chat.get("number") or "",
        "gc": parts,
        "template": template,
        "listings_sent": listings,
        "counts": {"ours": len(mine), "theirs": len(theirs), "theirs_staff": len(others) - len(theirs),
                   "photos": sum(m.get("count", 1) for m in messages if m.get("kind") == "image")},
        "attachments": [{"from": "us" if ours(m) else "them",
                         **({"kind": m["attachment"]} if m.get("attachment") else {"kind": m["kind"]}),
                         **{k: _short(m[k], 80) for k in ("name", "length") if m.get(k)}}
                        for m in messages
                        if (m.get("attachment") or m.get("kind")) not in ("text", "image", "link", "call")
                        ][-ATTACHMENTS:],
        "last_from": ("us" if ours(messages[-1]) else "them") if messages else None,
        "they_replied": bool(theirs),
        "mentions": {"ocular": any(_OCULAR.search(t) for t in texts),
                     "loi": any(_LOI.search(t) for t in texts),
                     "says_broker": says_broker, "broker_question": broker_question},
        "their_latest": [_short(m["text"]) for m in theirs if (m.get("text") or "").strip()][-tail:],
        "our_latest": [_short(m["text"]) for m in mine
                       if (m.get("text") or "").strip() and not is_our_listing(m["text"])
                       and not logic.is_template(m["text"])][-tail:],
        "complete": complete,
        "note": " ".join(notes),
    }
