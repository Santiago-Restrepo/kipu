from datetime import date, datetime, timezone

from kipu import registry, store
from kipu.mail import message
from kipu.mail.imap import _parse_internaldate, _records, _body_literal, _UID, _MSGID
from kipu.sync import build_query

RAW = (
    b"From: Lulo Bank <Notificaciones@LuloBank.com>\r\n"
    b"To: someone@example.com\r\n"
    b"Subject: =?UTF-8?Q?Recibiste_una_transferencia?=\r\n"
    b"Date: Thu, 03 Dec 2026 10:15:00 -0500\r\n"
    b"Message-ID: <abc@lulobank.com>\r\n"
    b"MIME-Version: 1.0\r\n"
    b"Content-Type: multipart/mixed; boundary=XX\r\n\r\n"
    b"--XX\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
    b"<html><body><p>Recibiste <b>$ 150.000</b></p><style>p{}</style></body></html>\r\n"
    b"--XX\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=\"extracto.pdf\"\r\n"
    b"Content-Transfer-Encoding: base64\r\n\r\nJVBERi0=\r\n"
    b"--XX--\r\n"
)


def test_parse_message():
    p = message.parse(RAW)
    assert p.from_addr == "notificaciones@lulobank.com"
    assert p.from_name == "Lulo Bank"
    assert p.subject == "Recibiste una transferencia"
    assert p.sent_at == datetime(2026, 12, 3, 15, 15, tzinfo=timezone.utc)
    assert [a.filename for a in p.attachments] == ["extracto.pdf"]
    assert message.body_text(message.parse_bytes(RAW)) == "Recibiste\n$ 150.000"


def test_subject_template():
    assert message.subject_template("Compra por $1.250.000 en TIENDA 4512") == "Compra por # en TIENDA #"
    assert message.subject_template("Pago PSE CUS 3F9A21BC77") == "Pago PSE CUS <ID>"


def test_fetch_records_split_across_items():
    data = [
        (b'1 (X-GM-MSGID 111 X-GM-THRID 9 UID 10 INTERNALDATE " 3-Dec-2026 10:15:00 -0500" BODY[] {3}', b"abc"),
        b")",
        (b"2 (X-GM-MSGID 222 BODY[] {3}", b"def"),
        b" UID 11)",
    ]
    recs = list(_records(data))
    assert len(recs) == 2
    (m1, l1), (m2, l2) = recs
    assert _UID.search(m1).group(1) == b"10" and _MSGID.search(m1).group(1) == b"111"
    assert _body_literal(l1) == b"abc"
    assert _UID.search(m2).group(1) == b"11" and _body_literal(l2) == b"def"
    assert _parse_internaldate(m1) == datetime(2026, 12, 3, 15, 15, tzinfo=timezone.utc)


def test_registry_matching():
    assert registry.entity_for("NU@nu.com.co").key == "nu"
    assert registry.entity_for("promos@lulobank.com").key == "lulo"
    assert registry.entity_for("x@mail.bancolombia.com.co").key == "bancolombia"
    assert registry.entity_for("x@example.com") is None
    assert registry.is_tracked_sender("nu@nu.com.co")
    assert not registry.is_tracked_sender("promos@lulobank.com")


def test_build_query():
    q = build_query(["a@x.com", "b@y.com"], date(2025, 12, 4))
    assert q == "from:(a@x.com OR b@y.com) after:2025/12/04"


def test_store_is_idempotent(tmp_path):
    db = store.connect(tmp_path / "k.db")
    kw = dict(gm_msgid="1", gm_thrid=None, labels=None, received_at=None, raw=RAW, parsed=message.parse(RAW))
    assert store.insert_raw(db, **kw) is True
    assert store.insert_raw(db, **kw) is False
    assert store.known_msgids(db, ["1", "2"]) == {"1"}
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(store.MIGRATIONS)
