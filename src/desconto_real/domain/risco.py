"""Indicador explicável de sinais observados; não é probabilidade de perda."""


def avaliar_risco(precificacao, campos=None, citacoes=None, aprovado=False):
    campos = campos or {}
    citacoes = citacoes or {}

    def confirmado(campo, valores):
        c = citacoes.get(campo) or {}
        valor = campos.get(campo)
        return aprovado and c.get("pagina") and c.get("trecho") and valor in valores

    ocupacao = confirmado("ocupado", ("sim", "nao", "não"))
    debitos = confirmado("debitos_responsavel", ("comprador", "banco"))
    componentes = [
        {"fator": "Edital sem revisão aprovada", "pontos": 0 if aprovado else 25},
        {
            "fator": "Ocupação" if ocupacao else "Ocupação não confirmada",
            "pontos": (30 if campos["ocupado"] == "sim" else 0) if ocupacao else 20,
        },
        {
            "fator": "Responsabilidade por débitos" if debitos else "Débitos não confirmados",
            "pontos": (25 if campos["debitos_responsavel"] == "comprador" else 0) if debitos else 20,
        },
        {
            "fator": "Desconto líquido negativo ou indisponível",
            "pontos": 20
            if precificacao.get("desconto_liquido") is None or precificacao["desconto_liquido"] < 0
            else 0,
        },
    ]
    pontos = sum(c["pontos"] for c in componentes)
    return {
        "pontos": pontos,
        "nivel": "alto" if pontos >= 50 else "moderado" if pontos >= 25 else "baixo",
        "componentes": componentes,
        "campos_confirmados": int(bool(ocupacao)) + int(bool(debitos)),
        "campos_avaliados": 2,
        "versao": "0.3",
        "aviso": "Indicador de sinais nos dados disponíveis, não probabilidade de perda nem garantia de segurança.",
    }
