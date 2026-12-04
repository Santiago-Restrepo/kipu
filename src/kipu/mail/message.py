"""Turn raw RFC 822 bytes into the fields Kipu indexes, and readable text."""

from __future__ import annotations

import email
import email.utils
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage

from bs4 import BeautifulSoup


@dataclass
class Attachment:
    filename: str
    content_type: str
    size: int


@dataclass
class ParsedMessage:
    message_id: str | None
    from_addr: str
    from_name: str | None
    subject: str
    sent_at: datetime | None
    attachments: list[Attachment] = field(default_factory=list)


def parse_bytes(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=policy.default)


def _header(msg: EmailMessage, name: str) -> str:
    try:
        value = msg.get(name)
        return str(value) if value is not None else ""
    except Exception:  # malformed header: fall back to the undecoded value
        return str(msg.get_all(name, [""])[0] or "")


def sender(msg: EmailMessage) -> tuple[str, str | None]:
    name, addr = email.utils.parseaddr(_header(msg, "From"))
    return addr.strip().lower(), (name.strip() or None)


def sent_at(msg: EmailMessage) -> datetime | None:
    raw = _header(msg, "Date")
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def attachments(msg: EmailMessage) -> list[Attachment]:
    out = []
    for part in msg.walk():
        filename = part.get_filename()
        if not filename or part.is_multipart():
            continue
        payload = part.get_payload(decode=True) or b""
        out.append(Attachment(filename, part.get_content_type(), len(payload)))
    return out


def parse(raw: bytes) -> ParsedMessage:
    msg = parse_bytes(raw)
    addr, name = sender(msg)
    return ParsedMessage(
        message_id=_header(msg, "Message-ID").strip() or None,
        from_addr=addr,
        from_name=name,
        subject=" ".join(_header(msg, "Subject").split()),
        sent_at=sent_at(msg),
        attachments=attachments(msg),
    )


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def _content(part: EmailMessage) -> str:
    """Decoded part text. Some banks declare UTF-8 but send Windows-1252; retry when decoding broke."""
    text = part.get_content()
    if "�" in text:
        raw = part.get_payload(decode=True) or b""
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp1252", errors="replace")
    return text


def body_text(msg: EmailMessage) -> str:
    """Best readable text: text/plain if present and non-trivial, else HTML flattened."""
    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    if plain is not None:
        text = _content(plain).strip()
        if len(text) > 40 or html is None:
            return text
    if html is not None:
        return html_to_text(_content(html))
    return ""


_AMOUNT = re.compile(r"(?:[$€]\s?)?\d[\d.,]*")
_HEXISH = re.compile(r"\b[A-Z0-9]{8,}\b")


def subject_template(subject: str) -> str:
    """Collapse the variable bits of a subject so templates group together."""
    s = _HEXISH.sub("<ID>", subject)
    s = _AMOUNT.sub("#", s)
    return " ".join(s.split())
