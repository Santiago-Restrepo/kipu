"""Statement parsers: closing balance and period end, per statement type.

Each parser is chosen by entity + attachment filename and returns the balances
the statement certifies. Refs follow '<entity>:<product>[:<last4>]' and are
mapped to accounts in accounts.toml.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from kipu.parsing.templates import Tx
from kipu.parsing.values import BOGOTA, MONTHS, normalize_name, parse_amount


class StatementMismatch(Exception):
    pass


@dataclass
class StatementBalance:
    account_ref: str
    period_end: date
    balance: Decimal
    currency: str = "COP"
    detail: dict = field(default_factory=dict)
    # Statements that list every movement also yield transactions. When the movements
    # reconcile (opening + movements == closing), the statement supersedes the emails
    # for the same account in [period_start, period_end].
    period_start: date | None = None
    movements_account: str | None = None     # account_ref the movements belong to
    movements: list[Tx] = field(default_factory=list)
    reconciled: bool = False

    @property
    def as_of(self) -> datetime:
        return datetime.combine(self.period_end, time(23, 59, 59), BOGOTA)


@dataclass
class StatementParser:
    entity: str
    name: str
    filename: re.Pattern
    parse: Callable[[str, re.Match], list[StatementBalance]] | None  # None: known, deliberately skipped
    reason: str | None = None


PARSERS: list[StatementParser] = []


def statement(entity: str, name: str, filename: str):
    def deco(fn):
        PARSERS.append(StatementParser(entity, name, re.compile(filename, re.I), fn))
        return fn
    return deco


def skip(entity: str, name: str, filename: str, reason: str) -> None:
    PARSERS.append(StatementParser(entity, name, re.compile(filename, re.I), None, reason))


def find(entity: str, filename: str) -> tuple[StatementParser, re.Match] | None:
    for p in PARSERS:
        if p.entity == entity and (m := p.filename.search(filename)):
            return p, m
    return None


def _search(pattern: str, text: str, what: str) -> re.Match:
    m = re.search(pattern, text, re.I | re.S)
    if not m:
        raise StatementMismatch(f"{what} not found")
    return m


def _month(name: str) -> int:
    month = MONTHS.get(name.lower().rstrip("."))
    if not month:
        raise StatementMismatch(f"unknown month {name!r}")
    return month


# --- Nu: CuentaNu_<placa>_YYYY-MM.pdf ---------------------------------------------------------

@statement("nu", "cuenta", r"^CuentaNu_.*_(\d{4})-(\d{2})\.pdf$")
def nu_cuenta(text: str, fm: re.Match) -> list[StatementBalance]:
    period = _search(r"(\d{1,2}) - (\d{1,2}) ([A-Za-z]{3,4}) (\d{4})", text, "period")
    year, month = int(period[4]), _month(period[3])
    start, end = date(year, month, int(period[1])), date(year, month, int(period[2]))
    final = _search(r"Tu dinero a final del mes\s+(\$[\d.,]+)", text, "closing balance")
    opening = _search(r"Tu dinero al inicio del mes\s+(\$[\d.,]+)", text, "opening balance")
    detail = {}
    # The two-column layout interleaves lines; the cajitas amount is the first one alone on its line.
    if m := re.search(r"Dinero en tus cajitas.*?^\s*(\$[\d.,]+)\s*$", text, re.S | re.M):
        detail["cajitas"] = float(parse_amount(m[1]))
    if m := re.search(r"Rendimiento total de tu cuenta\s+\+?(\$[\d.,]+)", text):
        detail["rendimientos_mes"] = float(parse_amount(m[1]))
    closing = parse_amount(final[1])
    movements = _nu_movements(text, year, end)
    net = sum((t.amount if t.direction == "in" else -t.amount - t.fee) for t in movements)
    reconciled = abs(parse_amount(opening[1]) + net - closing) < 1
    detail["reconciled"] = reconciled
    return [StatementBalance("nu:cuenta", end, closing, detail=detail, period_start=start,
                             movements_account="nu", movements=movements, reconciled=reconciled)]


_NU_LINE = re.compile(r"^(\d{2}) ([a-z]{3,4}) (.+?) ([+-])(\$[\d.,]+)$")
_NU_FEE = re.compile(r"^Impuesto del 4x1000 -(\$[\d.,]+)$")
_NU_YIELD = re.compile(r"^Rendimiento total de tu cuenta \+(\$[\d.,]+)$")


def _nu_movements(text: str, year: int, end: date) -> list[Tx]:
    """Movement lines; the 4x1000 line belongs to the movement right above it."""
    out: list[Tx] = []
    in_movements = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Movimientos"):
            in_movements = True
            continue
        if not in_movements:
            continue
        if (m := _NU_FEE.match(line)) and out:
            out[-1].fee += parse_amount(m[1])
        elif m := _NU_YIELD.match(line):
            out.append(Tx("interest", "in", parse_amount(m[1]), datetime.combine(end, time(23, 59), BOGOTA),
                          account_ref="nu", counterparty="Nu", description="Rendimientos del mes"))
            in_movements = False  # the yield line closes the movement list
        elif m := _NU_LINE.match(line):
            when = datetime.combine(date(year, _month(m[2]), int(m[1])), time(12, 0), BOGOTA)
            label, direction, amount = m[3], "in" if m[4] == "+" else "out", parse_amount(m[5])
            kind, counterparty = "transfer", label
            if cp := re.match(r"(?:Enviaste a|Recibiste de) (.+)", label):
                counterparty = cp[1]
            elif cp := re.match(r"Compra en (.+?)(?: con tarjeta débito)?$", label):
                kind, counterparty = "purchase", cp[1]
            elif "CDT" in label:
                kind, counterparty = "investment", "CDT Nu"
            out.append(Tx(kind, direction, amount, when, account_ref="nu", counterparty=counterparty,
                          description=label, internal_reason="own investment" if kind == "investment" else None))
    return out


# --- Protección -----------------------------------------------------------------------------

@statement("proteccion", "fpv", r"_PensionVoluntaria_\d{6}\.pdf$")
def proteccion_fpv(text: str, fm: re.Match) -> list[StatementBalance]:
    if m := re.search(r"Saldo a corte (\d{1,2}) de (\w+) (\d{4})\s+(\$\s?[\d.,]+)", text):
        end, balance = date(int(m[3]), _month(m[2]), int(m[1])), m[4]
    else:
        # Layout used until Sep 2026: "Período: Agosto 31 de 2026 a Septiembre 30 de 2026" + summary table.
        p = _search(r"Período: \w+ \d{1,2} de \d{4} a (\w+) (\d{1,2}) de (\d{4})", text, "period")
        b = _search(r"Saldo inicial Saldo final\s+\$\s?[\d.,]+\s+(\$\s?[\d.,]+)", text, "closing balance")
        end, balance = date(int(p[3]), _month(p[1]), int(p[2])), b[1]
    detail = {}
    if r := re.search(r"Rendimiento neto\s+\+?(\$\s?[\d.,]+)", text):
        detail["rendimiento_neto"] = float(parse_amount(r[1]))
    if a := re.search(r"Aportes\s+\+?(\$\s?[\d.,]+)", text):
        detail["aportes"] = float(parse_amount(a[1]))
    return [StatementBalance("proteccion:fpv", end, parse_amount(balance), detail=detail)]


@statement("proteccion", "cesantias", r"_PensionesCesantias_\d{6}\.pdf$")
def proteccion_cesantias(text: str, fm: re.Match) -> list[StatementBalance]:
    period = _search(r"comprendido entre:\s*\d{4}/\d{2}/\d{2} a (\d{4})/(\d{2})/(\d{2})", text, "period")
    row = _search(r"Saldo Inicial Aportes Retiro Valorización Saldo Final\s+((?:\$\s?-?[\d.,]+\s*){5})", text,
                  "summary row")
    amounts = re.findall(r"\$\s?(-?[\d.,]+)", row[1])
    end = date(int(period[1]), int(period[2]), int(period[3]))
    return [StatementBalance("proteccion:cesantias", end, parse_amount(amounts[4]),
                             detail={"valorizacion": float(parse_amount(amounts[3]))})]


# --- Nequi: extracto_cuentaYYYYMM.pdf, requested from the app ---------------------------------
#
# Lists every movement, including what Nequi never emails (QR payments, cash withdrawals,
# Nequi-to-Nequi). Lines read "DD/MM/YYYY <description> $<signed amount> $<balance>"; merchant
# names are cut at ~30 characters and Bre-B recipients may be masked ("ANA*** PER***").

@statement("nequi", "cuenta", r"^extracto_cuenta(\d{4})(\d{2})\.pdf$")
def nequi_cuenta(text: str, fm: re.Match) -> list[StatementBalance]:
    period = _search(r"período de: (\d{4})/(\d{2})/(\d{2}) a (\d{4})/(\d{2})/(\d{2})", text, "period")
    start = date(int(period[1]), int(period[2]), int(period[3]))
    end = date(int(period[4]), int(period[5]), int(period[6]))
    opening = parse_amount(_search(r"Saldo anterior (\$-?[\d.,]+)", text, "opening balance")[1])
    closing = parse_amount(_search(r"Saldo actual (\$-?[\d.,]+)", text, "closing balance")[1])
    movements = _nequi_movements(text)
    net = sum((t.amount if t.direction == "in" else -t.amount) for t in movements)
    reconciled = abs(opening + net - closing) < Decimal("0.01")
    detail = {"reconciled": reconciled}
    if m := re.search(r"Valor de intereses pagados (\$[\d.,]+)", text):
        detail["intereses_mes"] = float(parse_amount(m[1]))
    return [StatementBalance("nequi", end, closing, detail=detail, period_start=start,
                             movements_account="nequi", movements=movements, reconciled=reconciled)]


_NEQUI_LINE = re.compile(r"^(\d{2})/(\d{2})/(\d{4}) (.*?) ?(\$-?[\d.,]+) \$-?[\d.,]+$")
# (description pattern, kind, internal_reason); the counterparty is the first group, if any.
_NEQUI_KINDS = [
    (r"(?i)(Reversi[oó]n de .+|REVERSO .+|Dev .+)", "transfer", None),  # paired with what it undoes below
    (r"PAGO EN QR BRE-B:(.*)", "purchase", None),
    (r"COMPRA EN (.+)", "purchase", None),
    (r"Pago en (.+)", "purchase", None),
    (r"RETIRO EN CAJERO()", "cash_withdrawal", None),
    (r"(?i)GRAVAMEN AL MOVIMIENTO(?: financiero)?()", "payment", None),  # the 4x1000 tax
    (r"PAGO FACTURA (.+)", "payment", None),
    (r"Recarga (C[ií]vica)", "purchase", None),
    (r"Recarga Nequi (PSE)", "transfer", "self"),
    (r"Recarga desde (.+)", "transfer", None),   # from your bank: the bank's alias makes it internal
    (r"Pago de Intereses()", "interest", None),
    (r"RECIBI POR BRE-B DE:(.*)", "transfer", None),
    (r"ENVIO CON BRE-B A:(.*)", "transfer", None),
    (r"(?:Para|De) (.+)", "transfer", None),
    (r"(.+)", "transfer", None),  # a bare name: a Bre-B send to a key
]
_NEQUI_NAMES = {"Cívica": "Cívica - Metro de Medellín", "Civica": "Cívica - Metro de Medellín", "": None}
_NEQUI_REVERSAL = re.compile(r"(?i)^(?:Reversi[oó]n de (?:pago en |env[ií]o a )?|REVERSO |Dev )")


def _nequi_movements(text: str) -> list[Tx]:
    out: list[Tx] = []
    for line in text.splitlines():
        m = _NEQUI_LINE.match(line.strip())
        if not m:
            continue
        when = datetime.combine(date(int(m[3]), int(m[2]), int(m[1])), time(12, 0), BOGOTA)
        label, signed = m[4], parse_amount(m[5])
        for pattern, kind, internal in _NEQUI_KINDS:
            if k := re.fullmatch(pattern, label):
                name = k[1].strip()
                break
        counterparty = _NEQUI_NAMES.get(name, name)
        if kind == "interest":
            counterparty = "Nequi"
        elif kind == "payment" and not name:
            counterparty = "Gravamen 4x1000"
        elif kind == "cash_withdrawal":
            counterparty = "Cajero"
        out.append(Tx(kind, "in" if signed > 0 else "out", abs(signed), when, account_ref="nequi",
                      counterparty=counterparty, description=label, internal_reason=internal))
    # A reversal and the payment it undoes cancel out: neither is income or spending. Refunds
    # can come weeks later; then the name must agree. One with no match stays as money in.
    for rev in (t for t in out if _NEQUI_REVERSAL.match(t.description) and t.direction == "in"):
        target = normalize_name(_NEQUI_REVERSAL.sub("", rev.description))
        candidates = [t for t in out if t.direction == "out" and t.amount == rev.amount and t.internal_reason is None
                      and timedelta(0) <= rev.occurred_at - t.occurred_at <= timedelta(days=45)]
        named = [t for t in candidates if target and normalize_name(t.description).find(target) >= 0]
        nearby = [t for t in candidates if rev.occurred_at - t.occurred_at <= timedelta(days=3)]
        undone = (named or nearby or [None])[0]
        if undone:
            rev.internal_reason = undone.internal_reason = "reversed"
    return out


# --- Bancolombia: Extracto_<n>_YYYYMM_<PRODUCT>_<last4>.pdf ----------------------------------

@statement("bancolombia", "savings", r"^Extracto_\d+_\d{6}_CTA_AHORROS_(\d{4})\.pdf$")
def bancolombia_savings(text: str, fm: re.Match) -> list[StatementBalance]:
    end = _search(r"HASTA:\s*(\d{4})/(\d{2})/(\d{2})", text, "period end")
    bal = _search(r"SALDO ACTUAL\s+(\$\s?-?[\d.,]*\d)", text, "closing balance")
    return [StatementBalance(f"bancolombia:savings:{fm[1]}", date(int(end[1]), int(end[2]), int(end[3])),
                             parse_amount(bal[1]))]


@statement("bancolombia", "fiducuenta", r"^Extracto_\d+_\d{6}_FIDUCUENTA_(\d{4})\.pdf$")
def bancolombia_fiducuenta(text: str, fm: re.Match) -> list[StatementBalance]:
    end = _search(r"Hasta:\s*(\d{4})(\d{2})(\d{2})", text, "period end")
    row = _search(r"REND\. NETOS RETENCIÓN NUEVO SALDO.*?\n\s*([\d.,]+) ([\d.,]+) ([\d.,]+) ([\d.,]+)", text,
                  "closing balance")
    return [StatementBalance(f"bancolombia:fic:{fm[1]}", date(int(end[1]), int(end[2]), int(end[3])),
                             parse_amount(row[3]), detail={"rendimientos_mes": float(parse_amount(row[1]))})]


skip("bancolombia", "closed_products", r"_(TARJETA|CREDITO)_", "credit products (closed): not parsed yet")

# --- Known PDFs that carry no balance --------------------------------------------------------

skip("lulo", "loan", r"^loan_account-|paz_y_salvo", "Lulo crédito (closed): not parsed")

# Certificates, cost reports, terms and conditions: known documents without a balance.
_NOT_STATEMENTS = (r"certificad|reporte|costos|t[ée]rminos|condiciones|pol[ií]tica|reglamento|"
                   r"activos digitales|COMISIONES|^\d{4}_\d+\.pdf$|^retencion_fuente_|^costos_totales")
for _entity in ("lulo", "nu", "nequi", "lulox", "hapi", "pse", "proteccion", "bancolombia"):
    skip(_entity, "document", _NOT_STATEMENTS, "document without a balance")
