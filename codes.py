"""
Stock codes:    MAT-YYMMDD-XXXX     e.g. ALU-260519-7A2F
Request codes:  REQ-YYMMDD-XXXX     e.g. REQ-260519-9B41
"""

import secrets
from datetime import datetime


def _suffix() -> str:
    return secrets.token_hex(2).upper()


def _date() -> str:
    return datetime.utcnow().strftime("%y%m%d")


def _material_prefix(material: str) -> str:
    clean = "".join(c for c in material if c.isalpha())
    return (clean[:3] or "MAT").upper()


def new_stock_code(material: str) -> str:
    return f"{_material_prefix(material)}-{_date()}-{_suffix()}"


def new_request_code() -> str:
    return f"REQ-{_date()}-{_suffix()}"
