"""The message rules code can check, so they cost no tokens until one is broken.

Pure: `broken(text, chat)` returns one line saying what to fix, or "" when the message may go.
server.py's sending tools call it before anything is typed. Rules that need judgement (tone,
which listing fits, what to answer) stay in guidelines.md; TEXT_RULES is their short version and
goes into the sending tools' descriptions, which Claude reads before it writes the message.
"""

from __future__ import annotations

import re

TEXT_RULES = ("Write like Deign texts: one line, about 15 words, casual Taglish with \"po\" and shortened words "
              "('yung, 'di, 'wag, 'pag, 'to), never formal or translated-sounding. One question at a time, no "
              "lead-in or sign-off, no emojis. Plain English for foreign clients. Forms keep their format.")

# Client GCs are named NAME-TYPE-(SQM, LOCATION), or NAME-VIRTUALOFFICE.
_CLIENT_GC = re.compile(r"-\s*(WH|OS|CS|HOUSE|LOT|CONDO|VIRTUALOFFICE)\b", re.I)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿]")
_PH_MOBILE = re.compile(r"(?<!\d)(?:\+?63|0)[\s-]?9\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)")
# The client's own number, on the template or ocular form posted in their GC.
_OWN_NUMBER_LINE = re.compile(r"^\W*(viber|contact)\b", re.I)
_INTERNAL_PART = re.compile(r"^[ \t]*[-━—_]{10,}[ \t]*$\s*\S", re.M)
COMPANY_NUMBERS = ("09275555803", "09158889482", "09212174555")


def is_client_gc(chat: str) -> bool:
    return bool(_CLIENT_GC.search(chat))


def _last10(number: str) -> str:
    return re.sub(r"\D", "", number)[-10:]


def broken(text: str, chat: str = "", staff_numbers: tuple[str, ...] | list[str] = ()) -> str:
    """What's wrong with sending `text` to `chat`, in one line; "" when nothing is. Forms and
    listings (3+ lines) keep their emojis. The client-only checks need a client GC's name in
    `chat`: a 1:1 chat can be an owner's or a colleague's."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 3 and _EMOJI.search(text):
        return "Take the emoji out: messages have none (only forms and listings do)."
    if not is_client_gc(chat):
        return ""
    if re.search(r"\bnegotiable\b", text, re.I):
        return "Never tell a client a rate is \"negotiable\": take the word out. Negotiations go to Sir Mark."
    if _INTERNAL_PART.search(text):
        return "This has the listing's internal part (below the separator line). Send only what's above it."
    allowed = {_last10(n) for n in (*COMPANY_NUMBERS, *staff_numbers)}
    for line in lines:
        if _OWN_NUMBER_LINE.match(line):
            continue
        if any(_last10(n) not in allowed for n in _PH_MOBILE.findall(line)):
            return ("This has a phone number that isn't the company's or a colleague's. Clients never get an "
                    "owner's or caretaker's contact: use the company line for calls, 0921 217 4555.")
    return ""
