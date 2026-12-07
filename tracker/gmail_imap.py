"""Read candidate job-application emails from Gmail over IMAP (read-only).

Uses Gmail's IMAP extensions:
  X-GM-RAW    -> run a normal Gmail search query server-side
  X-GM-MSGID  -> Gmail's permanent, unique message id (used for de-duplication)
  X-GM-THRID  -> Gmail's thread id (used to tie follow-ups to the same application)
"""
from __future__ import annotations

import email
import email.policy
import html
import imaplib
import re
from datetime import date, datetime
from email.utils import parsedate_to_datetime

IMAP_HOST = "imap.gmail.com"

# Gmail search: {a b c} means a OR b OR c. Deliberately broad - Claude does the real filtering.
SEARCH_TERMS = (
    "{application applying applied interview interviews assessment candidate candidacy "
    "recruiter recruiting hiring position offer screening hirevue codesignal hackerrank}"
)
EXCLUDE = "-in:sent -in:chats -in:spam -in:trash"


def _find_all_mail(conn: imaplib.IMAP4_SSL) -> str:
    """Find the 'All Mail' folder by its \\All flag (name differs by language)."""
    typ, data = conn.list()
    if typ == "OK":
        for raw in data:
            line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
            if "\\All" in line:
                m = re.match(r'\((?P<flags>[^)]*)\) "(?P<d>[^"]*)" (?P<name>.+)$', line)
                if m:
                    name = m.group("name").strip()
                    return name if name.startswith('"') else f'"{name}"'
    return "INBOX"


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _body_text(msg: email.message.EmailMessage) -> str:
    plain, htm = None, None
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(errors="replace")
        if ctype == "text/plain" and plain is None:
            plain = content
        elif ctype == "text/html" and htm is None:
            htm = content
    text = plain if plain and len(plain.strip()) > 40 else (_html_to_text(htm) if htm else (plain or ""))
    return re.sub(r"\s{3,}", "\n\n", text).strip()


def fetch_new_emails(address: str, app_password: str, since: date, known_ids: set[str],
                     log=print, batch: int = 40, state: dict | None = None) -> tuple[list[dict], dict]:
    """Return (new job-looking emails not in known_ids, new mailbox position).

    `state` = {"uidvalidity", "last_uid", "since"} from the previous run. When it is valid, only mail that
    arrived after last_uid is searched, so a refresh takes a second or two instead of re-scanning everything.
    """
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    try:
        conn.login(address, app_password)
        folder = _find_all_mail(conn)
        typ, _ = conn.select(folder, readonly=True)
        if typ != "OK":
            raise RuntimeError(f"Could not open mailbox {folder}")
        uidvalidity = (conn.response("UIDVALIDITY")[1] or [b"0"])[0]
        uidvalidity = (uidvalidity or b"0").decode() if isinstance(uidvalidity, bytes) else str(uidvalidity)
        typ, st = conn.status(folder, "(UIDNEXT)")
        m = re.search(rb"UIDNEXT (\d+)", st[0] if st and st[0] else b"")
        top_uid = int(m.group(1)) - 1 if m else 0

        query = f"after:{since:%Y/%m/%d} {SEARCH_TERMS} {EXCLUDE}"
        incremental = bool(state and state.get("uidvalidity") == uidvalidity and state.get("since") == str(since)
                           and int(state.get("last_uid") or 0) > 0)
        if incremental:
            last = int(state["last_uid"])
            typ, data = conn.uid("SEARCH", f"UID {last + 1}:*", "X-GM-RAW", f'"{query}"')
        else:
            typ, data = conn.uid("SEARCH", "X-GM-RAW", f'"{query}"')
        if typ != "OK":
            raise RuntimeError(f"Gmail search failed: {data}")
        uids = data[0].split() if data and data[0] else []
        if incremental:  # "n:*" always returns the newest message even if it is older than n
            uids = [u for u in uids if int(u) > last]
            if uids:
                log(f"{len(uids)} new job-looking email(s) since last check")
        else:
            log(f"Full scan: Gmail search matched {len(uids)} emails since {since}")
        new_state = {"uidvalidity": uidvalidity, "last_uid": max([top_uid] + [int(u) for u in uids]), "since": str(since)}

        # Step 1: cheap fetch of Gmail ids only, so already-processed mail is skipped.
        new_uids: list[bytes] = []
        for i in range(0, len(uids), 500):
            chunk = b",".join(uids[i:i + 500])
            typ, data = conn.uid("FETCH", chunk, "(X-GM-MSGID)")
            for item in data or []:
                line = item[0] if isinstance(item, tuple) else item
                if not isinstance(line, bytes):
                    continue
                m_id = re.search(rb"X-GM-MSGID (\d+)", line)
                m_uid = re.search(rb"UID (\d+)", line)
                if m_id and m_uid and m_id.group(1).decode() not in known_ids:
                    new_uids.append(m_uid.group(1))
        if not incremental or new_uids:
            log(f"{len(new_uids)} of them not seen before")

        # Step 2: download full messages for the new ones only (BODY.PEEK keeps them unread).
        out: list[dict] = []
        for i in range(0, len(new_uids), batch):
            chunk = b",".join(new_uids[i:i + batch])
            typ, data = conn.uid("FETCH", chunk, "(X-GM-MSGID X-GM-THRID BODY.PEEK[])")
            for item in data or []:
                e = _parse(item)
                if e:
                    out.append(e)
            if len(new_uids) > batch:
                log(f"Downloaded {min(i + batch, len(new_uids))}/{len(new_uids)}")
        out.sort(key=lambda e: e["date"])
        return out, new_state
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _parse(item) -> dict | None:
    if not isinstance(item, tuple):
        return None
    head, raw = item[0], item[1]
    m_id = re.search(rb"X-GM-MSGID (\d+)", head)
    m_th = re.search(rb"X-GM-THRID (\d+)", head)
    if not m_id:
        return None
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        dt = parsedate_to_datetime(msg["Date"]).astimezone()
    except Exception:
        dt = datetime.now().astimezone()
    return {
        "msgid": m_id.group(1).decode(),
        "thrid": m_th.group(1).decode() if m_th else None,
        "date": dt.isoformat(timespec="seconds"),
        "sender": str(msg.get("From", "")),
        "subject": str(msg.get("Subject", "")),
        "body": _body_text(msg),
    }


def fetch_messages(address: str, app_password: str, msgids: list[str]) -> list[dict]:
    """Download specific emails by Gmail message id (used to retry ones that failed last time)."""
    out: list[dict] = []
    if not msgids:
        return out
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    try:
        conn.login(address, app_password)
        conn.select(_find_all_mail(conn), readonly=True)
        for mid in msgids:
            typ, data = conn.uid("SEARCH", "X-GM-MSGID", mid)
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            if uids:
                typ, data = conn.uid("FETCH", uids[0], "(X-GM-MSGID X-GM-THRID BODY.PEEK[])")
                out += [e for e in map(_parse, data or []) if e]
        return out
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def fetch_bodies(address: str, app_password: str, msgids: list[str], log=print) -> dict[str, str]:
    """Download the text of specific emails by Gmail message id (used to backfill older rows)."""
    out: dict[str, str] = {}
    if not msgids:
        return out
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    try:
        conn.login(address, app_password)
        conn.select(_find_all_mail(conn), readonly=True)
        for mid in msgids:
            typ, data = conn.uid("SEARCH", "X-GM-MSGID", mid)
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            if not uids:
                continue
            typ, data = conn.uid("FETCH", uids[0], "(BODY.PEEK[])")
            for item in data or []:
                if isinstance(item, tuple):
                    msg = email.message_from_bytes(item[1], policy=email.policy.default)
                    out[mid] = _body_text(msg)
                    break
        log(f"Downloaded text for {len(out)} older emails")
        return out
    finally:
        try:
            conn.logout()
        except Exception:
            pass
