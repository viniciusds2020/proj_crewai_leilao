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
        if "editalunico" in v:
            return "leilão SFI - edital único"
        if v.startswith("2"):
            return "2º leilão SFI"
        if v.startswith("1"):
            return "1º leilão SFI"
        return "leilão SFI"
    if "licitacao" in v:
        return "licitação aberta"
    if "direta" in v:
        return "venda direta online"
    if "online" in v:
        return "venda online"
    return "não classificada"


def desconto(preco, avaliacao):
    return float(1 - preco / avaliacao) if preco is not None and avaliacao and avaliacao > 0 else None


def tipo_area_detalhada(descricao):
    """Campos textuais da Caixa usam ponto decimal, não o formato dos preços."""
    tipo = descricao.split(",", 1)[0].strip() if descricao else ""
    areas = {}
    for medida, rotulo in re.findall(
        r"(\d+(?:[.,]\d+)?)\s+de\s+área\s+(privativa|total|do terreno)",
        descricao,
        flags=re.IGNORECASE,
    ):
        valor = Decimal(medida.replace(",", "."))
        if valor > 0:
            areas[rotulo.lower()] = valor
    prioridade = (
        ("do terreno", "privativa", "total")
        if chave(tipo) == "terreno"
        else ("privativa", "total", "do terreno")
    )
    base = next((k for k in prioridade if k in areas), None)
    return (
        tipo,
        areas.get(base),
        {"do terreno": "terreno", "privativa": "privativa", "total": "total"}.get(base),
    )


def tipo_area_descricao(descricao):
    tipo, area, _ = tipo_area_detalhada(descricao)
    return tipo, area


def financiamento_caixa(valor):
    return {"sim": True, "nao": False}.get(chave(valor))
