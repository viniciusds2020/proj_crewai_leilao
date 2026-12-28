from datetime import date


def alertas(precificacao, campos=None, aprovado=False):
    campos = campos or {}
    result = []
    if campos.get("ocupado") == "sim":
        result.append("OCUPADO")
    if campos.get("debitos_responsavel") == "comprador":
        result.append("DÉBITOS DO COMPRADOR")
    if not aprovado:
        result.append("EDITAL NÃO LIDO / NÃO APROVADO")
    if campos.get("ocupado") is None:
        result.append("OCUPAÇÃO NÃO CONFIRMADA")
    if campos.get("debitos_responsavel") is None:
        result.append("DÉBITOS NÃO CONFIRMADOS")
    try:
        prazo = date.fromisoformat(campos.get("data_leilao") or "")
        if 0 <= (prazo - date.today()).days < 7:
            result.append("PRAZO < 7 DIAS")
    except ValueError:
        pass
    if precificacao.get("desconto_liquido") is not None and precificacao["desconto_liquido"] < 0:
        result.append("DESCONTO LÍQUIDO NEGATIVO")
    return result
