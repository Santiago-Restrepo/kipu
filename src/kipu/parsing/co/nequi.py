"""Nequi: notificaciones@nequi.com.co (Bre-B) and somos@nequi.com.co (bill payments).

Nequi emails carry no account number; the account is just "nequi".
"""

from kipu.parsing.templates import AMOUNT, ignore, rx

E = "nequi"
WHEN = r"el (?P<date>\d{1,2} de \w+ de \d{4}) a las? (?P<time>\d{1,2}:\d{2}\s*[ap]\W{0,3}m)"

rx(E, "bre_b_in", kind="transfer", direction="in", account="nequi",
   subject=r"Recibiste plata por Bre-B",
   body=rf"Recibiste {AMOUNT} de (?P<counterparty>.+?) {WHEN}")

rx(E, "bre_b_out", kind="transfer", direction="out", account="nequi",
   subject=r"Enviaste plata por Bre-B",
   body=rf"Enviaste de manera exitosa {AMOUNT} a la llave (?P<key>\S+) de (?P<counterparty>.+?) {WHEN}")

rx(E, "bill_payment", kind="payment", direction="out", account="nequi",
   subject=r"tu pago en .+ con Nequi fue exitoso",
   body=rf"Listo tu pago en (?P<counterparty>.+?) Pagaste con Nequi tu factura por {AMOUNT}\."
        r".*?Número de referente: (?P<ref>\d+).*?Fecha del pago: (?P<date>\S+)")

rx(E, "civica_top_up", kind="purchase", direction="out", account="nequi",
   counterparty="Cívica - Metro de Medellín",
   subject=r"recarga de tu Cívica",
   body=rf"recarga a tu Cívica por {AMOUNT}.*?Fecha del pago: (?P<date>\S+)")

ignore(E, "informational", "informational",
       subject=r"Tarjeta|certificado|acceso a tu Nequi|dispositivo se ha enlazado|remesa")

# somos@notificaciones.nequi.com.co: documents requested from the app (statements are read as PDFs).
ignore(E, "requested_document", "document requested from the app",
       subject=r"Solicitud de extracto|Te adjuntamos el reporte|tratamiento de tus datos")
