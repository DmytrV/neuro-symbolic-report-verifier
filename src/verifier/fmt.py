"""Форматування сум по-українськи: 146 261,00 (пробіл між тисячами, кома перед копійками)."""
from __future__ import annotations


def money(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")
