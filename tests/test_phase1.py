"""Template, value and engine tests. All fixtures are synthetic (fake names, amounts, accounts)."""

from datetime import date, datetime, time, timezone
from decimal import Decimal

import pytest

from kipu import queries, store
from kipu.mail import message
from kipu.parsing.engine import InternalRules, parse_message, rebuild
from kipu.parsing.templates import Msg, Tx
from kipu.parsing.values import BOGOTA, normalize_name, parse_amount, parse_date, parse_time, resolve_datetime

SENT = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("$200,000", "200000"),
        ("$69,500.00", "69500.00"),
        ("$1.507.013", "1507013"),
        ("$16,898,921.05", "16898921.05"),
        ("$11.721.201.", "11721201"),
        ("COP4.280.686,00", "4280686.00"),
        ("$ 1.500.000,00", "1500000.00"),
        ("250.000", "250000"),
        ("COP320,62", "320.62"),
    ],
)
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Fecha 3 de diciembre de 2026 Hora", date(2026, 12, 3)),
        ("Fecha 25 nov. 2026", date(2026, 11, 25)),
        ("Fecha 2 sept. 2026", date(2026, 9, 2)),
        ("hasta el 31 de mayo del 2026", date(2026, 5, 31)),
        ("el 01/12/26 a las 07:05", date(2026, 12, 1)),
        ("el 2026/10/13 a las 16:05:04", date(2026, 10, 13)),
        ("Fecha del pago: 03/Dic/2026", date(2026, 12, 3)),
        ("el 12:59 a las 10/12/2025", date(2025, 12, 10)),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [("Hora 3:39 p.m.", time(15, 39)), ("a las 9:02 a.m,", time(9, 2)), ("Hora 7:30 p.�m.", time(19, 30)),
     ("12:00 a.m.", time(0, 0)), ("09:29:20", time(9, 29, 20))],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


def test_resolve_datetime_falls_back_to_send_time():
    assert resolve_datetime("no date here", SENT) == SENT.astimezone(BOGOTA)
    # A stated date far from the send date is a misread: trust the send time.
    assert resolve_datetime("el 01/01/2020", SENT) == SENT.astimezone(BOGOTA)
    assert resolve_datetime("Fecha 19 de noviembre de 2026 Hora 8:00 p.m.", SENT) == datetime(
        2026, 11, 19, 20, 0, tzinfo=BOGOTA
    )


def _msg(entity, subject, text, sender="x@example.com"):
    return Msg("1", entity, sender, subject, " ".join(text.split()), SENT)


CASES = [
    # (entity, subject, body, template, kind, direction, amount, account, counterparty)
    ("lulo", "¡Envío con Bre-B exitoso! 💸",
     "Realizaste una transferencia a ANA PEREZ por $200,000 Origen cuenta • 1111 Llave • @ANA1 "
     "ID. transacción • 555 Costo de envío ¡Sin costo! Fecha 3 de noviembre de 2026 Hora 3:39 p.m.",
     "lulo.bre_b_out", "transfer", "out", "200000", "1111", "ANA PEREZ"),
    ("lulo", "Compra realizada",
     "Realizaste una compra en TIENDA X por $69,500.00 Origen tarjeta débito •2222 Lulo bank No. comprobante 77 "
     "Fecha 3 de noviembre de 2026 Hora 8:42 p.m.",
     "lulo.purchase", "purchase", "out", "69500.00", "debit:2222", "TIENDA X"),
    ("lulo", "Compra realizada",
     "Hiciste una compra en LuloX por $1.200.000. Origen Lulo cuenta • 1111 No. comprobante 88 "
     "Fecha 15 de noviembre de 2026 Hora 9:14 a.m.",
     "lulo.lulox_purchase", "investment", "out", "1200000", "1111", "LuloX"),
    ("lulo", "Pago PSE exitoso",
     "Hiciste un pago a Empresa Y por $1.507.013 El cobro se hizo a tu cuenta • 1111 No. comprobante 9 CUS 4242 "
     "Fecha 25 nov. 2026 Hora 9:33 a.m.",
     "lulo.pse_payment", "payment", "out", "1507013", "1111", "Empresa Y"),
    ("lulo", "Sacaste plata",
     "Hemos registrado un retiro sin tarjeta en cajero verde Servibanca por $40,000 Desde la cuenta •1111 "
     "No. comprobante 5 Operación sin costo Fecha 12 de noviembre de 2026 Hora 3:58 p. m.",
     "lulo.cash_withdrawal", "cash_withdrawal", "out", "40000", "1111", "cajero verde Servibanca"),
    ("nequi", "¡Enviaste plata por Bre-B!",
     "Enviaste de manera exitosa 18.000 a la llave 0099 de Restaurante Z el 9 de noviembre de 2026 a la 1:05 p.m. "
     "Revisa el detalle",
     "nequi.bre_b_out", "transfer", "out", "18000", "nequi", "Restaurante Z"),
    ("pse", "PSE - Transacción Aprobada ✅ CUS 4242",
     "Valor: $ 1.507.013,00 Empresa: PAGOS SA Descripción: abc Fecha de la transacción: 25/11/2026 CUS: 4242 Gracias",
     "pse.approved", "payment", "out", "1507013.00", None, "PAGOS SA"),
    ("bancolombia", "Alertas y Notificaciones",
     "Bancolombia: Compraste COP4.280.686,00 en AEROLINEA con tu T.Cred *3333, el 03/11/2026 a las 21:40. Si tienes",
     "bancolombia.credit_card_purchase", "purchase", "out", "4280686.00", "credit:3333", "AEROLINEA"),
    ("bancolombia", "Alertas y Notificaciones",
     "Bancolombia: Compraste COP104.800,00 en RAPPI, el 12:59 a las 10/11/2026. Esta compra esta asociada a T.Cred *3333.",
     "bancolombia.credit_card_purchase_online", "purchase", "out", "104800.00", "credit:3333", "RAPPI"),
    ("bancolombia", "Alertas y Notificaciones",
     "ANA, transferiste $598,000.00 a la llave 123 desde tu cuenta *4444 a ANA PEREZ GOMEZ el 01/11/26 a las 07:05.",
     "bancolombia.bre_b_out", "transfer", "out", "598000.00", "4444", "ANA PEREZ GOMEZ"),
]


@pytest.mark.parametrize("entity, subject, body, template, kind, direction, amount, account, counterparty", CASES)
def test_templates(entity, subject, body, template, kind, direction, amount, account, counterparty):
    out = parse_message(_msg(entity, subject, body))
    assert (out.status, out.template) == ("parsed", template), out.detail
    [tx] = out.txs
    assert (tx.kind, tx.direction, tx.amount, tx.account_ref, tx.counterparty) == (
        kind, direction, Decimal(amount), account, counterparty
    )


def test_ignored_and_unmatched():
    assert parse_message(_msg("lulo", "Compra rechazada", "Compra rechazada en X por $1")).status == "ignored"
    assert parse_message(_msg("lulo", "Algo nuevo", "texto")).status == "unmatched"
    # Subject claimed but body changed: surfaced as failed, not silently dropped.
    out = parse_message(_msg("lulo", "Compra realizada", "un formato que no conocemos"))
    assert (out.status, out.template) == ("failed", "lulo.purchase")


def test_internal_rules():
    rules = InternalRules(["Ana Pérez Gómez"], "co")
    tx = lambda kind, cp: Tx(kind, "out", Decimal(1), SENT, counterparty=cp)  # noqa: E731
    assert rules.reason(tx("transfer", "ANA PEREZ")) == "self"
    assert rules.reason(tx("transfer", "ana pérez gómez")) == "self"
    assert rules.reason(tx("transfer", "ANA")) is None                    # a first name alone is not you
    assert rules.reason(tx("payment", "Bancolombia S.A.")) == "own:bancolombia"
    assert rules.reason(tx("payment", "Koywe")) == "own:hapi"
    assert rules.reason(tx("purchase", "Bancolombia")) is None            # purchases are never internal
    assert normalize_name("Gómez") == "GOMEZ"


def _raw(sender, subject, body, msgid):
    return (
        f"From: {sender}\r\nSubject: {subject}\r\nDate: Wed, 25 Nov 2026 14:40:00 +0000\r\n"
        f"Message-ID: <{msgid}@x>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n"
    ).encode()


def test_rebuild_dedupes_pse_and_summarizes(tmp_path):
    db = store.connect(tmp_path / "k.db")
    emails = [
        ("notificaciones@lulobank.com", "Pago PSE exitoso",
         "Hiciste un pago a Tienda Online por $150.000 El cobro se hizo a tu cuenta • 1111 No. comprobante 1 "
         "CUS 4242 Fecha 25 nov. 2026 Hora 9:33 a.m. Esto es un texto de relleno suficientemente largo."),
        ("serviciopse@achcolombia.com.co", "PSE - Transacción Aprobada ✅ CUS 4242",
         "Valor: $ 150.000,00 Empresa: TIENDA ONLINE SAS Descripción: compra Fecha de la transacción: 25/11/2026 "
         "CUS: 4242 Gracias por utilizar nuestro servicio."),
        ("notificaciones@nequi.com.co", "¡Recibiste plata por Bre-B!",
         "Recibiste 50.000 de ANA PEREZ el 25 de noviembre de 2026 a las 9:02 a.m, desde el banco Lulo. Revisa."),
    ]
    for i, (sender, subject, body) in enumerate(emails):
        raw = _raw(sender, subject, body, i)
        store.insert_raw(db, gm_msgid=str(i), gm_thrid=None, labels=None, received_at=None, raw=raw,
                         parsed=message.parse(raw))
    stats = rebuild(db, ["Ana Perez Gomez"])
    assert stats.status["parsed"] == 3 and stats.duplicates == 1
    assert stats.transactions == 2 and stats.internal == 1

    s = queries.summary(db, start="2026-11-01", end="2026-11-30", group_by="entity")
    assert s["total"] == 150000 and s["groups"] == [
        {"entity": "lulo", "count": 1, "total": 150000.0, "share": 1.0}
    ]
    assert queries.cashflow(db, start="2026-11-01", end="2026-11-30") == [
        {"month": "2026-11", "in": 0.0, "out": 150000.0, "reimbursed": 0.0, "net": -150000.0}
    ]
    # Rebuild is idempotent.
    assert rebuild(db, ["Ana Perez Gomez"]).transactions == 2
