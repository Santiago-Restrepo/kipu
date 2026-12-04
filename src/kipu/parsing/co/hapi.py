"""Hapi: no-reply@hapi.trade. Positions and cash come from the Hapi connector in
Claude; the money going into Hapi is already captured on the bank side.
"""

from kipu.parsing.templates import ignore

ignore("hapi", "all", "broker: read via Hapi connector", subject=r".")
