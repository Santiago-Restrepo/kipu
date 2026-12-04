"""Read-only Gmail access over IMAP, using Gmail's extensions:

- X-GM-RAW: Gmail search syntax (`from:(a OR b) after:2025/01/01`) on the server.
- X-GM-MSGID: a stable, account-wide message id we use for idempotency.

Mail is always opened read-only and fetched with BODY.PEEK, so nothing is
marked as read and nothing is ever modified.
"""

from __future__ import annotations

import imaplib
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone

HOST = "imap.gmail.com"

_RECORD_START = re.compile(rb"^\d+ \(")
_LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')
_UID = re.compile(rb"\bUID (\d+)")
_MSGID = re.compile(rb"\bX-GM-MSGID (\d+)")
_THRID = re.compile(rb"\bX-GM-THRID (\d+)")
_LABELS = re.compile(rb"\bX-GM-LABELS \((.*?)\)")
_INTERNALDATE = re.compile(rb'\bINTERNALDATE "([^"]+)"')


class ImapError(Exception):
    pass


@dataclass
class FetchedMessage:
    uid: int
    gm_msgid: str
    gm_thrid: str | None
    labels: str | None
    received_at: datetime | None
    raw: bytes


@dataclass
class FetchedHeaders:
    uid: int
    gm_msgid: str
    headers: bytes


def _records(data: list) -> Iterator[tuple[bytes, list[tuple[bytes, bytes]]]]:
    """Group imaplib FETCH output into (metadata, [(literal_prefix, literal)]) per message.

    imaplib returns a flat list mixing `bytes` (no literal) and
    `(prefix, literal)` tuples; a message's attributes can be split across
    several items, so we accumulate until the next `<seq> (` starts.
    """
    meta = b""
    literals: list[tuple[bytes, bytes]] = []
    started = False
    for item in data:
        if item is None:
            continue
        head = item[0] if isinstance(item, tuple) else item
        if _RECORD_START.match(head):
            if started:
                yield meta, literals
            meta, literals, started = b"", [], True
        if isinstance(item, tuple):
            meta += item[0]
            literals.append((item[0], item[1]))
        else:
            meta += item
    if started:
        yield meta, literals


def _body_literal(literals: list[tuple[bytes, bytes]]) -> bytes | None:
    for prefix, literal in literals:
        if b"BODY[" in prefix:
            return literal
    return None


def _parse_internaldate(meta: bytes) -> datetime | None:
    m = _INTERNALDATE.search(meta)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1).decode().strip(), "%d-%b-%Y %H:%M:%S %z")
    except ValueError:
        return None
    return dt.astimezone(timezone.utc)


def _uid_set(uids: Iterable[int]) -> str:
    return ",".join(str(u) for u in uids)


def _chunks(items: list[int], size: int) -> Iterator[list[int]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Gmail:
    def __init__(self, email: str, password: str):
        self.email = email
        self._password = password
        self.conn: imaplib.IMAP4_SSL | None = None
        self.all_mail: str | None = None
        self.total: int = 0

    def __enter__(self) -> "Gmail":
        self.conn = imaplib.IMAP4_SSL(HOST)
        try:
            self.conn.login(self.email, self._password)
        except imaplib.IMAP4.error as e:
            raise ImapError(f"Gmail rejected the login: {e}") from e
        self.all_mail = self._find_all_mail()
        typ, data = self.conn.select(self.all_mail, readonly=True)
        if typ != "OK":
            raise ImapError(f"Could not open {self.all_mail}: {data}")
        self.total = int(data[0])
        return self

    def __exit__(self, *exc) -> None:
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass

    def _find_all_mail(self) -> str:
        """The 'All Mail' folder is localized ('[Gmail]/Todos' in Spanish); find it by its \\All flag."""
        typ, data = self.conn.list()
        if typ != "OK":
            raise ImapError("LIST failed")
        for line in data:
            if not isinstance(line, bytes):
                continue
            m = _LIST_LINE.match(line)
            if m and rb"\All" in m.group("flags"):
                return m.group("name").decode()  # already quoted / mUTF-7 encoded as needed
        raise ImapError("Could not find Gmail's All Mail folder. Is 'Show in IMAP' enabled for it?")

    def search(self, query: str) -> list[int]:
        """Gmail-syntax search; returns UIDs in the All Mail folder."""
        typ, data = self.conn.uid("SEARCH", "X-GM-RAW", _quote(query))
        if typ != "OK":
            raise ImapError(f"Search failed for {query!r}: {data}")
        return [int(x) for x in data[0].split()] if data and data[0] else []

    def fetch_msgids(self, uids: list[int], batch: int = 1000) -> dict[int, str]:
        out: dict[int, str] = {}
        for chunk in _chunks(uids, batch):
            typ, data = self.conn.uid("FETCH", _uid_set(chunk), "(X-GM-MSGID)")
            if typ != "OK":
                raise ImapError(f"FETCH X-GM-MSGID failed: {data}")
            for meta, _ in _records(data):
                uid, msgid = _UID.search(meta), _MSGID.search(meta)
                if uid and msgid:
                    out[int(uid.group(1))] = msgid.group(1).decode()
        return out

    def fetch_headers(
        self, uids: list[int], fields: tuple[str, ...] = ("FROM", "SUBJECT", "DATE"), batch: int = 500
    ) -> Iterator[list[FetchedHeaders]]:
        spec = f"(X-GM-MSGID BODY.PEEK[HEADER.FIELDS ({' '.join(fields)})])"
        for chunk in _chunks(uids, batch):
            typ, data = self.conn.uid("FETCH", _uid_set(chunk), spec)
            if typ != "OK":
                raise ImapError(f"FETCH headers failed: {data}")
            out = []
            for meta, literals in _records(data):
                uid, msgid, body = _UID.search(meta), _MSGID.search(meta), _body_literal(literals)
                if uid and msgid and body is not None:
                    out.append(FetchedHeaders(int(uid.group(1)), msgid.group(1).decode(), body))
            yield out

    def fetch_full(self, uids: list[int], batch: int = 25) -> Iterator[list[FetchedMessage]]:
        spec = "(X-GM-MSGID X-GM-THRID X-GM-LABELS INTERNALDATE BODY.PEEK[])"
        for chunk in _chunks(uids, batch):
            typ, data = self.conn.uid("FETCH", _uid_set(chunk), spec)
            if typ != "OK":
                raise ImapError(f"FETCH full failed: {data}")
            out = []
            for meta, literals in _records(data):
                uid, msgid, body = _UID.search(meta), _MSGID.search(meta), _body_literal(literals)
                if not (uid and msgid and body is not None):
                    continue
                thrid, labels = _THRID.search(meta), _LABELS.search(meta)
                out.append(
                    FetchedMessage(
                        uid=int(uid.group(1)),
                        gm_msgid=msgid.group(1).decode(),
                        gm_thrid=thrid.group(1).decode() if thrid else None,
                        labels=labels.group(1).decode(errors="replace") if labels else None,
                        received_at=_parse_internaldate(meta),
                        raw=body,
                    )
                )
            yield out
