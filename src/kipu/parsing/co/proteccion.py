"""Protección: monthly FPV and quarterly Cesantías statements (PDF, Phase 2)."""

from kipu.parsing.templates import ignore

ignore("proteccion", "statement", "statement", subject=r"Extracto")
