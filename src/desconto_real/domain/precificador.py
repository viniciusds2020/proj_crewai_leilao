import json
from decimal import ROUND_HALF_UP, Decimal

from desconto_real import settings

D = lambda x: Decimal(str(x))  # noqa: E731


def cent(x):
    return x.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def precificar(lance, avaliacao, modalidade, cidade, campos=None):
    campos = campos or {}
    lance = D(lance)
    aval = D(avaliacao or 0)
    if not lance.is_finite() or lance < 0 or not aval.is_finite() or aval < 0:
        raise ValueError("Valores inválidos")
    p = json.loads((settings.CONFIG / "premissas.json").read_text())
    taxas = json.loads((settings.CONFIG / "itbi.json").read_text())
    taxa = taxas.get(cidade, p["itbi_padrao"])
    comissao = campos.get("comissao_pct")
    if comissao is None:
        comissao = p["comissao"] if modalidade not in ("venda direta online", "venda online") else 0
    else:
        comissao = D(comissao) / 100
    responsavel = campos.get("debitos_responsavel")
    ocupado = campos.get("ocupado")
    debitos = D(0) if responsavel == "banco" else aval * D(p["debitos"])
    desocupacao = aval * D(
        p["ocupado"] if ocupado == "sim" else 0 if ocupado == "não" else p["ocupacao_desconhecida"]
    )
    partes = dict(
        lance_referencia=cent(lance),
        comissao=cent(lance * D(comissao)),
        itbi=cent(D(taxa) * max(lance, aval * D(p["itbi_base_avaliacao"]))),
        registro=cent(lance * D(p["registro"])),
        debitos=cent(debitos),
        desocupacao=cent(desocupacao),
    )
    total = sum(partes.values())
    return dict(
        **partes,
        custo_total=total,
        desconto_liquido=float(1 - total / aval) if aval else None,
        margem=cent(aval - total) if aval else None,
        premissas=dict(
            **p,
            itbi_taxa=taxa,
            itbi_estimativa=cidade not in taxas,
            comissao_aplicada=float(comissao),
            debitos_responsavel=responsavel,
            ocupacao_informada=ocupado,
            debitos_rotulo="provisão — valor real no edital/matrícula",
            desocupacao_rotulo="provisão — custo jurídico/tempo",
        ),
    )
