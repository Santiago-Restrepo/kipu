"""Lulo X: movements inside the broker. Money in/out is captured on the Lulo side."""

from kipu.parsing.templates import ignore

ignore("lulox", "all", "inside broker", subject=r".")
