"""Statements and net worth. Statement texts are synthetic excerpts in each bank's layout."""

import re
from datetime import date, datetime
from decimal import Decimal

import pytest

from kipu import networth, store
from kipu.accounts import Account
from kipu.parsing.values import BOGOTA, parse_amount
from kipu.statements import parsers


def _parse(entity, filename, text):
    found = parsers.find(entity, filename)
    assert found and found[0].parse, f"no parser for {filename}"
    return found[0].parse(text, found[1])


def test_parse_amount_statement_forms():
    assert parse_amount("$ .00") == Decimal("0.00")
    assert parse_amount("-1,071.47") == Decimal("-1071.47")
    assert parse_amount("$ 17,025,478") == Decimal("17025478")


def test_nu_statement():
    text = """Nu Placa Número de Cuenta Período
ABC123 11111111 01 - 30 NOV 2026
Tu dinero al inicio del mes $990.524,00
Dinero en tus cajitas
Costos por retiro $0,00
$1.000.000,50
Rendimiento total de tu cuenta +$9.876,54
Tu dinero a final del mes $1.000.400,50"""
    [b] = _parse("nu", "CuentaNu_ABC123_2026-11.pdf", text)
    assert (b.account_ref, b.period_end, b.balance) == ("nu:cuenta", date(2026, 11, 30), Decimal("1000400.50"))
    assert b.detail == {"cajitas": 1000000.5, "rendimientos_mes": 9876.54, "reconciled": False}
    assert b.as_of == datetime(2026, 11, 30, 23, 59, 59, tzinfo=BOGOTA)


@pytest.mark.parametrize(
    "text, end, balance",
    [
        ("Aportes\n+$ 100,000\nRendimiento neto\n+$ 5,000\nSaldo final del período\n"
         "Saldo a corte 31 de Octubre 2026 $ 1,105,000", date(2026, 10, 31), "1105000"),
        ("Período: Agosto 31 de 2026 a Septiembre 30 de 2026\nSaldo inicial Saldo final\n$ 900,000 $ 1,000,000",
         date(2026, 9, 30), "1000000"),
    ],
)
def test_proteccion_fpv_both_layouts(text, end, balance):
    [b] = _parse("proteccion", "XYZ_PensionVoluntaria_202610.pdf", text)
    assert (b.account_ref, b.period_end, b.balance) == ("proteccion:fpv", end, Decimal(balance))


def test_proteccion_cesantias():
    text = ("Saldo del periodo comprendido entre: 2026/04/01 a 2026/09/30\n"
            "Saldo Inicial Aportes Retiro Valorización Saldo Final\n$ 1.000.000 $ 0 $ 0 $ 50.000 $ 1.050.000\n")
    [b] = _parse("proteccion", "XYZ_PensionesCesantias_202609.pdf", text)
    assert (b.period_end, b.balance) == (date(2026, 9, 30), Decimal("1050000"))


def test_bancolombia_statements():
    [s] = _parse("bancolombia", "Extracto_1_202609_CTA_AHORROS_1234.pdf",
                 "DESDE: 2026/06/30 HASTA: 2026/09/30\nSALDO ACTUAL $ .00 RETEFUENTE $ .00")
    assert (s.account_ref, s.period_end, s.balance) == ("bancolombia:savings:1234", date(2026, 9, 30), 0)
    [f] = _parse("bancolombia", "Extracto_2_202611_FIDUCUENTA_5678.pdf",
                 "Desde:20261101 Hasta: 20261130\nREND. NETOS RETENCIÓN NUEVO SALDO\n"
                 "VALOR EN PESOS VALOR EN PESOS VALOR EN PESOS VALOR EN UNIDADES\n66,72 0,00 7.941,41 0,16133678")
    assert (f.account_ref, f.balance) == ("bancolombia:fic:5678", Decimal("7941.41"))


def test_known_documents_are_skipped_and_unknown_surface():
    assert parsers.find("bancolombia", "Extracto_3_202610_TARJETA_AMEX_1111.pdf")[0].parse is None
    assert parsers.find("nu", "certificado-de-retencion-en-la-fuente-2025.pdf")[0].parse is None
    assert parsers.find("nu", "CuentaNuevaRara.pdf") is None


ACCOUNT = Account(id="lulo", entity="lulo", name="Lulo", type="savings", refs=("1234",), track_flows=True)
CARD = Account(id="tc", entity="bancolombia", name="TC", type="credit_card", refs=("credit:1",), track_flows=True)


def _tx(db, entity, ref, direction, amount, when, fee=0, seq=[0]):
    seq[0] += 1
    db.execute(
        """INSERT INTO raw_messages (gm_msgid, from_addr, subject, size, raw, fetched_at)
           VALUES (?, 'x@y', 's', 1, x'00', 'now')""", (str(seq[0]),))
    db.execute(
        """INSERT INTO transactions (gm_msgid, entity, account_ref, template, occurred_at, occurred_on, direction,
                                     amount_minor, fee_minor, kind)
           VALUES (?, ?, ?, 't', ?, ?, ?, ?, ?, 'transfer')""",
        (str(seq[0]), entity, ref, when, when[:10], direction, amount * 100, fee * 100),
    )


def test_position_rolls_forward_tracked_flows(tmp_path):
    db = store.connect(tmp_path / "k.db")
    now = datetime(2026, 12, 4, 12, tzinfo=BOGOTA)
    networth.record(db, ACCOUNT, Decimal(1000), as_of=datetime(2026, 12, 1, 9, tzinfo=BOGOTA))
    _tx(db, "lulo", "1234", "out", 300, "2026-11-30T10:00:00-05:00")   # before the anchor: ignored
    _tx(db, "lulo", "1234", "in", 500, "2026-12-02T10:00:00-05:00")
    _tx(db, "lulo", "1234", "out", 200, "2026-12-03T10:00:00-05:00", fee=1)
    _tx(db, "nequi", "1234", "in", 999, "2026-12-03T10:00:00-05:00")   # other entity: ignored
    p = networth.position(db, ACCOUNT, now)
    assert (p.status, p.balance, p.flow_count) == ("estimated", Decimal(1299), 2)

    # Liabilities: purchases raise the debt, payments lower it.
    networth.record(db, CARD, Decimal(100), as_of=datetime(2026, 12, 1, tzinfo=BOGOTA))
    _tx(db, "bancolombia", "credit:1", "out", 40, "2026-12-02T10:00:00-05:00")
    _tx(db, "bancolombia", "credit:1", "in", 100, "2026-12-03T10:00:00-05:00")
    assert networth.position(db, CARD, now).balance == Decimal(40)


def test_net_worth_statuses_and_fx(tmp_path):
    db = store.connect(tmp_path / "k.db")
    db.execute("INSERT INTO fx_rates VALUES ('2026-12-04', 'USD/COP', '4000', 'test')")
    usd = Account(id="hapi", entity="hapi", name="Hapi", type="brokerage", currency="USD", max_age_days=7)
    old = Account(id="fpv", entity="proteccion", name="FPV", type="pension_voluntary", max_age_days=45)
    unknown = Account(id="nequi", entity="nequi", name="Nequi", type="savings")
    networth.record(db, usd, Decimal(10))
    networth.record(db, old, Decimal(500), as_of=datetime(2020, 1, 31, tzinfo=BOGOTA))
    nw = networth.net_worth(db, [usd, old, unknown], refresh_fx=False)
    assert nw["total_cop"] == 40500
    assert [p["status"] for p in nw["positions"]] == ["verified", "stale", "unknown"]
    assert nw["missing"] == ["nequi"]
