"""Bancolombia: alertasynotificaciones@*. Every subject is "Alertas y Notificaciones",
so templates match on the body sentence instead.
"""

from kipu.parsing.templates import AMOUNT, ignore, rx

E = "bancolombia"
DATE = r"(?P<date>\d{1,4}/\d{1,2}/\d{2,4})"
TIME = r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?)"

ignore(E, "statement", "statement", subject=r"extracto|Reporte Anual")
ignore(E, "card_declined", "rejected", body=r"no fue exitosa")
ignore(E, "bill_rejected", "rejected", body=r"Rechazo Factura Programada")
ignore(E, "bill_reminder", "reminder", body=r"está lista para que la pagues|se vence el .* disponible para el pago")
ignore(E, "bill_scheduled", "informational", body=r"Programaste la factura")
ignore(E, "security", "security", body=r"Clave Dinamica|Te identificaste con tu clave")

rx(E, "credit_card_purchase", kind="purchase", direction="out", account="credit:{card}",
   body=rf"Compraste {AMOUNT} en (?P<counterparty>.+?) con tu T\.Cred \*(?P<card>\d+), el {DATE} a las {TIME}")

rx(E, "credit_card_purchase_online", kind="purchase", direction="out", account="credit:{card}",
   body=rf"Compraste {AMOUNT} en (?P<counterparty>.+?), el (?P<date>(?P<time>\S+ a las \S+))\. "
        r"Esta compra esta asociada a T\.Cred \*(?P<card>\d+)")

rx(E, "debit_card_purchase", kind="purchase", direction="out", account="debit:{card}",
   body=rf"Compraste {AMOUNT} en (?P<counterparty>.+?) con tu T\.Deb \*(?P<card>\d+), el {DATE} a las {TIME}")

rx(E, "credit_card_payment_received", kind="card_payment", direction="in", account="credit:{card}",
   internal="debt payment",
   body=rf"Recibimos pago por {AMOUNT} a tu tarjeta de credito \*+(?P<card>\d+) desde (?P<counterparty>.+?), "
        rf"el {DATE} {TIME}")

rx(E, "bill_payment_credit_card", kind="payment", direction="out", account="credit:{card}",
   body=rf"pago Factura Programada (?P<counterparty>.+?) Ref\.? (?P<ref>\d+) por {AMOUNT} desde TC\*(?P<card>\d+)\. "
        rf"{DATE}")

rx(E, "transfer_in", kind="transfer", direction="in",
   body=rf"Recibiste una transferencia por {AMOUNT} de (?P<counterparty>.+?) en tu cuenta \*+(?P<account>\d+), "
        rf"el {DATE} a las {TIME}")

rx(E, "bre_b_in", kind="transfer", direction="in",
   body=rf"recibiste una transferencia de (?P<counterparty>.+?) por {AMOUNT} en tu cuenta \*(?P<account>\d+) "
        rf"conectada a la llave (?P<key>\S+) el {DATE} a las {TIME}")

rx(E, "bre_b_out", kind="transfer", direction="out",
   body=rf"transferiste {AMOUNT} a la llave (?P<key>\S+) desde tu cuenta \*(?P<account>\d+) a (?P<counterparty>.+?) "
        rf"el {DATE} a las {TIME}")

rx(E, "qr_payment", kind="purchase", direction="out", counterparty="QR {key}",
   body=rf"pagaste {AMOUNT} por codigo QR desde tu cuenta \*(?P<account>\d+) a la llave (?P<key>\S+) "
        rf"el {DATE} a las {TIME}")

rx(E, "qr_transfer", kind="transfer", direction="out", counterparty="cuenta {dest}",
   body=rf"Transferiste {AMOUNT} por QR desde tu cuenta \*?(?P<account>\d+) a la cuenta \*?(?P<dest>\d+), "
        rf"el {DATE} {TIME}")

rx(E, "transfer_out", kind="transfer", direction="out", counterparty="cuenta {dest}",
   body=rf"Transferiste {AMOUNT} desde tu cuenta \*(?P<account>\d+) a la cuenta \*(?P<dest>\d+) "
        rf"el {DATE} a las {TIME}")

rx(E, "button_payment", kind="payment", direction="out",
   body=rf"Transferiste {AMOUNT} por Boton Bancolombia a (?P<counterparty>.+?) desde producto \*(?P<account>\d+)\. "
        rf"{DATE} {TIME}")

rx(E, "payment", kind="payment", direction="out",
   body=rf"Pagaste {AMOUNT} a (?P<counterparty>.+?) desde tu producto \*?(?P<account>\d+) el {DATE} {TIME}")

rx(E, "payroll", kind="payroll", direction="in", account="savings",
   body=rf"Recibiste un pago de Nomina de (?P<counterparty>.+?) por {AMOUNT} en tu cuenta de Ahorros "
        rf"el {DATE} a las {TIME}")

rx(E, "payment_received", kind="transfer", direction="in", account="savings",
   body=rf"Recibiste un pago por {AMOUNT} de (?P<counterparty>.+?) a tu cuenta \w+,")

rx(E, "atm_withdrawal", kind="cash_withdrawal", direction="out", account="debit:{card}",
   body=rf"Retiraste {AMOUNT} en (?P<counterparty>.+?) de tu T\.Deb \*+(?P<card>\d+) el {DATE} a las {TIME}")

rx(E, "fic_withdrawal", kind="investment", direction="out", account="fic:{account}",
   counterparty="{fund}", internal="own investment",
   body=rf"Retiraste {AMOUNT} de tu cuenta de inversión \*(?P<account>\d+) ?del fondo de inversión colectiva "
        rf"(?P<fund>\w+) el {DATE} a las {TIME}")
