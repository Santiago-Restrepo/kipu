"""PSE (ACH Colombia): serviciopse@achcolombia.com.co.

PSE confirms the payment but not which bank paid it, and the paying bank
usually sends its own email too. The engine marks these as duplicates when a
bank email for the same CUS (or same amount and day) exists.
"""

from kipu.parsing.templates import AMOUNT, ignore, rx

E = "pse"

ignore(E, "rejected", "rejected", subject=r"Transacción Rechazada")

rx(E, "approved", kind="payment", direction="out", account=None,
   subject=r"Transacción Aprobada",
   body=rf"Valor: {AMOUNT} Empresa: (?P<counterparty>.+?) Descripción: (?P<description>.+?) "
        r"Fecha de la transacción: (?P<date>\S+) CUS: (?P<ref>\d+)")
