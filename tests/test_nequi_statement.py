"""Nequi statements: every movement, including what Nequi never emails (QR, cash, Nequi-to-Nequi)."""

from datetime import date, datetime
from decimal import Decimal

from kipu import untracked
from kipu.accounts import Account
from kipu.ledger import _own_unnamed_inflows, _supersede
from kipu.parsing.engine import InternalRules, tx_row
from kipu.parsing.templates import Tx
from kipu.parsing.values import BOGOTA
from kipu.statements import parsers
from kipu.statements.engine import Coverage

# Invented data (Ana Pérez), in the layout of extracto_cuentaYYYYMM.pdf: newest first.
NEQUI_TEXT = """Extracto de depósito de bajo monto de:
NEQUI S.A. Compañía de Financiamiento
ANA PEREZ GOMEZ
Número de depósito de bajo monto: 3000000000
Estado de depósito de bajo monto para el período de: 2026/02/01 a 2026/02/28
Resumen
Saldo anterior $10,000.50 Saldo promedio $20,000.00
Total abonos $2,100,001.20 Cargos $0.00
Saldo actual $4,381.70 Retefuente $0.00
Fecha del movimiento Descripción Valor Saldo
28/02/2026 RETIRO EN CAJERO $-1,900,000.00 $14,601.70
27/02/2026 RECIBI POR BRE-B DE: $1,900,000.00 $1,914,601.70
26/02/2026 PAGO EN QR BRE-B: Restaurante $-18,000.00 $14,601.70
25/02/2026 Reversión de pago en MARTA RUIZ $40,000.00 $32,601.70
25/02/2026 COMPRA EN TIENDA UNO $-40,000.00 $-7,398.30

Fecha del movimiento Descripción Valor Saldo
25/02/2026 Pago en MARTA RUIZ GIL $-40,000.00 $32,601.70
20/02/2026 ANA*** PER*** GOM*** $-30,000.00 $72,601.70
18/02/2026 LUI*** MAR*** $-12,000.00 $102,601.70
16/02/2026 Recarga desde Bancolombia $50,000.00 $114,601.70
16/02/2026 ENVIO CON BRE-B A: PEDRO $-20,000.00 $64,601.70
16/02/2026 REVERSO GRAVAMEN AL $80.00 $84,601.70
16/02/2026 GRAVAMEN AL MOVIMIENTO $-80.00 $84,521.70
16/02/2026 Gravamen al Movimiento $-120.00 $84,601.70
15/02/2026 Para CARLOS GIL $-5,000.00 $114,601.70
14/02/2026 De CARLOS GIL $60,000.00 $119,601.70
12/02/2026 Recarga Cívica $-10,000.00 $59,601.70
11/02/2026 PAGO FACTURA CLARO $-50,000.00 $69,601.70
10/02/2026 Recarga Nequi PSE $100,000.00 $69,601.70
07/02/2026 Pago de Intereses $1.20 $-30,398.30
05/02/2026 COMPRA EN SPOTIFY $-30,500.00 $-30,399.50
https://www.nequi.com.co/tarifas-nequi"""


def _statement():
    fp, fm = parsers.find("nequi", "extracto_cuenta202602.pdf")
    [b] = fp.parse(NEQUI_TEXT, fm)
    return b


def test_nequi_statement_reconciles_and_reads_every_movement():
    b = _statement()
    assert b.reconciled and b.detail["reconciled"]
    assert (b.period_start, b.period_end, b.balance) == (date(2026, 2, 1), date(2026, 2, 28), Decimal("4381.70"))
    assert b.account_ref == b.movements_account == "nequi"
    got = [(t.occurred_at.day, t.kind, t.direction, t.amount, t.counterparty, t.internal_reason) for t in b.movements]
    assert got == [
        (28, "cash_withdrawal", "out", Decimal("1900000.00"), "Cajero", None),
        (27, "transfer", "in", Decimal("1900000.00"), None, None),
        (26, "purchase", "out", Decimal("18000.00"), "Restaurante", None),
        (25, "transfer", "in", Decimal("40000.00"), "Reversión de pago en MARTA RUIZ", "reversed"),
        (25, "purchase", "out", Decimal("40000.00"), "TIENDA UNO", None),       # same amount, other name
        (25, "purchase", "out", Decimal("40000.00"), "MARTA RUIZ GIL", "reversed"),
        (20, "transfer", "out", Decimal("30000.00"), "ANA*** PER*** GOM***", None),
        (18, "transfer", "out", Decimal("12000.00"), "LUI*** MAR***", None),
        (16, "transfer", "in", Decimal("50000.00"), "Bancolombia", None),
        (16, "transfer", "out", Decimal("20000.00"), "PEDRO", None),
        (16, "transfer", "in", Decimal("80.00"), "REVERSO GRAVAMEN AL", "reversed"),
        (16, "payment", "out", Decimal("80.00"), "Gravamen 4x1000", "reversed"),
        (16, "payment", "out", Decimal("120.00"), "Gravamen 4x1000", None),
        (15, "transfer", "out", Decimal("5000.00"), "CARLOS GIL", None),
        (14, "transfer", "in", Decimal("60000.00"), "CARLOS GIL", None),
        (12, "purchase", "out", Decimal("10000.00"), "Cívica - Metro de Medellín", None),
        (11, "payment", "out", Decimal("50000.00"), "CLARO", None),
        (10, "transfer", "in", Decimal("100000.00"), "PSE", "self"),
        (7, "interest", "in", Decimal("1.20"), "Nequi", None),
        (5, "purchase", "out", Decimal("30500.00"), "SPOTIFY", None),
    ]


def test_nequi_top_up_from_your_bank_is_internal():
    top_up = next(t for t in _statement().movements if t.description == "Recarga desde Bancolombia")
    assert InternalRules(["Ana Pérez Gómez"], "co").reason(top_up) == "own:bancolombia"


def test_nequi_statement_that_does_not_add_up_is_flagged():
    fp, fm = parsers.find("nequi", "extracto_cuenta202602.pdf")
    [b] = fp.parse(NEQUI_TEXT.replace("$-18,000.00 $14,601.70", "$-19,000.00 $14,601.70"), fm)
    assert not b.reconciled


def test_known_nequi_documents_are_skipped():
    for name in ("retencion_fuente_2025.pdf", "costos_totales2025.pdf"):
        assert parsers.find("nequi", name)[0].parse is None


def test_masked_recipient_with_your_initials_is_you():
    rules = InternalRules(["Ana Pérez Gómez"], "co")

    def reason(name):
        return rules.reason(Tx("transfer", "out", Decimal(1), datetime(2026, 2, 1, tzinfo=BOGOTA), counterparty=name))

    assert reason("ANA*** PER*** GOM***") == "self"
    assert reason("ANA*** PER***") is None            # two words can't tell Ana Pérez Gómez from Ana Pérez Ruiz
    assert reason("ANA*** PER*** RUI***") is None


def _row(msgid, seq, template, direction, amount, day, counterparty, kind="transfer", entity="nequi",
         reason=None):
    rules = InternalRules(["Ana Pérez Gómez"], "co")
    tx = Tx(kind, direction, Decimal(amount), datetime(2026, 2, day, 12, 0, tzinfo=BOGOTA),
            account_ref=entity, counterparty=counterparty, internal_reason=reason)
    return tx_row(msgid, seq, entity, template, tx, rules)


def test_email_pairs_with_the_line_that_names_the_same_merchant():
    person = _row("pdf", 1000, "nequi.cuenta.movement", "out", "18000", 26, "JUAN GIL")
    qr = _row("pdf", 1001, "nequi.cuenta.movement", "out", "18000", 25, "Restaurante", kind="purchase")
    emailed = _row("e1", 0, "nequi.bre_b_out", "out", "18000", 25, "Restaurante La Esquina")
    emailed["occurred_at"] = "2026-02-25T13:10:00-05:00"
    rows = [person, qr, emailed]

    _supersede(rows, [Coverage("nequi", "nequi", "2026-02-01", "2026-02-28", "extracto_cuenta202602.pdf")])
    assert emailed["duplicate_of"] == "pdf:1001"
    # The statement row takes the email's full name and time, and keeps its own, more precise kind.
    assert (qr["counterparty"], qr["occurred_at"], qr["kind"]) == (
        "Restaurante La Esquina", "2026-02-25T13:10:00-05:00", "purchase")
    assert person["counterparty"] == "JUAN GIL"


def test_unnamed_inflow_funded_from_your_other_account_is_internal():
    sent = _row("e1", 0, "lulo.bre_b_out", "out", "1900000", 26, "Ana Pérez Gómez", entity="lulo")
    landed = _row("pdf", 1000, "nequi.cuenta.movement", "in", "1900000", 27, None)
    stranger = _row("pdf", 1001, "nequi.cuenta.movement", "in", "50000", 27, None)
    assert sent["internal_reason"] == "self"

    assert _own_unnamed_inflows([sent, landed, stranger]) == 1
    assert (landed["internal"], landed["internal_reason"]) == (1, "self")
    assert stranger["internal"] == 0


def _flow(key, entity, direction, amount, day, reason=None, kind="transfer", month=2):
    return {"key": key, "gm_msgid": key, "entity": entity, "direction": direction, "amount_minor": amount * 100,
            "fee_minor": 0, "kind": kind, "occurred_on": f"2026-{month:02d}-{day:02d}",
            "occurred_at": f"2026-{month:02d}-{day:02d}T10:00:00-05:00", "duplicate_of": None,
            "internal": 1 if reason else 0, "internal_reason": reason, "category": None, "category_source": None,
            "description": None}


def test_withdrawn_rent_is_the_expense_and_statement_months_need_no_estimate():
    wallet = Account("nequi", "nequi", "Nequi", "savings", refs=("nequi",), untracked_outflows=True)
    rows = [
        _flow("rent-out", "lulo", "out", 1900000, 27, "self"), _flow("rent-in", "nequi", "in", 1900000, 27, "self"),
        _flow("atm", "nequi", "out", 1900000, 28, kind="cash_withdrawal"),
        _flow("top-up", "nequi", "in", 300000, 3, "self"),
        _flow("mar-in", "nequi", "in", 200000, 2, "self", month=3),
    ]
    rent = untracked.CashExpense("Arriendo", "Vivienda", 180000000, 210000000, via="nequi")
    feb = [Coverage("nequi", "nequi", "2026-02-01", "2026-02-28", "extracto_cuenta202602.pdf")]
    extra = untracked.apply(rows, [wallet], [rent], today=date(2026, 4, 2), coverage=feb)
    by_key = {r["key"]: r for r in rows}
    assert (by_key["atm"]["category"], by_key["atm"]["category_source"]) == ("Vivienda", "cash_expense")
    assert by_key["rent-out"]["internal"] == 1                    # it only funded the withdrawal: no double count
    # February is covered by the statement; March still gets its estimate.
    [est] = extra
    assert (est["occurred_on"], est["amount_minor"]) == ("2026-03-31", 20000000)


def test_rent_sent_on_from_the_wallet_is_counted_once():
    rows = [
        _flow("rent-out", "lulo", "out", 1900000, 26, "self"), _flow("rent-in", "nequi", "in", 1900000, 26, "self"),
        _flow("landlord", "nequi", "out", 1920000, 27),                 # a little more than what came in
        _flow("rent-out-2", "lulo", "out", 1900000, 5, "self", month=3),
        _flow("rent-in-2", "nequi", "in", 1900000, 5, "self", month=3),
        _flow("family", "nequi", "out", 1900000, 6, month=3),
    ]
    rows[5].update(category="Familia", category_source="user")          # you said who this is: left alone
    rent = untracked.CashExpense("Arriendo", "Vivienda", 180000000, 210000000, via="nequi")
    untracked.apply_cash_expenses(rows, [rent], {"nequi": "nequi"})
    by_key = {r["key"]: r for r in rows}
    assert by_key["landlord"]["category"] == "Vivienda"
    assert by_key["rent-out"]["internal"] == 1
    assert (by_key["family"]["category"], by_key["family"]["category_source"]) == ("Familia", "user")
    assert by_key["rent-out-2"]["internal"] == 1                     # still not counted twice


def test_name_rules_match_masked_recipients():
    from kipu.categories import Rule

    def matches(pattern, counterparty):
        row = {"kind": "transfer", "direction": "out", "counterparty": counterparty}
        return Rule(pattern, "Familia", source="user").matches(row, "")

    assert matches("ANA PEREZ", "ANA*** PER*** GOM***")
    assert matches("ANA GOMEZ", "ANA*** PER*** GOM***")             # words in order, gaps allowed
    assert not matches("PEREZ ANA", "ANA*** PER*** GOM***")
    assert not matches("ANA", "ANA*** PER*** GOM***")               # one word is too loose
    assert not matches("ANA RUIZ", "ANA*** PER*** GOM***")
    assert not matches("PEDRO GOMEZ", "PAB*** PED*** GOM***")       # the first name must match the first word
