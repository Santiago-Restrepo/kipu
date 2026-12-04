"""Nu Colombia: nu@nu.com.co.

Nu emails only a few movement types (PSE payments, ACH transfers, CDTs).
Debit purchases and Bre-B sends come only in the monthly PDF statement (Phase 2).
"""

import re

from kipu.parsing.templates import AMOUNT, FEE, Msg, TemplateMismatch, Tx, custom, ignore, rx
from kipu.parsing.values import parse_amount, resolve_datetime

E = "nu"

rx(E, "payment", kind="payment", direction="out", account="nu",
   subject=r"^Pagaste en .+ con Cuenta Nu",
   body=rf"Pagaste en: (?P<counterparty>.+?) La cantidad de: {AMOUNT}(?: Más el impuesto del 4xmil de: {FEE})?")

rx(E, "ach_transfer_out", kind="transfer", direction="out", account="nu",
   subject=r"dinero ya va en camino",
   body=rf"Monto {AMOUNT} Banco (?P<counterparty>.+?) Número de cuenta")

rx(E, "cdt_open", kind="investment", direction="out", account="nu", counterparty="CDT Nu",
   internal="own investment",
   subject=r"Invertiste en un CDT Nu",
   body=rf"tus {AMOUNT} estarán creciendo")


@custom(E, "cdt_matured", subject=r"dinero de tu CDT Nu")
def cdt_matured(msg: Msg, _: dict) -> list[Tx]:
    invested = re.search(r"Invertiste en CDT Nu (\$[\d.,]+)", msg.text)
    net_yield = re.search(r"rendimiento neto fue de (\$[\d.,]+)", msg.text)
    if not (invested and net_yield):
        raise TemplateMismatch("nu.cdt_matured: amounts not found")
    when = resolve_datetime("", msg.sent_at)
    principal = parse_amount(invested[1])
    return [
        Tx("investment", "in", principal, when, account_ref="nu", counterparty="CDT Nu",
           internal_reason="own investment"),
        Tx("interest", "in", parse_amount(net_yield[1]), when, account_ref="nu", counterparty="CDT Nu",
           description="Rendimiento neto CDT (después de retención)"),
    ]


ignore(E, "statement", "statement", subject=r"extracto de tu Cuenta Nu")
ignore(E, "informational", "informational",
       subject=r"novedades|beneficios|bienvenida|conocerte|alianza|Nu Plus|certificado|reporte anual|"
               r"sesión|Código de acceso|tarjeta Nu a|información importante|Descubre|Te damos")
