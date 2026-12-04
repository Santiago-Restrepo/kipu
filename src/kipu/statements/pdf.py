"""Decrypt and extract text from PDF attachments, locally. Decrypted PDFs never touch disk."""

from __future__ import annotations

import io
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

import pdfplumber
import pikepdf

from kipu.mail import message


class Locked(Exception):
    """The PDF is encrypted and none of the passwords opened it."""


@dataclass
class PdfAttachment:
    gm_msgid: str
    filename: str
    data: bytes


def pdf_attachments(raw: bytes, gm_msgid: str) -> Iterator[PdfAttachment]:
    for part in message.parse_bytes(raw).walk():
        name = part.get_filename()
        if name and (name.lower().endswith(".pdf") or part.get_content_type() == "application/pdf"):
            yield PdfAttachment(gm_msgid, name, part.get_payload(decode=True) or b"")


def extract_text(data: bytes, passwords: list[str]) -> str:
    pdf = None
    for pw in ["", *passwords]:
        try:
            pdf = pikepdf.open(io.BytesIO(data), password=pw)
            break
        except pikepdf.PasswordError:
            continue
    if pdf is None:
        raise Locked()
    plain = io.BytesIO()
    pdf.save(plain)
    pdf.close()
    plain.seek(0)
    with pdfplumber.open(plain) as doc:
        return "\n\f\n".join(page.extract_text() or "" for page in doc.pages)


def cached_text(db: sqlite3.Connection, att: PdfAttachment, passwords: list[str]) -> str:
    row = db.execute(
        "SELECT text FROM attachment_text WHERE gm_msgid = ? AND filename = ?", (att.gm_msgid, att.filename)
    ).fetchone()
    if row:
        return row[0]
    text = extract_text(att.data, passwords)
    with db:
        db.execute(
            "INSERT OR REPLACE INTO attachment_text (gm_msgid, filename, text) VALUES (?, ?, ?)",
            (att.gm_msgid, att.filename, text),
        )
    return text
