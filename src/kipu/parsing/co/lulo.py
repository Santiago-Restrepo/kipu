"""Lulo Bank: notificaciones@lulobank.com. One template per subject."""

from kipu.parsing.templates import AMOUNT, FEE, ignore, rx

E = "lulo"
SEP = r"\W*"  # Lulo separates labels from values with bullets: "Origen cuenta • 1234"

# Rejections and failures first: their subjects overlap with the successful ones.
ignore(E, "bre_b_rejected", "rejected", subject=r"Bre-B rechazado")
ignore(E, "purchase_rejected", "rejected", subject=r"Compra rechazada")
ignore(E, "pse_failed", "rejected", subject=r"Pago PSE fallido")

rx(E, "bre_b_out", kind="transfer", direction="out",
   subject=r"Envío con Bre-B exitoso",
   body=rf"transferencia a (?P<counterparty>.+?) por {AMOUNT} Origen cuenta{SEP}(?P<account>\d+)"
        rf".*?Llave{SEP}(?P<key>\S+).*?ID\. transacción{SEP}(?P<ref>\d+)")

rx(E, "bre_b_in", kind="transfer", direction="in",
   subject=r"Recibiste plata por Bre-B",
   body=rf"Recibiste {AMOUNT} de (?P<counterparty>.+?) Origen cuenta.*?Destino \w+{SEP}(?P<account>\d+)"
        rf".*?ID\. transacción{SEP}(?P<ref>\d+)")

rx(E, "transfer_in_from_app", kind="transfer", direction="in",
   subject=r"^Recibiste plata$",
   body=rf"Recibiste {AMOUNT} en tu cuenta desde (?P<counterparty>.+?)\. .*?Destino cuenta{SEP}(?P<account>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)")

rx(E, "transfer_in", kind="transfer", direction="in",
   subject=r"^Recibiste dinero",
   body=rf"Recibiste de (?P<counterparty>.+?) {AMOUNT} Origen .*?Destino cuenta{SEP}(?P<account>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)")

rx(E, "transfer_out", kind="transfer", direction="out",
   subject=r"^Envío exitoso",
   body=rf"Envío exitoso a (?P<counterparty>.+?) por {AMOUNT} Origen cuenta{SEP}(?P<account>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)")

rx(E, "purchase", kind="purchase", direction="out", account="debit:{card}",
   subject=r"^Compra realizada",
   body=rf"compra en (?P<counterparty>.+?) por {AMOUNT} Origen tarjeta débito{SEP}(?P<card>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)")

# Buying into Lulo X from the Lulo account is money moving to your own broker.
rx(E, "lulox_purchase", kind="investment", direction="out",
   subject=r"^Compra realizada",
   body=rf"Hiciste una compra en (?P<counterparty>LuloX) por {AMOUNT} Origen Lulo cuenta{SEP}(?P<account>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)")

rx(E, "recurring_purchase", kind="purchase", direction="out", account="debit:{card}",
   subject=r"Compra recurrente",
   body=rf"por {AMOUNT} con tu tarjeta{SEP}(?P<card>\d+) en (?P<counterparty>.+?) Fecha")

rx(E, "pse_payment", kind="payment", direction="out",
   subject=r"Pago PSE exitoso",
   body=rf"pago a (?P<counterparty>.+?) por {AMOUNT} El cobro se hizo a tu cuenta{SEP}(?P<account>\d+)"
        rf".*?CUS (?P<ref>\d+)")

rx(E, "cash_withdrawal", kind="cash_withdrawal", direction="out",
   subject=r"Sacaste plata",
   body=rf"retiro .*?en (?:un )?(?P<counterparty>cajero .+?) por {AMOUNT} Desde la cuenta{SEP}(?P<account>\d+)"
        rf".*?No\. comprobante (?P<ref>\d+)(?:.*?Costo de la operación {FEE})?")

rx(E, "loan_payment", kind="loan_payment", direction="in", account="credit:{account}",
   internal="debt payment",
   subject=r"^Pago hecho",
   body=rf"pago de tu crédito No\. \d+ por {AMOUNT} Origen{SEP}(?P<counterparty>.+?) Destino Crédito{SEP}"
        rf"(?P<account>\d+).*?CUS (?P<ref>\d+)")

# Older wording (2025): paid from the Lulo account itself, no CUS, and no other email
# records the money leaving the account, so this one is the outflow.
rx(E, "loan_payment_v1", kind="loan_payment", direction="out", account="{source}",
   internal="debt payment", counterparty="Lulo crédito {account}",
   subject=r"^Pago hecho",
   body=rf"pagaste tu crédito No\. \d*(?P<account>\d{{4}}) por {AMOUNT} Origen Cuenta{SEP}(?P<source>\d+)")

ignore(E, "security_code", "security", subject=r"Verificación de seguridad")
ignore(E, "loan_reminder", "reminder", subject=r"fecha de pago ya está cerca")
ignore(E, "statement", "statement", subject=r"^Extracto de tu")
ignore(E, "informational", "informational",
       subject=r"Paz y salvo|Wallet|certificado|cobros de tus productos|Lulo Pro|Te preaprobamos")
