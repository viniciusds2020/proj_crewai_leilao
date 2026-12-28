import re
import unicodedata
from decimal import Decimal, InvalidOperation


def chave(valor):
    return re.sub(
        r"[^a-z0-9]", "", unicodedata.normalize("NFKD", valor).encode("ascii", "ignore").decode().lower()
    )


def dinheiro(valor):
    try:
        s = str(valor).strip().replace("R$", "").strip().replace(".", "").replace(",", ".")
        n = Decimal(s)
        return n if n.is_finite() and n >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def modalidade(valor):
    v = chave(valor)
    if "leilao" in v:
        return "2º leilão SFI" if v.startswith("2") else "1º leilão SFI"
    if "licitacao" in v:
        return "licitação aberta"
    if "direta" in v:
        return "venda direta online"
    if "online" in v:
        return "venda online"
    return "não classificada"


def desconto(preco, avaliacao):
    return float(1 - preco / avaliacao) if preco is not None and avaliacao and avaliacao > 0 else None
