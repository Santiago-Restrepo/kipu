"""Phase 3: Nu statement movements, statements superseding emails, categories, receivables, reimbursements."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from kipu import categories, networth, queries, store
from kipu.accounts import Account
from kipu.categories import Rule, categorize
from kipu.ledger import _supersede
from kipu.parsing.engine import InternalRules, tx_row
from kipu.parsing.templates import Tx
from kipu.parsing.values import BOGOTA
from kipu.statements import parsers
from kipu.statements.engine import Coverage

NU_TEXT = """Nu Placa Número de Cuenta Período
ABC123 11111111 01 - 30 NOV 2026
Tu dinero al inicio del mes $1.000.000,00
Movimientos
03 nov Recibiste de Ana Perez +$200.000,00
05 nov Enviaste a Marta Ruiz -$100.000,00
Impuesto del 4x1000 -$400,00
12 nov Compra en Tienda Uno con tarjeta débito -$50.000,00
20 nov Abriste un CDT -$500.000,00
Rendimiento total de tu cuenta +$1.234,50
Tu dinero a final del mes $550.834,50"""


def test_nu_movements_reconcile():
    fp, fm = parsers.find("nu", "CuentaNu_ABC123_2026-11.pdf")
    [b] = fp.parse(NU_TEXT, fm)
    assert b.reconciled and b.detail["reconciled"]
    assert (b.period_start, b.period_end, b.movements_account) == (date(2026, 11, 1), date(2026, 11, 30), "nu")
    kinds = [(t.kind, t.direction, t.amount, t.counterparty) for t in b.movements]
    assert kinds == [
        ("transfer", "in", Decimal("200000.00"), "Ana Perez"),
        ("transfer", "out", Decimal("100000.00"), "Marta Ruiz"),
        ("purchase", "out", Decimal("50000.00"), "Tienda Uno"),
        ("investment", "out", Decimal("500000.00"), "CDT Nu"),
        ("interest", "in", Decimal("1234.50"), "Nu"),
    ]
    assert b.movements[1].fee == Decimal("400.00")            # the 4x1000 belongs to the line above
    assert b.movements[3].internal_reason == "own investment"


def test_nu_movements_that_dont_add_up_are_flagged():
    fp, fm = parsers.find("nu", "CuentaNu_ABC123_2026-11.pdf")
    [b] = fp.parse(NU_TEXT.replace("+$200.000,00", "+$210.000,00"), fm)
    assert not b.reconciled


def _row(msgid, seq, template, direction, amount, day, kind="transfer", counterparty="X", rules=None):
    tx = Tx(kind, direction, Decimal(amount), datetime(2026, 11, day, 9, 30, tzinfo=BOGOTA),
            account_ref="nu", counterparty=counterparty)
    return tx_row(msgid, seq, "nu", template, tx, rules or InternalRules([], "co"))


def test_statement_supersedes_emails_in_its_period():
    statement = _row("pdf", 1000, "nu_cuenta.movement", "out", "100000", 5)
    statement["occurred_at"] = "2026-11-05T12:00:00-05:00"
    emailed = _row("e1", 0, "nu.ach_transfer_out", "out", "100000", 6, kind="payment")
    orphan = _row("e2", 0, "nu.cdt_matured", "in", "7000", 9)
    outside = _row("e3", 0, "nu.ach_transfer_out", "out", "100000", 5)
    outside["occurred_on"] = "2026-12-02"
    rows = [statement, emailed, orphan, outside]

    n = _supersede(rows, [Coverage("nu", "nu", "2026-11-01", "2026-11-30", "CuentaNu_ABC123_2026-11.pdf")])
    assert n == 2
    assert emailed["duplicate_of"] == "pdf:1000"
    assert orphan["duplicate_of"] == "statement:CuentaNu_ABC123_2026-11.pdf"
    assert outside["duplicate_of"] is None
    # The statement row keeps the email's precise time and kind.
    assert statement["occurred_at"] == "2026-11-06T09:30:00-05:00" and statement["kind"] == "payment"


def _cat_row(counterparty, direction="out", kind="purchase", internal=0):
    return {"counterparty": counterparty, "direction": direction, "kind": kind, "internal": internal,
            "duplicate_of": None}


def test_categorize_precedence_and_guards():
    rules = [Rule("EURO MURANO", "Restaurantes y cafés", source="user"), Rule("EURO", "Mercado", source="claude"),
             Rule("D1", "Mercado"), Rule("RAPPI", "Domicilios"),
             Rule("MARIA", "Reembolsos", direction="in", source="user")]
    rows = [
        _cat_row("Euro Murano"),                       # longest user pattern wins
        _cat_row("EURO SUPERMERCADOS"),
        _cat_row("TIENDAS D1 SAS"),                    # short pattern as a whole word
        _cat_row("D10 STORE"),                         # ...not inside another word
        _cat_row("Rappi Pedro", kind="transfer"),      # defaults never categorize transfers to people
        _cat_row("María Pérez", direction="in", kind="transfer"),
        _cat_row("María Pérez", direction="out", kind="transfer"),
        _cat_row("Nu", internal=1),
    ]
    categorize(rows, rules)
    assert [r["category"] for r in rows] == [
        "Restaurantes y cafés", "Mercado", "Mercado", None, None, "Reembolsos", None, categories.INTERNAL,
    ]


def test_rules_are_validated_and_upserted(tmp_path):
    db = store.connect(tmp_path / "k.db")
    with pytest.raises(categories.CategoryError):
        categories.add_rule(db, "FOO", "No existe")
    categories.add_rule(db, "FOO", "Mercado")
    categories.add_rule(db, "FOO", "Hogar")                  # same pattern/direction/kind: replaced
    assert [(r.pattern, r.category) for r in categories.user_rules(db)] == [("FOO", "Hogar")]


def test_receivable_transfers_are_internal_and_move_the_balance(tmp_path):
    loan = Account("prestamo-ana", "personal", "Préstamo a Ana", "receivable",
                   counterparty=("ANA PEREZ",), flows="both", max_age_days=365)
    only_in = Account("prestamo-marta", "personal", "Préstamo a Marta", "receivable",
                      counterparty=("MARTA RUIZ",), flows="in", max_age_days=365)
    rules = InternalRules(["Pedro Ramirez Diaz"], "co", [loan, only_in])

    def reason(kind, direction, cp):
        return rules.reason(Tx(kind, direction, Decimal(1), datetime(2026, 11, 1, tzinfo=BOGOTA), counterparty=cp))

    assert reason("transfer", "out", "Ana Pérez Gómez") == "loan:prestamo-ana"
    assert reason("transfer", "in", "ANA PEREZ") == "loan:prestamo-ana"
    assert reason("purchase", "out", "ANA PEREZ") is None           # only transfers
    assert reason("transfer", "in", "Marta Ruiz") == "loan:prestamo-marta"
    assert reason("transfer", "out", "Marta Ruiz") is None          # flows = "in": sending money is spending

    db = store.connect(tmp_path / "k.db")
    networth.record(db, loan, Decimal("1000000"), as_of=datetime(2026, 11, 1, tzinfo=BOGOTA))
    for i, (direction, amount) in enumerate([("in", 300000), ("out", 50000)]):
        db.execute("INSERT INTO raw_messages (gm_msgid, from_addr, subject, size, raw, fetched_at) "
                   "VALUES (?, 'x@y', 's', 1, x'00', 'now')", (f"r{i}",))
        db.execute(
            """INSERT INTO transactions (gm_msgid, entity, template, occurred_at, occurred_on, direction,
                                         amount_minor, fee_minor, kind, internal, internal_reason)
               VALUES (?, 'nequi', 't', '2026-11-10T10:00:00-05:00', '2026-11-10', ?, ?, 0, 'transfer', 1,
                       'loan:prestamo-ana')""",
            (f"r{i}", direction, amount * 100),
        )
    p = networth.position(db, loan, now=datetime(2026, 11, 20, tzinfo=BOGOTA))
    assert (p.balance, p.flow_count, p.status) == (Decimal("750000"), 2, "estimated")


def test_reimbursements_net_out_of_spending(tmp_path):
    db = store.connect(tmp_path / "k.db")
    rows = [("out", 100000, "Restaurantes y cafés"), ("in", 40000, "Reembolsos"), ("in", 500000, "Salario")]
    for i, (direction, amount, category) in enumerate(rows):
        db.execute("INSERT INTO raw_messages (gm_msgid, from_addr, subject, size, raw, fetched_at) "
                   "VALUES (?, 'x@y', 's', 1, x'00', 'now')", (str(i),))
        db.execute(
            """INSERT INTO transactions (gm_msgid, entity, template, occurred_at, occurred_on, direction,
                                         amount_minor, fee_minor, kind, category)
               VALUES (?, 'nu', 't', '2026-11-10T10:00:00-05:00', '2026-11-10', ?, ?, 0, 'transfer', ?)""",
            (str(i), direction, amount * 100, category),
        )
    s = queries.summary(db, start="2026-11-01", end="2026-11-30", group_by="category")
    assert (s["total"], s["reimbursed"], s["net_of_reimbursements"]) == (100000, 40000, 60000)
    assert queries.cashflow(db, start="2026-11-01", end="2026-11-30") == [
        {"month": "2026-11", "in": 500000.0, "out": 60000.0, "reimbursed": 40000.0, "net": 440000.0}
    ]


def _flow(key, entity, direction, amount, day, reason=None, month=11):
    return {"key": key, "gm_msgid": key, "entity": entity, "direction": direction, "amount_minor": amount * 100,
            "fee_minor": 0, "occurred_on": f"2026-{month:02d}-{day:02d}",
            "occurred_at": f"2026-{month:02d}-{day:02d}T10:00:00-05:00", "duplicate_of": None,
            "internal": 1 if reason else 0, "internal_reason": reason, "category": None, "category_source": None,
            "description": None}


def test_cash_rent_and_untracked_wallet():
    from kipu import untracked

    wallet = Account("nequi", "nequi", "Nequi", "savings", refs=("nequi",), untracked_outflows=True)
    rows = [
        _flow("rent-out", "lulo", "out", 1900000, 26, "self"), _flow("rent-in", "nequi", "in", 1900000, 26, "self"),
        _flow("save-out", "lulo", "out", 2000000, 1, "self"), _flow("save-in", "nu", "in", 2000000, 1, "self"),
        _flow("top-up", "nequi", "in", 300000, 3, "self"), _flow("qr-seen", "nequi", "out", 50000, 4),
        _flow("dec-in", "nequi", "in", 100000, 2, "self", month=12),
    ]
    rent = untracked.CashExpense("Arriendo", "Vivienda", 180000000, 210000000, via="nequi")
    extra = untracked.apply(rows, [wallet], [rent], today=date(2026, 12, 4))
    by_key = {r["key"]: r for r in rows}
    assert (by_key["rent-out"]["internal"], by_key["rent-out"]["category"]) == (0, "Vivienda")
    assert by_key["save-out"]["internal"] == 1                    # landed in Nu: a real move between accounts
    # November: 300k entered (rent excluded), 50k seen leaving → 250k spent unseen. December is still open.
    [est] = extra
    assert (est["occurred_on"], est["amount_minor"], est["category"]) == ("2026-11-30", 25000000, untracked.UNDETAILED)


def test_trip_claims_purchases_but_not_people_or_known_bills():
    trip = categories.Trip("Lisboa", "2026-06-11", "2026-06-21")
    rules = [Rule("EPM", "Servicios públicos"), Rule("UBER", "Transporte"), Rule("LAURA", "Pareja", source="user")]

    def row(cp, kind, day):
        return {**_cat_row(cp, kind=kind), "occurred_on": f"2026-06-{day:02d}"}

    rows = [row("DL *UberRides", "purchase", 15), row("Pexto Colombia", "payment", 14),
            row("EPM SERVICIOS P", "payment", 19), row("Laura Gil", "transfer", 19),
            row("UBER RIDES", "purchase", 25)]
    categorize(rows, rules, [trip])
    assert [(r["category"], r["trip"]) for r in rows] == [
        ("Viajes", "Lisboa"), ("Viajes", "Lisboa"), ("Servicios públicos", None), ("Pareja", None),
        ("Transporte", None),
    ]


def test_flights_bought_earlier_join_the_trip():
    trip = categories.Trip("Lisboa", "2026-06-11", "2026-06-21", items=frozenset({"m1:0"}))
    rows = [{**_cat_row("AVIANCA", kind="purchase"), "occurred_on": "2026-02-14", "key": "m1:0"},
            {**_cat_row("AVIANCA", kind="purchase"), "occurred_on": "2026-03-01", "key": "m2:0"}]
    categorize(rows, [Rule("AVIANCA", "Viajes")], [trip])
    assert [(r["category"], r["trip"]) for r in rows] == [("Viajes", "Lisboa"), ("Viajes", None)]
