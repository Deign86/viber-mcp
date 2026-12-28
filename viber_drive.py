"""Google Drive access for property listings: find a listing, read its client-facing details,
download its photos, and send them to the open Viber chat.

Auth (read-only Drive), first match wins:
1. A read-only service account key at %LOCALAPPDATA%\\viber-mcp\\google_service_account.json
   (or VIBER_MCP_GOOGLE_SERVICE_ACCOUNT); the listings folder must be shared with its email.
   (gcloud's own application-default login can't be used: Google blocks it for Drive.)
2. OAuth "desktop app" sign-in, once per Windows user, using `google_oauth_client.json` next to
   this file (git-ignored) or in %LOCALAPPDATA%\\viber-mcp, or VIBER_MCP_GOOGLE_CLIENT; token kept
   in %LOCALAPPDATA%\\viber-mcp\\google_token.json.

Listing layout (APR LISTING): <root> / <CATEGORY> / <FOR LEASE/RENT | FOR SALE> / <property
folder>, where a property folder holds one listing doc (Google Doc or .docx) plus its photos.
The doc's client-facing text sits ABOVE a typed dashed separator line; everything below it is
internal and is never returned unless explicitly requested for staff eyes.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import viber_config as config

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
# Uploads (new listing folders, docs, photos) use the company account through the OAuth client,
# never the service account (it has 0 bytes of storage). Full "drive" is needed: drive.file can't
# put files into the existing APR LISTING folders.
WRITE_SCOPES = ["https://www.googleapis.com/auth/drive"]
_DATA = config.DATA_DIR
CLIENT_FILE = config.user_file("VIBER_MCP_GOOGLE_CLIENT", "google_oauth_client.json")
TOKEN_FILE = _DATA / "google_token.json"
WRITE_TOKEN_FILE = _DATA / "google_token_write.json"
SERVICE_ACCOUNT_FILE = Path(config.env("VIBER_MCP_GOOGLE_SERVICE_ACCOUNT",
                                       str(_DATA / "google_service_account.json"))).expanduser()
CACHE_DIR = _DATA / "drive-cache"
# Downloads are kept this long before being pruned. Deleting right after send_files raced
# Viber's own upload (it reads the file after the click) and left photos "not sent".
KEEP_DOWNLOADS_DAYS = float(config.env("VIBER_MCP_KEEP_DOWNLOADS_DAYS", "3"))
LISTINGS_ROOT_NAME = config.env("VIBER_MCP_LISTINGS_FOLDER", "APR LISTING")
# The staff GC where new listings are posted (text, photos, separator, "Added to Drive" reply).
LISTINGS_GC = config.env("VIBER_MCP_LISTINGS_GC", "APR LISTING ONLY")
GC_SEPARATOR = "-" * 39
# Drive calls retry this many times (with backoff) on 5xx/429 and dropped connections; both
# happen often enough to break a listing lookup.
RETRIES = 3

FOLDER = "application/vnd.google-apps.folder"
GDOC = "application/vnd.google-apps.document"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_SEPARATOR = re.compile(r"^\s*[-_—–=─━]{3,}\s*$")  # a lone "—" (signature line) is not one
# corpora=allDrives so Shared Drive items are searched too, not just "My Drive".
_ALL = {"supportsAllDrives": True, "includeItemsFromAllDrives": True, "corpora": "allDrives"}

_local = threading.local()  # one Drive service per thread: httplib2 isn't thread-safe
# Taken by _fetch's reuse of a cached file and by prune_downloads per file: a prune that read a
# file's age before a send reused it deleted it under that send.
_CACHE_LOCK = threading.Lock()
_SIGN_IN = threading.Lock()  # one browser sign-in at a time
SIGN_IN_TIMEOUT = 300  # seconds the sign-in page waits for the user
SIGN_IN_ASK_HOURS = 12  # the automatic sign-in at start asks at most this often
SIGN_IN_ASKED_FILE = _DATA / "sign_in_asked"
_tree_cache: tuple[float, list[dict]] | None = None


class DriveError(Exception):
    """Raised when Drive can't be reached or a listing can't be read safely."""


# ------------------------------------------------------------------------------ auth


def _save(creds, token_file: Path) -> None:
    """Write the sign-in whole or not at all: rewritten in place, a write cut short (or two of
    the parallel download threads saving a refresh at once) left a token that no longer parses,
    which reads as "not signed in"."""
    token_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = token_file.with_name(f"{token_file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(creds.to_json(), encoding="utf-8")
        os.replace(tmp, token_file)
    finally:
        tmp.unlink(missing_ok=True)


def _saved_creds(scopes: list[str], token_file: Path):
    """The remembered sign-in in `token_file`, refreshed when it has expired; None when there is
    none or it can't be refreshed (never opens the browser)."""
    if not token_file.exists():
        return None
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    try:
        creds = Credentials.from_authorized_user_file(str(token_file), scopes)
    except (OSError, ValueError):
        return None
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:  # noqa: BLE001 — revoked or expired (7 days while the app is "Testing")
            return None
        _save(creds, token_file)
        return creds
    return None


def _browser_sign_in(scopes: list[str], token_file: Path):
    """Google's sign-in page in the browser (one at a time: the start-up sign-in and a tool can
    both want one); the sign-in is remembered in `token_file`."""
    if not CLIENT_FILE.exists():
        if token_file.exists():
            raise DriveError(
                f"The Google sign-in saved in {token_file} has expired or was revoked, and renewing "
                f"it needs the OAuth client file {CLIENT_FILE} (see README → Google Drive).")
        raise DriveError(
            "Google Drive isn't set up on this PC. Ask the admin for the service account key "
            f"and save it as {SERVICE_ACCOUNT_FILE} (or run setup.ps1 -ServiceAccountKey <path>, "
            "or pick it in the Claude extension's settings), or add the OAuth client file as "
            f"{CLIENT_FILE} (see README → Google Drive)."
        )
    with _SIGN_IN:
        # Signed in while this one waited — for a read, the upload sign-in counts too (the
        # start-up thread asks for that one; a read used to open a second page after it).
        creds = _saved_creds(scopes, token_file) or (
            token_file == TOKEN_FILE and _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE))
        if creds:
            return creds
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), scopes)
        print("viber-mcp: Google sign-in opened in the browser", file=sys.stderr, flush=True)
        # No prompt message: the library prints it to stdout, which is the MCP connection.
        creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=SIGN_IN_TIMEOUT,
                                      authorization_prompt_message=None)
        _save(creds, token_file)
        return creds


def _creds(scopes: list[str] = SCOPES, token_file: Path = TOKEN_FILE,
           service_account_ok: bool = True):
    if service_account_ok and SERVICE_ACCOUNT_FILE.exists():
        # Service account (created with gcloud); the listing folder is shared with it (as an
        # editor if listings are to be added).
        from google.oauth2 import service_account
        return service_account.Credentials.from_service_account_file(
            str(SERVICE_ACCOUNT_FILE), scopes=scopes)
    if service_account_ok:
        # Reads without the key: the upload sign-in (full Drive access) covers them too, so one
        # Google sign-in is enough.
        creds = _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE)
        if creds:
            return creds
    return _saved_creds(scopes, token_file) or _browser_sign_in(scopes, token_file)


def _still_signed_in(service) -> bool:
    """Can a cached service still be used? Its sign-in is refreshed here once its access token
    has expired; a refresh that fails (revoked, or the refresh token's 7 days while the consent
    screen is "Testing") means it can't: the caller builds a new one, signing in again, instead
    of the service failing every call until the server restarts."""
    creds = getattr(service, "_viber_creds", None)
    if creds is None or creds.valid or not getattr(creds, "expired", False):
        return True
    from google.auth.transport.requests import Request
    try:
        creds.refresh(Request())
    except Exception:  # noqa: BLE001 — RefreshError, or no network: sign in again / fail there
        return False
    return True


def _build(api: str, version: str, creds):
    from googleapiclient.discovery import build
    service = build(api, version, credentials=creds, cache_discovery=False)
    service._viber_creds = creds  # for _still_signed_in
    return service


def _drive():
    """The read-only Drive service for the calling thread (downloads run in parallel threads)."""
    service = getattr(_local, "service", None)
    if service is None or not _still_signed_in(service):
        service = _local.service = _build("drive", "v3", _creds())
    return service


_writer_service = None


def _writer():
    """Drive service that can create files: the company Google account via the OAuth client
    (browser sign-in once; the token is kept in WRITE_TOKEN_FILE)."""
    global _writer_service
    if _writer_service is None or not _still_signed_in(_writer_service):
        if not CLIENT_FILE.exists() and not WRITE_TOKEN_FILE.exists():
            raise DriveError(f"Drive uploads aren't set up: the OAuth client file {CLIENT_FILE} is missing.")
        _writer_service = _build("drive", "v3", _creds(WRITE_SCOPES, WRITE_TOKEN_FILE, service_account_ok=False))
    return _writer_service


_docs_service = None


def _docs():
    """Google Docs API as the company account, for in-place edits that keep a doc's formatting
    and link (docs.googleapis.com is enabled in the apg-viber-assistant project)."""
    global _docs_service
    if _docs_service is None or not _still_signed_in(_docs_service):
        _docs_service = _build("docs", "v1", _creds(WRITE_SCOPES, WRITE_TOKEN_FILE, service_account_ok=False))
    return _docs_service


def can_upload() -> bool:
    return CLIENT_FILE.exists() or WRITE_TOKEN_FILE.exists()


def sign_in_at_start() -> str:
    """At server start: open Google's sign-in when uploads are set up (the OAuth client is here)
    but nobody is signed in, so it's done before a tool needs it. It asks at most once per
    SIGN_IN_ASK_HOURS, so a page the user closed doesn't come back at every start; drive_sign_in
    asks any time. Returns what happened, for the log."""
    if not CLIENT_FILE.exists():
        return "no OAuth client, nothing to sign in to"
    if _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE):
        return "already signed in"
    try:
        asked = float(SIGN_IN_ASKED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        asked = 0.0
    if 0 <= time.time() - asked < SIGN_IN_ASK_HOURS * 3600:
        return "asked recently; drive_sign_in(write=True) asks again"
    try:
        SIGN_IN_ASKED_FILE.parent.mkdir(parents=True, exist_ok=True)
        SIGN_IN_ASKED_FILE.write_text(str(time.time()), encoding="utf-8")
        _browser_sign_in(WRITE_SCOPES, WRITE_TOKEN_FILE)
    except Exception as exc:  # noqa: BLE001 — closed page, timeout, no browser: never stop the server
        return f"sign-in not completed ({type(exc).__name__}: {exc})"
    return "signed in"


def access_status() -> dict:
    """What Drive access this PC has, without opening anything: `read` and `upload`, each
    "service account", "signed in" or what's missing."""
    if SERVICE_ACCOUNT_FILE.exists():
        read = "service account"
    elif _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE) or _saved_creds(SCOPES, TOKEN_FILE):
        read = "signed in"
    elif CLIENT_FILE.exists():
        read = "not signed in"
    else:
        read = "not set up"
    if _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE):
        upload = "signed in"
    else:
        upload = "not signed in" if CLIENT_FILE.exists() else "not set up"
    return {"read": read, "upload": upload}


def sign_in(write: bool = False) -> dict:
    """Sign in to Google Drive (opens a browser the first time) and report the account.
    write=True signs in the upload account (the company Google account, full Drive access)."""
    svc = _writer() if write else _drive()
    about = svc.about().get(fields="user(displayName,emailAddress)").execute(num_retries=RETRIES)
    return {"signed_in": True, "write": write, "account": about["user"]}


# ----------------------------------------------------------------------- primitives


def _list(q: str, fields: str = "id,name,mimeType,modifiedTime,size,parents") -> list[dict]:
    out, token = [], None
    while True:
        resp = _drive().files().list(
            q=q, fields=f"nextPageToken,files({fields})", pageSize=1000, pageToken=token,
            orderBy="name", **_ALL,
        ).execute(num_retries=RETRIES)
        out += resp.get("files", [])
        token = resp.get("nextPageToken")
        if not token:
            return out


def _children(folder_id: str) -> list[dict]:
    return _list(f"'{folder_id}' in parents and trashed = false")


def _quote(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def search(query: str, mime_contains: str = "") -> list[dict]:
    """Drive files whose name contains `query` (optionally filtered by MIME type)."""
    q = f"name contains '{_quote(query)}' and trashed = false"
    if mime_contains:
        q += f" and mimeType contains '{_quote(mime_contains)}'"
    return [{"id": f["id"], "name": f["name"], "type": f["mimeType"], "modified": f["modifiedTime"]}
            for f in _list(q)[:50]]


DOWNLOAD_THREADS = 6


def _cached_download(fid: str) -> Path | None:
    """The finished cache file for `fid` (named "<id>_<name>"), if any. Downloads land in a
    ".part" file first and are renamed when complete, so a file under its final name is whole."""
    return next((p for p in CACHE_DIR.glob(f"{fid}_*") if p.suffix != ".part"), None)


def _fetch(fid: str) -> str:
    from googleapiclient.http import MediaIoBaseDownload

    with _CACHE_LOCK:
        cached = _cached_download(fid)
        if cached is not None:
            os.utime(cached)  # in use again: the age-based prune must not take it before it's sent
            return str(cached)  # no metadata round trip for a photo we already have
    meta = _drive().files().get(fileId=fid, fields="id,name,size,mimeType",
                                supportsAllDrives=True).execute(num_retries=RETRIES)
    if meta["mimeType"].startswith("application/vnd.google-apps"):
        raise DriveError(f"'{meta['name']}' is a Google Docs file, not a downloadable file.")
    safe = re.sub(r'[<>:"/\\|?*]', "_", meta["name"])
    path = CACHE_DIR / f"{fid}_{safe}"
    buf = io.BytesIO()
    req = _drive().files().get_media(fileId=fid, supportsAllDrives=True)
    dl = MediaIoBaseDownload(buf, req)
    done = False
    while not done:
        _, done = dl.next_chunk(num_retries=RETRIES)
    part = path.with_name(path.name + ".part")
    part.write_bytes(buf.getvalue())
    part.replace(path)
    return str(path)


def _media_bytes(fid: str) -> bytes:
    from googleapiclient.http import MediaIoBaseDownload

    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, _drive().files().get_media(fileId=fid, supportsAllDrives=True))
    done = False
    while not done:
        _, done = dl.next_chunk(num_retries=RETRIES)
    return buf.getvalue()


def download(file_ids: list[str]) -> list[str]:
    """Download Drive files to the local cache in parallel; returns their paths in order (cached
    files are reused). A listing's 20 photos used to be 40 sequential round trips."""
    from concurrent.futures import ThreadPoolExecutor

    if not file_ids:
        return []
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # Each id once: two threads fetching the same one wrote the same ".part".
    unique = list(dict.fromkeys(file_ids))
    with ThreadPoolExecutor(max_workers=min(DOWNLOAD_THREADS, len(unique))) as pool:
        fetched = dict(zip(unique, pool.map(_fetch, unique)))
    paths = [fetched[fid] for fid in file_ids]
    # Every download also drops what's gone stale (view_listing_photos / drive_download used to
    # leave photos behind until the next send_listing). The ones just fetched are fresh.
    prune_downloads()
    return paths


# ------------------------------------------------------------------------ listings


def _listings_root() -> str:
    folders = _list(f"name = '{_quote(LISTINGS_ROOT_NAME)}' and mimeType = '{FOLDER}' and trashed = false")
    if not folders:
        raise DriveError(f"Can't find the '{LISTINGS_ROOT_NAME}' folder in your Drive.")
    return folders[0]["id"]


def _is_subfolder_group(folder: dict, kids: dict[str, list[dict]]) -> bool:
    """A folder under a deal folder that groups property folders (e.g. CONDO / HOUSE AND LOT /
    FOR LEASE/ FOR RENT / LOT) rather than being one: it has subfolders and, unlike property
    folders ("City, sqm Area"), no comma in its name."""
    return "," not in folder["name"] and bool(kids.get(folder["id"]))


def _property_folders() -> list[dict]:
    """All property folders: root / category / deal-type / [group /] property. Cached 5 minutes."""
    global _tree_cache
    if _tree_cache and time.time() - _tree_cache[0] < 300:
        return _tree_cache[1]
    # One paged query for every visible folder, then walk the tree in memory (a call per
    # folder takes minutes).
    folders = _list(f"mimeType = '{FOLDER}' and trashed = false", fields="id,name,modifiedTime,parents")
    kids: dict[str, list[dict]] = {}
    for f in folders:
        for parent in f.get("parents", []):
            kids.setdefault(parent, []).append(f)
    root = next((f["id"] for f in folders if f["name"] == LISTINGS_ROOT_NAME), None) or _listings_root()
    out = []
    for cat in kids.get(root, []):
        for deal in kids.get(cat["id"], []):
            for prop in kids.get(deal["id"], []):
                if _is_subfolder_group(prop, kids):
                    out += [{"folder_id": p["id"], "name": p["name"], "category": cat["name"],
                             "deal": f"{deal['name']} / {prop['name']}", "modified": p["modifiedTime"],
                             "parent_id": prop["id"]}
                            for p in kids[prop["id"]]]
                    continue
                out.append({"folder_id": prop["id"], "name": prop["name"],
                            "category": cat["name"], "deal": deal["name"],
                            "modified": prop["modifiedTime"], "parent_id": deal["id"]})
    _tree_cache = (time.time(), out)
    return out


def find_listings(query: str = "", category: str = "", deal: str = "") -> dict:
    """Property folders whose name matches every word of `query` (e.g. "Taytay 1000")."""
    words = [w.lower().replace(",", "") for w in query.split()]
    hits = []
    for p in _property_folders():
        name = p["name"].lower().replace(",", "")
        if category and category.lower() not in p["category"].lower():
            continue
        if deal and deal.lower() not in p["deal"].lower():
            continue
        if all(w in name for w in words):
            hits.append(p)
    hits.sort(key=lambda p: p["modified"], reverse=True)
    return {"count": len(hits), "listings": hits[:40],
            "note": "Folder names are 'City, sqm Area'. Pick one and call get_listing(folder_id)."}


def _plain_export(data: bytes | str) -> str:
    """A Google Doc's text/plain export as the doc reads: Drive writes \\r\\n and two line
    breaks per empty paragraph, so one blank line came back as two and update_listing_doc
    doubled every gap on a read-then-write (n breaks → n//2 + 1)."""
    text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
    text = text.replace("\r\n", "\n")
    return re.sub(r"\n{3,}", lambda m: "\n" * (len(m.group()) // 2 + 1), text)


def _doc_text(f: dict) -> str:
    if f["mimeType"] == GDOC:
        return _plain_export(_drive().files().export(fileId=f["id"], mimeType="text/plain")
                             .execute(num_retries=RETRIES))
    if f["mimeType"] == DOCX:
        import docx

        # Straight from Drive, not the photo cache: that's keyed by file id and an edited .docx
        # keeps its id, so its old text was read on and on.
        return "\n".join(p.text for p in docx.Document(io.BytesIO(_media_bytes(f["id"]))).paragraphs)
    raise DriveError(f"Unsupported listing document type: {f['mimeType']}")


# Without a dashed line, the client part ends with our company contact block…
_COMPANY_CONTACT = re.compile(r"realty@alphapremiergroup\.com|0927\s*555\s*5803|0915\s*888\s*9482|"
                              r"0921\s*217\s*4555", re.I)
# …or, failing that, right before the first line of the internal notes.
_INTERNAL_START = re.compile(
    r"^\W*(internal|\d+(\.\d+)?\s*(month|%).*commission|commission|exact address|owner|"
    r"contact (person|details|number)|intern\b|added to drive|map( link)?\s*:|location\s*:|"
    r"google pin|viber\s*:|whatsapp|facebook profile|call update|note[s]?\s*:)", re.I)
_PHONE = re.compile(r"(?:\+?63|0)\s*9\d{2}[\s-]*\d{3}[\s-]*\d{4}")


def _infer_split(lines: list[str]) -> int | None:
    """Index where the internal part starts in a doc with no dashed line, or None."""
    contact = [i for i, l in enumerate(lines) if _COMPANY_CONTACT.search(l)]
    if contact:
        end = contact[0]
        while end + 1 < len(lines) and (_COMPANY_CONTACT.search(lines[end + 1])
                                        or not lines[end + 1].strip()):
            end += 1
        return end + 1
    return next((i for i, l in enumerate(lines) if i and _INTERNAL_START.match(l)), None)


def split_listing(text: str, strict: bool = False) -> tuple[str, str]:
    """(client-facing part above the dashed separator, internal part below it).

    Docs without the dashed line are split by inference (strict=False): the client part ends
    with our company contact block (email / company numbers), or else right before the first
    internal-looking line (commission, owner, contact person, exact address, intern…). If the
    inferred client part still holds a non-company phone number, it refuses rather than risk
    sending an owner's number."""
    lines = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, line in enumerate(lines):
        if _SEPARATOR.match(line) and any(l.strip() for l in lines[:i]):
            head = [l for l in lines[:i] if not _SEPARATOR.match(l)]  # drop a stray leading rule
            return "\n".join(head).strip(), "\n".join(lines[i + 1:]).strip()
    cut = None if strict else _infer_split(lines)
    if cut is None:
        raise DriveError("No dashed separator line found in the listing doc, and the client-facing "
                         "part couldn't be told apart from the internal notes. Ask the staff member.")
    public = "\n".join(lines[:cut]).strip()
    leaked = [p for p in _PHONE.findall(public) if not _COMPANY_CONTACT.search(p)]
    if not public or leaked:
        raise DriveError("No dashed separator line in the listing doc, and the inferred client part "
                         "contains a non-company phone number (possibly the owner's). Ask the staff "
                         "member to add the dashed line; don't send anything from this doc.")
    return public, "\n".join(lines[cut:]).strip()


def get_listing(folder_id: str, include_internal: bool = False) -> dict:
    """The listing in a property folder: client-facing text, and its photos (and videos)."""
    files = _children(folder_id)
    doc = _listing_doc(files)
    # Read before the text, so an edit between the two reads fails the update instead of passing it.
    revision = _doc_revision(doc["id"]) if include_internal and doc["mimeType"] == GDOC else None
    public, internal = split_listing(_doc_text(doc))
    photos = [f for f in files if f["mimeType"].startswith("image/")]
    videos = [f for f in files if f["mimeType"].startswith("video/")]
    result = {
        "folder_id": folder_id,
        "doc": doc["name"],
        "client_text": public,
        "photos": [{"id": f["id"], "name": f["name"]} for f in photos],
        "videos": [{"id": f["id"], "name": f["name"]} for f in videos],
        "internal_part": "withheld (below the separator — never send to clients)",
    }
    if include_internal:
        result["internal_part"] = "INTERNAL — FOR STAFF ONLY, NEVER SEND:\n" + internal
        result["doc_revision"] = revision  # for update_listing_doc
    return result


def _listing_doc(files: list[dict]) -> dict:
    """The folder's listing doc. A listing folder has exactly one doc, holding the latest info
    (staff rule). With several none is picked: the first by name could be internal notes (its
    "client part" would be sent), a "*" one an old copy."""
    docs = [f for f in files if f["mimeType"] in (GDOC, DOCX)]
    if not docs:
        raise DriveError("No listing document (Google Doc / .docx) in this folder.")
    if len(docs) > 1:
        raise DriveError(_several_docs(docs))
    return docs[0]


def _several_docs(docs: list[dict]) -> str:
    return (f"This listing folder has {len(docs)} docs ({', '.join(d['name'] for d in docs)}); it "
            "should have one doc, with the latest info. Merge what's still current into one, delete "
            "the others in Drive, then try again.")


def _editable_doc(folder_id: str) -> dict:
    """The folder's one listing doc, for an in-place edit through the Docs API (Google Docs only)."""
    doc = _listing_doc(_children(folder_id))
    if doc["mimeType"] != GDOC:
        raise DriveError(f"The listing doc '{doc['name']}' is a .docx, which can't be edited in place. "
                         "In Drive open it with Google Docs and File → Save as Google Docs, delete the "
                         ".docx (one doc per folder), then try again.")
    return doc


def _doc_revision(doc_id: str) -> str | None:
    """The doc's Docs API revision as the upload account reads it: update_listing_doc writes as
    that account, and a revision id only holds for the account that read it. None when that
    account isn't signed in (a read never opens Google's sign-in page) or the read fails."""
    if not _saved_creds(WRITE_SCOPES, WRITE_TOKEN_FILE):
        return None
    try:
        return _docs().documents().get(documentId=doc_id, fields="revisionId").execute(
            num_retries=RETRIES)["revisionId"]
    except Exception:  # noqa: BLE001 — the read itself still works; only an update needs this
        return None


def client_text_problem(listing: dict, chat: str) -> str:
    """What in the doc's client part must not go to `chat` (viber_rules.broken), and how to fix it;
    "" when it's fine."""
    import viber_gc
    import viber_rules

    problem = viber_rules.broken(listing["client_text"], chat, viber_gc.staff_numbers())
    return problem and f"The listing doc '{listing['doc']}': {problem} Fix the doc (update_listing_doc), then send it."


def send_listing(folder_id: str, max_photos: int = 20, include_videos: bool = True,
                 dry_run: bool = False, expect_chat: str = "") -> dict:
    """Send a listing to the OPEN Viber chat: its client-facing text, then its photos together,
    then its videos (a separate batch, so a big upload can't hold up the photos). Some listings
    only have a video. The internal part of the doc is never sent. With `expect_chat`, every
    step refuses unless that chat is the open one."""
    import viber_send
    import viber_ui

    viber_send.require_open_chat(expect_chat)
    listing = get_listing(folder_id)
    if problem := client_text_problem(listing, expect_chat):
        raise DriveError(f"Nothing was sent. {problem}")
    photos = listing["photos"][:max(0, max_photos)]
    videos = listing["videos"] if include_videos else []
    plan = {"doc": listing["doc"], "text": listing["client_text"],
            "files": [m["name"] for m in photos + videos]}
    if dry_run:
        return {"sent": False, "would_send": plan,
                "note": "Nothing sent. Check the chat and the text, then call again without dry_run."}
    # Download first so a Drive error sends nothing.
    photo_paths = download([m["id"] for m in photos])
    video_paths = download([m["id"] for m in videos])
    try:
        text_result = viber_send.reply(listing["client_text"], expect_chat=expect_chat)
        photos_result = viber_ui.send_files(photo_paths, expect_chat=expect_chat) if photo_paths else {}
        videos_result = viber_ui.send_files(video_paths, expect_chat=expect_chat) if video_paths else {}
    finally:
        prune_downloads()  # keep fresh files (Viber may still be uploading); drop old ones
    return {"sent": True, "doc": listing["doc"], "text_verified": text_result.get("verified"),
            "photos_sent": len(photo_paths), "photos_verified": photos_result.get("verified"),
            "videos_sent": len(video_paths), "videos_verified": videos_result.get("verified")}


# ------------------------------------------------------------- the realty website

WEBSITE = "https://realty.alphapremiergroup.com"
# Staff rule (2026-11-12): a listing goes to a client as ONE message, the property's own website
# link with a line asking them to click it for the details. No Drive text, photos, or separate
# detail messages (size, rate, terms) — the page has all of that.
# Typed like a text message (staff, 2026-11-12): lowercase, plain Taglish, "po", no exclamation marks,
# no formal greeting or closing. Politeness comes from the "po"s.
# It never says we're still confirming with the owner (2026-11-28).
LINK_MESSAGE = "hello po, paki-click na lang po 'yung link para sa property details"


def website_ref(folder_id: str) -> str:
    """The listing's ref on the realty website. apg-website's api/cron/drive-sync.php names each
    public listing folder 'APR-' + the first 6 hex digits of md5(folder id), uppercased."""
    return "APR-" + hashlib.md5(folder_id.encode()).hexdigest()[:6].upper()


def website_url(folder_id: str) -> str:
    """The listing's own page on the realty website."""
    return f"{WEBSITE}/properties/{website_ref(folder_id)}"


def listing_link_message(url: str) -> str:
    """The one message that sends a listing to a client: the click-the-link line, then the link."""
    return f"{LINK_MESSAGE}\n\n{url}"


def _ssl_contexts():
    """The system's certificates (they include an office proxy's), then certifi's."""
    yield ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return
    yield ssl.create_default_context(cafile=certifi.where())


def _website_status(url: str, timeout: float = 10.0) -> int | None:
    """The HTTP status of `url`, or None when the site can't be reached."""
    request = urllib.request.Request(url, headers={"User-Agent": "viber-mcp"})
    for context in _ssl_contexts():
        try:
            with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                continue
            return None
        except (OSError, ValueError):
            return None
    return None


def website_has_listing(folder_id: str) -> bool | None:
    """True if the realty website shows this listing, False if its page doesn't exist (the
    listing isn't public or isn't synced yet), None if the site couldn't be reached."""
    status = _website_status(website_url(folder_id))
    if status is None:
        return None
    return 200 <= status < 300


def already_offered(ref: str, messages: list[dict]) -> bool:
    """True if any message in `messages` (backread output, either side) already carries the
    listing's website ref (APR-XXXXXX), i.e. the link was offered in this chat before."""
    want = ref.casefold()
    return any(want in (m.get("text") or "").casefold() for m in messages)


def send_listing_link(folder_id: str, expect_chat: str = "", dry_run: bool = False,
                      fallback: bool = True, check_history: bool = True) -> dict:
    """Send a listing to the OPEN chat the website way: ONE message asking the client to click
    the property's own realty website link for the details, with that link in it.

    A listing the website doesn't show (not public, not synced yet, or the site can't be reached
    from this PC) is sent the Drive way instead (send_listing: client text + photos + videos)
    when `fallback`, so the client still gets it; otherwise nothing is sent. The result's `way`
    says which happened.

    Staff rule (2026-11-12): read the chat's history before offering, so a listing is never sent
    twice. If the link is already in the chat (or the history can't be read) nothing is sent and
    the result says `already_offered`; `check_history=False` skips the check (a brand-new GC)."""
    import viber_send

    viber_send.require_open_chat(expect_chat)
    url = website_url(folder_id)
    if check_history:
        import viber_ui

        ref = website_ref(folder_id)
        try:
            history = viber_ui.backread(until=ref)["messages"]
        except Exception as e:  # can't tell: don't risk a duplicate
            return {"sent": False, "way": None, "url": url, "already_offered": None,
                    "note": f"Nothing sent: couldn't read the chat's history to check that this "
                            f"listing wasn't offered before ({e}). Run backread_chat, then call again "
                            f"with check_history=False if it wasn't."}
        if already_offered(ref, history):
            return {"sent": False, "way": None, "url": url, "already_offered": True,
                    "note": "Nothing sent: this listing's link is already in the chat."}
    on_site = website_has_listing(folder_id)
    if on_site:
        text = listing_link_message(url)
        if dry_run:
            return {"sent": False, "way": "website", "url": url, "would_send": text,
                    "note": "Nothing sent. Check the chat, then call again without dry_run."}
        result = viber_send.reply(text, expect_chat=expect_chat)
        return {"sent": True, "way": "website", "url": url, "verified": result.get("verified")}
    why = ("its page isn't on the realty website (not public or not synced yet)" if on_site is False
           else "the realty website couldn't be reached to check its page")
    if not fallback:
        return {"sent": False, "way": None, "url": url, "note": f"Nothing sent: {why}."}
    out = send_listing(folder_id, dry_run=dry_run, expect_chat=expect_chat)
    out.update(way="drive", url_checked=url, note=f"Sent the Drive way: {why}.")
    return out


# ------------------------------------------------------------- adding new listings


def pick_folder(folders: list[dict], wanted: str, kind: str) -> dict:
    """The one folder whose name is `wanted` (case-insensitive), else the one containing it
    (so deal "LEASE" finds "FOR LEASE/RENT" and "SALE" finds "FOR SALE"). Raises if none or
    several match."""
    w = wanted.strip().casefold()
    if not w:
        raise DriveError(f"No {kind} given.")
    exact = [f for f in folders if f["name"].strip().casefold() == w]
    hits = exact or [f for f in folders if w in f["name"].casefold()]
    names = ", ".join(sorted(f["name"] for f in folders))
    if not hits:
        raise DriveError(f"No {kind} folder matches '{wanted}'. Options: {names}")
    if len(hits) > 1:
        raise DriveError(f"'{wanted}' matches several {kind} folders "
                         f"({', '.join(f['name'] for f in hits)}); be more specific.")
    return hits[0]


def listing_doc_text(text: str, added: str) -> str:
    """The listing doc body: the posted text plus the 'Added to Drive: <date>' line staff add."""
    text = text.strip()
    if "added to drive" in text.casefold():
        return text
    return f"{text}\n\nAdded to Drive: {added}"


def added_to_drive_reply(folder_name: str) -> str:
    """The quote-reply staff post under a listing in the listings GC once it's in Drive."""
    return f"Added to Drive [File name:*{folder_name.strip()}]"


def _norm_message(text: str) -> str:
    # Viber wraps numbers/links in Unicode isolate marks and may trim trailing spaces.
    text = text.replace("⁨", "").replace("⁩", "").replace("\r\n", "\n")
    return "\n".join(line.strip() for line in text.strip().split("\n"))


def find_posted_message(messages: list[dict], text: str) -> int | None:
    """n of MY newest visible text message equal to `text` (or, failing that, starting with its
    first line), from list_messages output. None if it isn't on screen."""
    want = _norm_message(text)
    first = want.split("\n", 1)[0]
    mine = [m for m in messages if m.get("from") == "me" and m.get("kind") == "text"]
    for match in (lambda t: t == want, lambda t: t.split("\n", 1)[0] == first):
        hits = [m["n"] for m in mine if match(_norm_message(m.get("text", "")))]
        if hits:
            return min(hits)
    return None


def listing_key(name: str) -> str:
    """A folder name reduced for duplicate checks: staff write the same place as
    '*Quezon City, 36 Brgy. Vasra' and 'Quezon City, 36 Vasra', so drop the '*', barangay
    prefixes and punctuation."""
    words = re.sub(r"[^\w]+", " ", name.casefold()).split()
    return " ".join(w for w in words if w not in ("brgy", "bgy", "barangay"))


def _check_new_listing(text: str, category: str, deal: str, folder_name: str,
                       photo_paths: list[str], subfolder: str = "",
                       allow_existing: bool = False) -> dict:
    """Validate a new listing and resolve its Drive parent folder. Changes nothing.
    allow_existing: a folder of that name in the same parent is fine (it gets reused)."""
    split_listing(text, strict=True)  # new posts must have the dashed separator
    folder_name = folder_name.strip()
    if not folder_name or "," not in folder_name:
        raise DriveError("folder_name must follow 'City, sqm Area' (e.g. 'Pasay City, 8, 12, 22 Malibay').")
    photos = [Path(p).expanduser().resolve() for p in photo_paths]
    missing = [str(p) for p in photos if not p.is_file()]
    if missing:
        raise DriveError(f"Photo file(s) not found: {', '.join(missing)}")
    root = _listings_root()
    cat = pick_folder([f for f in _children(root) if f["mimeType"] == FOLDER], category, "category")
    parent = pick_folder([f for f in _children(cat["id"]) if f["mimeType"] == FOLDER], deal, "deal")
    path = f"{LISTINGS_ROOT_NAME} / {cat['name']} / {parent['name']}"
    if subfolder.strip():
        parent = pick_folder([f for f in _children(parent["id"]) if f["mimeType"] == FOLDER],
                             subfolder, "subfolder")
        path += f" / {parent['name']}"
    global _tree_cache
    _tree_cache = None  # fresh: a listing another PC added in the last 5 minutes must count
    clash = [p for p in _property_folders()
             if listing_key(p["name"]) == listing_key(folder_name)]
    reuse = None
    if allow_existing:
        # This listing's folder in this parent is reused, under whatever name it has (a
        # hand-made "Quezon City, 860 Brgy. Apolonio Samson" for "Quezon City, 860 Apolonio
        # Samson"): uploading by the exact "*<name>" made a second folder beside it.
        here = [p for p in clash if p.get("parent_id") == parent["id"]]
        clash = [p for p in clash if p.get("parent_id") != parent["id"]]
        starred = [p for p in here if p["name"].strip() == f"*{folder_name}"]
        if len(starred) == 1 or len(here) == 1:
            reuse = (starred or here)[0]
        elif here:
            raise DriveError(f"{len(here)} folders in {path} are this listing "
                             f"({', '.join(p['name'] for p in here)}). Merge them in Drive first.")
    if clash:
        raise DriveError(f"A listing folder named '{folder_name}' already exists "
                         f"({clash[0]['category']} / {clash[0]['deal']}) — it may already be posted. "
                         "Check before adding it again.")
    plan = {"parent_id": parent["id"], "path": path,
            "folder_name": folder_name, "photos": [str(p) for p in photos]}
    if reuse:
        plan["existing_folder"] = {"id": reuse["folder_id"], "name": reuse["name"]}
    return plan


def drive_upload_plan(text: str, plan: dict, added: str) -> dict:
    """What to create in Drive (with the Drive connector — this server never uploads): the folder,
    the listing doc and the photos, named the way staff name them. New listings get the '*'
    identifier on the folder as well as the doc."""
    existing = plan.get("existing_folder")
    return {
        "parent_folder_id": plan["parent_id"],
        "parent_path": plan["path"],
        **({"folder_id": existing["id"]} if existing else {}),  # reused as it is
        "folder_name": existing["name"] if existing else f"*{plan['folder_name']}",
        "doc_title": f"*{plan['folder_name']}",
        "doc_text": listing_doc_text(text, added),
        "photos": [{"path": p, "name": f"AlphaPremier_Photo_{i:02d}{Path(p).suffix.lower() or '.jpg'}"}
                   for i, p in enumerate(plan["photos"], 1)],
    }


_IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".webp": "image/webp", ".mp4": "video/mp4", ".mov": "video/quicktime"}


def _find_child(svc, parent_id: str, name: str, mime: str) -> dict | None:
    q = (f"'{parent_id}' in parents and name = '{_quote(name)}' and mimeType = '{mime}' "
         "and trashed = false")
    files = svc.files().list(q=q, fields="files(id,name)", supportsAllDrives=True,
                             includeItemsFromAllDrives=True).execute(num_retries=RETRIES).get("files", [])
    return files[0] if files else None


def upload_files(folder_id: str, paths: list[str], start: int = 1) -> list[dict]:
    """Upload photos/videos into a Drive folder as AlphaPremier_Photo_NN.<ext> (numbering from
    `start`). Returns [{id, name}]."""
    from googleapiclient.http import MediaFileUpload

    svc = _writer()
    out = []
    for i, p in enumerate(paths, start):
        path = Path(p).expanduser().resolve()
        if not path.is_file():
            raise DriveError(f"File not found: {path}")
        ext = path.suffix.lower() or ".jpg"
        mime = _IMAGE_TYPES.get(ext, "application/octet-stream")
        media = MediaFileUpload(str(path), mimetype=mime, resumable=path.stat().st_size > 5_000_000)
        name = f"AlphaPremier_Photo_{i:02d}{ext}"
        out.append(_create_once(svc, lambda: _find_child(svc, folder_id, name, mime),
                                body={"name": name, "parents": [folder_id]}, media_body=media))
    return out


def _create_once(svc, find, **create) -> dict:
    """files().create that never makes a second copy. Drive can commit a create whose answer is
    lost (a 500, a dropped connection: WinError 10053 is common), and googleapiclient's
    num_retries re-sent it blind. So no blind retry: after a failure `find()` looks for what
    Drive made, and only if it isn't there is the create sent again."""
    from googleapiclient.errors import HttpError

    for attempt in range(RETRIES + 1):
        try:
            return svc.files().create(fields="id,name", supportsAllDrives=True, **create).execute()
        except (HttpError, OSError) as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if isinstance(exc, HttpError) and not (status == 429 or (status or 0) >= 500):
                raise  # a real refusal (403, 404, …): retrying won't help
            made = find()
            if made is not None:
                return made
            if attempt == RETRIES:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def upload_listing(upload: dict) -> dict:
    """Create a drive_upload_plan in Drive with the company account: the '*' folder (reused if
    it's already there), the '*' listing doc as a Google Doc (skipped if it exists), then the
    photos, numbered after any photos already in the folder."""
    from googleapiclient.http import MediaInMemoryUpload

    global _tree_cache
    svc = _writer()
    name = upload["folder_name"]
    if upload.get("folder_id"):  # the listing's existing folder (_check_new_listing found it)
        folder = {"id": upload["folder_id"], "name": name}
    else:
        folder = _find_child(svc, upload["parent_folder_id"], name, FOLDER)
    created_folder = folder is None
    if folder is None:
        parent = upload["parent_folder_id"]
        folder = _create_once(svc, lambda: _find_child(svc, parent, name, FOLDER),
                              body={"name": name, "mimeType": FOLDER, "parents": [parent]})
    doc = None
    if not created_folder:
        # A listing folder has one doc, with the latest info: an existing folder's doc is kept,
        # whatever it's named (a second one beside it left get_listing refusing the folder), and
        # a folder that already has several gets nothing added.
        docs = svc.files().list(
            q=f"'{folder['id']}' in parents and trashed = false and "
              f"(mimeType = '{GDOC}' or mimeType = '{DOCX}')",
            fields="files(id,name,mimeType)", supportsAllDrives=True,
            includeItemsFromAllDrives=True).execute(num_retries=RETRIES).get("files", [])
        if len(docs) > 1:
            raise DriveError(_several_docs(docs) + " Nothing was uploaded.")
        doc = docs[0] if docs else None
    created_doc = doc is None
    if doc is None:
        media = MediaInMemoryUpload(upload["doc_text"].encode("utf-8"), mimetype="text/plain")
        doc = _create_once(svc, lambda: _find_child(svc, folder["id"], upload["doc_title"], GDOC),
                           body={"name": upload["doc_title"], "mimeType": GDOC, "parents": [folder["id"]]},
                           media_body=media)
    existing = svc.files().list(
        q=f"'{folder['id']}' in parents and mimeType contains 'image/' and trashed = false",
        fields="files(id,md5Checksum)", supportsAllDrives=True,
        includeItemsFromAllDrives=True).execute(num_retries=RETRIES).get("files", [])
    # A re-run (post_new_listing's STOP says to re-run add_listing_to_drive) must not upload a
    # photo that an earlier run already put there: same bytes, same md5Checksum.
    there = {f["md5Checksum"] for f in existing if f.get("md5Checksum")}
    wanted = [p["path"] for p in upload.get("photos", [])]
    todo = [p for p in wanted if _md5(p) not in there]
    photos = upload_files(folder["id"], todo, start=len(existing) + 1) if todo else []
    _tree_cache = None
    out = {"folder_id": folder["id"], "folder_created": created_folder,
           "doc_id": doc["id"], "doc_created": created_doc, "photos_uploaded": len(photos),
           "photos_already_there": len(wanted) - len(todo),
           "folder_url": f"https://drive.google.com/drive/folders/{folder['id']}"}
    if not created_doc:
        out["note"] = (f"Kept the folder's doc '{doc['name']}' as it is (one doc per listing). If "
                       "this post has newer details, put them in: get_listing(folder_id, "
                       "include_internal=True), then update_listing_doc.")
    return out


def _md5(path: str) -> str | None:
    try:
        return hashlib.md5(Path(path).expanduser().read_bytes()).hexdigest()
    except OSError:
        return None  # upload_files reports the missing file


_DOC_CHANGED = ("The doc changed since get_listing read it (a coworker's edit, or a recorded "
                "availability check). Nothing was changed: read it again with get_listing(folder_id, "
                "include_internal=True) and redo the edit on that text.")


def replace_text_requests(content: list[dict], text: str) -> list[dict]:
    """Docs batchUpdate requests that make a body's whole text `text` (its final newline can't
    be deleted, so the text goes in before it)."""
    end = content[-1]["endIndex"]
    delete = [{"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}}] if end - 1 > 1 else []
    return delete + [{"insertText": {"location": {"index": 1}, "text": text}}]


def update_listing_doc(folder_id: str, text: str, doc_revision: str = "") -> dict:
    """Replace the whole text of a listing folder's '*' Google Doc (e.g. to reformat it), through
    the Docs API: the doc keeps its id/link, and the edit only goes in if the doc is still at
    `doc_revision`, the revision get_listing(include_internal=True) read. Rewriting it blind lost
    whatever changed in between (a coworker's edit, a recorded availability check). Refuses text
    without the dashed separator."""
    from googleapiclient.errors import HttpError

    split_listing(text, strict=True)
    if not doc_revision.strip():
        raise DriveError("Pass the doc_revision get_listing(folder_id, include_internal=True) returned: "
                         "the doc is only replaced if nobody changed it since it was read. (None there "
                         "means the upload account isn't signed in: drive_sign_in(write=True).)")
    docs = [_editable_doc(folder_id)]
    svc = _docs()
    doc = svc.documents().get(documentId=docs[0]["id"]).execute(num_retries=RETRIES)
    if doc["revisionId"] != doc_revision.strip():
        raise DriveError(_DOC_CHANGED)
    try:
        svc.documents().batchUpdate(documentId=docs[0]["id"], body={
            "requests": replace_text_requests(doc["body"]["content"], text.strip()),
            "writeControl": {"requiredRevisionId": doc["revisionId"]},  # an edit since the read above
        }).execute(num_retries=RETRIES)
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 400 and "revision" in str(exc).lower():
            raise DriveError(_DOC_CHANGED) from exc
        raise
    return {"updated": True, "doc_id": docs[0]["id"], "doc": docs[0]["name"]}


AVAILABILITY_PREFIX = "Last availability check"


def availability_line(status: str, note: str = "", day: date | None = None) -> str:
    """The internal line coworkers read: 'Last availability check (Oct 22, 2026): AVAILABLE. <note>'."""
    day = day or date.today()
    line = f"{AVAILABILITY_PREFIX} ({day:%b} {day.day}, {day.year}): {status.strip().rstrip('.').upper()}."
    return f"{line} {note.strip()}" if note.strip() else line


def _paragraphs(content: list[dict]) -> list[tuple[int, int, str]]:
    """(startIndex, endIndex, text) of a Docs body's top-level paragraphs."""
    return [(el["startIndex"], el["endIndex"],
             "".join(r.get("textRun", {}).get("content", "") for r in el["paragraph"]["elements"]))
            for el in content if "paragraph" in el]


def availability_requests(content: list[dict], line: str) -> list[dict]:
    """Docs batchUpdate requests that make `line` the doc's availability note: it replaces an
    earlier 'Last availability check' line below the dashed separator, else it goes in as the
    first line under the separator (the internal part, never sent to clients)."""
    paras = _paragraphs(content)
    sep = next((i for i, (_, _, text) in enumerate(paras)
                if _SEPARATOR.match(text) and any(t.strip() for _, _, t in paras[:i])), None)
    if sep is None:
        raise DriveError("The listing doc has no dashed separator line, so it has no internal part "
                         "for the note. Add the line first (update_listing_doc).")
    old = next(((start, end) for start, end, text in paras[sep + 1:]
                if text.strip().casefold().startswith(AVAILABILITY_PREFIX.casefold())), None)
    if old:
        return [{"deleteContentRange": {"range": {"startIndex": old[0], "endIndex": old[1] - 1}}},
                {"insertText": {"location": {"index": old[0]}, "text": line}}]
    end = paras[sep][1]
    if sep + 1 < len(paras):
        return [{"insertText": {"location": {"index": end}, "text": line + "\n"}}]
    return [{"insertText": {"location": {"index": end - 1}, "text": "\n" + line}}]  # nothing below it yet


def record_availability(folder_id: str, status: str, note: str = "", checked_on: str = "") -> dict:
    """Write an owner's latest availability answer into a listing doc's internal part, in place
    (formatting and link kept; the previous 'Last availability check' line is replaced).
    checked_on: YYYY-MM-DD of the answer, default today."""
    if not status.strip():
        raise DriveError("status is required, e.g. AVAILABLE, NOT AVAILABLE or UNDER NEGOTIATION.")
    line = availability_line(status, note, date.fromisoformat(checked_on) if checked_on else None)
    docs = [_editable_doc(folder_id)]
    svc = _docs()
    doc = svc.documents().get(documentId=docs[0]["id"]).execute(num_retries=RETRIES)
    requests = availability_requests(doc["body"]["content"], line)
    # The revision guard makes Google reject the edit (instead of misplacing it) if someone
    # changed the doc between the read and the write.
    svc.documents().batchUpdate(documentId=docs[0]["id"], body={
        "requests": requests, "writeControl": {"requiredRevisionId": doc["revisionId"]},
    }).execute(num_retries=RETRIES)
    return {"recorded": True, "doc": docs[0]["name"], "line": line,
            "replaced_previous": len(requests) == 2}


def _shrink(data: bytes, size: int) -> bytes:
    """A JPEG no larger than size x size, upright (phone photos are ~4,000 px and EXIF-rotated)."""
    try:
        from PIL import Image, ImageOps
    except ImportError:  # Pillow is a dependency; only a broken install lacks it
        return data
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    img.thumbnail((size, size))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=80)
    return out.getvalue()


def listing_photos(folder_id: str, max_photos: int = 6, size: int = 1024) -> dict:
    """A listing's photos, downloaded (cached for send_listing) and shrunk, so they can be looked
    at before the listing is recommended — the doc alone doesn't show condition or access."""
    files = _children(folder_id)
    photos = [f for f in files if f["mimeType"].startswith("image/")]
    shown = photos[:max(0, max_photos)]
    return {"images": [_shrink(Path(p).read_bytes(), size) for p in download([f["id"] for f in shown])],
            "names": [f["name"] for f in shown], "total_photos": len(photos),
            "videos": sum(f["mimeType"].startswith("video/") for f in files)}


SOLD_FOLDER_NAME = "SOLD"


def sold_target(category: str, sold_folders: list[dict]) -> dict | None:
    """The folder inside SOLD a listing of `category` goes to: "SOLD <CATEGORY>" (e.g. SOLD
    WAREHOUSE), or "House/Lot Sold" for condos/houses/lots. None = put it in SOLD itself (many
    older sold listings sit there directly)."""
    c = category.strip().casefold()
    by_name = {f["name"].strip().casefold(): f for f in sold_folders}
    if f"sold {c}" in by_name:
        return by_name[f"sold {c}"]
    if "house" in c or "lot" in c or "condo" in c:
        return next((f for n, f in by_name.items() if "house" in n and "sold" in n), None)
    return None


def move_listing_to_sold(folder_id: str) -> dict:
    """Move a listing folder that's no longer available (leased, sold, taken) from its FOR
    LEASE/SALE folder into APR LISTING / SOLD / SOLD <CATEGORY>. Same folder and link; only
    its location changes. Uses the company account (_writer)."""
    global _tree_cache
    # _property_folders also walks SOLD (as category "SOLD", deal "SOLD WAREHOUSE", ...), so a
    # folder already there must be refused, not "moved" up into SOLD itself.
    listing = next((p for p in _property_folders() if p["folder_id"] == folder_id
                    and p["category"].strip().upper() != SOLD_FOLDER_NAME), None)
    if listing is None:
        raise DriveError("That folder isn't an active listing (not under a category's FOR "
                         "LEASE/SALE folder) — it may already be in SOLD.")
    sold = next((f for f in _children(_listings_root())
                 if f["mimeType"] == FOLDER and f["name"].strip().upper() == SOLD_FOLDER_NAME), None)
    if sold is None:
        raise DriveError(f"Can't find the '{SOLD_FOLDER_NAME}' folder in {LISTINGS_ROOT_NAME}.")
    target = sold_target(listing["category"], [f for f in _children(sold["id"]) if f["mimeType"] == FOLDER]) or sold
    try:
        _writer().files().update(fileId=folder_id, addParents=target["id"], removeParents=listing["parent_id"],
                                 fields="id,parents", supportsAllDrives=True).execute(num_retries=RETRIES)
    finally:
        _tree_cache = None  # Drive may have moved it even when the answer was lost
    path = SOLD_FOLDER_NAME + ("" if target is sold else f" / {target['name']}")
    return {"moved": True, "listing": listing["name"], "from": f"{listing['category']} / {listing['deal']}",
            "to": f"{LISTINGS_ROOT_NAME} / {path}",
            "folder_url": f"https://drive.google.com/drive/folders/{folder_id}"}


def add_listing_to_drive(text: str, category: str, deal: str, folder_name: str,
                         photo_paths: list[str], subfolder: str = "",
                         dry_run: bool = False) -> dict:
    """Add a listing that is ALREADY posted (e.g. by staff) to Drive: folder + doc + photos.
    Does not post anything in Viber."""
    from datetime import date

    plan = _check_new_listing(text, category, deal, folder_name, photo_paths, subfolder,
                              allow_existing=True)
    today = date.today()
    upload = drive_upload_plan(text, plan, f"{today:%B} {today.day}, {today.year}")
    if dry_run:
        return {"uploaded": False, "drive_upload": upload, "note": "Nothing created."}
    result = upload_listing(upload)
    result["added_to_drive_reply"] = added_to_drive_reply(plan["folder_name"])
    return result


def is_listings_gc(matched: str) -> bool:
    """True if the opened chat is the listings GC. OCR sometimes tacks a stray mark onto the
    header (seen: 'APR LISTING ONLY w'); anything longer than that is a different chat."""
    got, want = matched.strip().casefold(), LISTINGS_GC.casefold()
    return got == want or (got.startswith(want + " ") and len(got) - len(want) <= 3)


def _open_listings_gc() -> None:
    import viber_send

    opened = viber_send.search_and_open(LISTINGS_GC)
    if not is_listings_gc(opened.get("matched", "")):
        # The matched text can be the sidebar row ('APR LISTING ONLY w Yesterday'); the chat
        # pane's header is the proof of what is open (2026-11-13, live).
        try:
            title = viber_send.current_chat().get("title", "")
        except Exception:  # unreadable header = no proof
            title = ""
        if is_listings_gc(title):
            return
        raise DriveError(f"Opened '{opened.get('matched')}' instead of '{LISTINGS_GC}'. Nothing sent.")


def _quote_reply_posted(text: str, reply_text: str, tries: int = 8) -> dict:
    """Quote-reply `reply_text` to my posted message `text` in the open chat, scrolling up to it."""
    import viber_ocr
    import viber_ui

    viber_ui.jump_to_latest()
    for _ in range(tries):
        n = find_posted_message(viber_ui.list_messages()["messages"], text)
        if n is not None:
            return viber_ui.reply_to_message(n, reply_text, expect_chat=LISTINGS_GC)
        viber_ocr.scroll_and_read("chat", "up", 10)
    raise DriveError("Couldn't find the posted listing on screen to quote-reply to.")


def post_new_listing(text: str, category: str, deal: str, folder_name: str,
                     photo_paths: list[str], subfolder: str = "", dry_run: bool = False) -> dict:
    """Post a NEW listing in the listings GC the way staff do (full text incl. the internal part
    below the dashed line, then the photos, then a dashed separator), then add it to Drive with
    the company account (upload_listing) and post the 'Added to Drive' reply. Without the OAuth
    client it returns the upload plan for the Drive connector instead (the read-only service
    account has no storage). Everything is checked before anything is sent."""
    from datetime import date

    import viber_send
    import viber_ui

    plan = _check_new_listing(text, category, deal, folder_name, photo_paths, subfolder)
    today = date.today()
    upload = drive_upload_plan(text, plan, f"{today:%B} {today.day}, {today.year}")
    if dry_run:
        return {"posted": False, "gc": LISTINGS_GC, "drive_upload": upload,
                "added_to_drive_reply": added_to_drive_reply(plan["folder_name"]),
                "note": "Nothing sent. Call again without dry_run."}

    _open_listings_gc()
    viber_ui.jump_to_latest()
    if find_posted_message(viber_ui.list_messages()["messages"], text) is not None:
        raise DriveError("This listing is already the latest post in the GC. Nothing sent.")
    done: dict = {"gc": LISTINGS_GC, "posted": False}
    # Each post names the GC (expect_chat): the text carries the internal part (owner/agent
    # numbers), and a new post can bring another chat to the front between two sends.
    try:
        viber_send.reply(text.strip(), expect_chat=LISTINGS_GC)
        # reply's own 'verified' gives false negatives on long texts; look for the post itself.
        if find_posted_message(viber_ui.list_messages()["messages"], text) is None:
            raise DriveError("the listing text isn't showing in the GC after sending — check it "
                             "before posting the photos")
        done["text_posted"] = True
        if plan["photos"]:
            done["photos_verified"] = viber_ui.send_files(plan["photos"], expect_chat=LISTINGS_GC
                                                          ).get("verified")
        viber_send.reply(GC_SEPARATOR, expect_chat=LISTINGS_GC)
        done["posted"] = True
    except Exception as e:
        done["STOP"] = (f"Stopped part-way: {e}. Everything listed above here is done — finish the "
                        "rest by hand, don't re-run (it would post the listing twice).")
        return done
    done["drive_upload"] = upload
    if not can_upload():
        done["next"] = ("Drive uploads aren't set up on this PC: create the folder, the doc and the "
                        "photos in drive_upload with the Drive connector, then call "
                        "confirm_listing_in_drive(folder_name, photo count).")
        return done
    try:
        done["drive"] = upload_listing(upload)
        done["confirmed"] = confirm_listing_in_drive(plan["folder_name"], len(plan["photos"]))
    except Exception as e:
        done["STOP"] = (f"Posted in the GC, but adding it to Drive stopped: {e}. Re-run "
                        "add_listing_to_drive (it reuses what's there), then confirm_listing_in_drive.")
    return done


def confirm_listing_in_drive(folder_name: str, photos: int) -> dict:
    """Check a newly posted listing is really in Drive (its folder, the '*' doc and at least
    `photos` photos), then quote-reply 'Added to Drive [File name:*<folder>]' to its GC post."""
    global _tree_cache
    _tree_cache = None  # the folder was just created
    name = folder_name.strip().lstrip("*").strip()  # the folder itself is named "*<name>"
    folders = _property_folders()
    hits = [p for p in folders if p["name"].strip().lstrip("*").strip().casefold() == name.casefold()]
    if not hits:  # a hand-made folder add_listing_to_drive reused ("…, 860 Brgy. Apolonio Samson")
        hits = [p for p in folders if listing_key(p["name"]) == listing_key(name)]
    if len(hits) != 1:
        raise DriveError(f"Expected one Drive folder named '{name}', found {len(hits)}. Nothing posted.")
    files = _children(hits[0]["folder_id"])
    docs = [f for f in files if f["mimeType"] in (GDOC, DOCX)]  # one per listing, any name
    if not docs:
        raise DriveError(f"The folder has no listing doc yet ('*{name}'). Nothing posted.")
    if len(docs) > 1:
        raise DriveError(_several_docs(docs) + " Nothing posted.")
    images = [f for f in files if f["mimeType"].startswith("image/")]
    if len(images) < photos:
        raise DriveError(f"The folder has {len(images)} photo(s), expected {photos}. Nothing posted.")
    text = _doc_text(docs[0])
    _open_listings_gc()
    reply_text = added_to_drive_reply(name)
    _quote_reply_posted(text, reply_text)
    return {"confirmed": True, "folder_id": hits[0]["folder_id"], "photos": len(images),
            "added_to_drive_reply": reply_text}


def remove_downloads(paths: list[str], cache_dir: Path | None = None) -> int:
    """Delete downloaded files — only ones inside the download cache folder. Returns the count."""
    root = (cache_dir or CACHE_DIR).resolve()
    removed = 0
    for p in paths:
        path = Path(p).resolve()
        if path.parent != root or not path.is_file():
            continue  # never touch anything outside the cache
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass  # still open in Viber's upload; clear_downloads gets it later
    return removed


def clear_downloads(cache_dir: Path | None = None) -> dict:
    """Empty the download cache folder (files only; nothing outside it)."""
    root = (cache_dir or CACHE_DIR)
    files = [str(f) for f in root.iterdir() if f.is_file()] if root.exists() else []
    removed = remove_downloads(files, root)
    return {"removed": removed, "left": len(files) - removed, "folder": str(root)}


def prune_downloads(cache_dir: Path | None = None, max_age_days: float | None = None) -> dict:
    """Delete only cache files older than max_age_days (default KEEP_DOWNLOADS_DAYS)."""
    root = (cache_dir or CACHE_DIR)
    days = KEEP_DOWNLOADS_DAYS if max_age_days is None else max_age_days
    cutoff = time.time() - days * 86400
    files = [f for f in root.iterdir() if f.is_file()] if root.exists() else []
    removed = 0
    for f in files:
        # The age is read and the file deleted under the lock _fetch reuses files with, so one
        # a send marks fresh in between is kept.
        with _CACHE_LOCK:
            try:
                if f.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue  # gone meanwhile (a ".part" renamed into place)
            removed += remove_downloads([str(f)], root)
    return {"removed": removed, "kept": len(files) - removed, "older_than_days": days,
            "folder": str(root)}
