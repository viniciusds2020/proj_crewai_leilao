"""Simulação determinística de aquisição, operação e saída, em valores nominais."""

from decimal import ROUND_CEILING, Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from desconto_real.domain.precificador import D, cent

ZERO = D(0)
CENTO = D(100)
Dinheiro = Annotated[Decimal, Field(ge=0, le=1_000_000_000, decimal_places=2, allow_inf_nan=False)]
Taxa = Annotated[Decimal, Field(ge=0, le=20, decimal_places=4, allow_inf_nan=False)]


class PremissasInvestimento(BaseModel):
    lance: Dinheiro | None = None
    preco_revenda: Dinheiro | None = None
    reforma: Dinheiro = ZERO
    custos_extras_compra: Dinheiro = ZERO
    horizonte_meses: int = Field(default=12, ge=1, le=120)
    aluguel_mensal: Dinheiro = ZERO
    meses_sem_aluguel: int = Field(default=0, ge=0, le=120)
    custo_mensal: Dinheiro = ZERO
    comissao_venda_pct: Decimal = Field(default=ZERO, ge=0, le=50, decimal_places=4)
    custos_venda_fixos: Dinheiro = ZERO
    financiado: Dinheiro = ZERO
    juros_mensais_pct: Taxa = ZERO
    prazo_financiamento: int = Field(default=240, ge=1, le=420)
    amortizacao: Literal["PRICE", "SAC"] = "PRICE"
    taxa_desconto_mensal_pct: Taxa = ZERO
    variacao_revenda_pct: Decimal = Field(default=D(10), ge=0, le=90, decimal_places=4)

    @model_validator(mode="after")
    def validar(self):
        if self.meses_sem_aluguel > self.horizonte_meses:
            raise ValueError("Meses sem aluguel excedem o horizonte")
        if self.lance is not None and self.financiado > self.lance:
            raise ValueError("Financiamento não pode superar o lance")
        if self.lance is not None and self.lance <= 0:
            raise ValueError("Lance deve ser positivo")
        if self.preco_revenda is not None and self.preco_revenda <= 0:
            raise ValueError("Preço de revenda deve ser positivo")
        return self


def parcelas(p):
    """Amortização nominal, sem indexador ou tarifas; arredondamento mensal em centavos."""
    saldo = p.financiado
    taxa = p.juros_mensais_pct / CENTO
    prazo = p.prazo_financiamento
    fixa = cent(saldo * taxa / (1 - (1 + taxa) ** -prazo)) if taxa else cent(saldo / prazo)
    amortizacao_sac = cent(saldo / prazo)
    for mes in range(1, p.horizonte_meses + 1):
        juros = cent(saldo * taxa)
        if not saldo:
            amortizacao = ZERO
        elif mes >= prazo:
            amortizacao = saldo
        elif p.amortizacao == "SAC":
            amortizacao = min(saldo, amortizacao_sac)
        else:
            amortizacao = min(saldo, max(ZERO, fixa - juros))
        saldo -= amortizacao
        yield dict(
            mes=mes, juros=juros, amortizacao=amortizacao, parcela=juros + amortizacao, saldo_devedor=saldo
        )


def simular_investimento(custo_compra, p: PremissasInvestimento):
    """Recebe composição calculada pelo precificador e hipóteses explícitas."""
    if p.lance is None or p.preco_revenda is None:
        raise ValueError("Lance e preço de revenda devem ser resolvidos")
    if p.financiado > p.lance:
        raise ValueError("Financiamento não pode superar o lance")
    capital_inicial = cent(custo_compra["custo_total"] + p.reforma + p.custos_extras_compra - p.financiado)
    taxa_saida = p.comissao_venda_pct / CENTO
    taxa_desconto = p.taxa_desconto_mensal_pct / CENTO
    fluxo_operacional = []
    for linha in parcelas(p):
        aluguel = p.aluguel_mensal if linha["mes"] > p.meses_sem_aluguel else ZERO
        fluxo_operacional.append(
            dict(
                **linha,
                aluguel=aluguel,
                custo_mensal=p.custo_mensal,
                liquido_operacional=cent(aluguel - p.custo_mensal - linha["parcela"]),
            )
        )
    saldo = fluxo_operacional[-1]["saldo_devedor"]
    resultado_operacional = sum((r["liquido_operacional"] for r in fluxo_operacional), ZERO)
    equilibrio = max(
        ZERO, (capital_inicial - resultado_operacional + saldo + p.custos_venda_fixos) / (1 - taxa_saida)
    )
    # Arredondar para cima evita exibir um preço de equilíbrio ligeiramente insuficiente.
    equilibrio = equilibrio.quantize(D(".01"), rounding=ROUND_CEILING)

    def calcular_saida(nome, preco):
        preco = cent(preco)
        comissao = cent(preco * taxa_saida)
        saida_liquida = preco - comissao - p.custos_venda_fixos - saldo
        acumulado = -capital_inicial
        aporte = capital_inicial
        vpl = -capital_inicial
        pico_caixa = capital_inicial
        fluxo = [
            dict(
                mes=0,
                aluguel=ZERO,
                custo_mensal=ZERO,
                juros=ZERO,
                amortizacao=ZERO,
                parcela=ZERO,
                saldo_devedor=p.financiado,
                liquido_operacional=ZERO,
                saida_liquida=ZERO,
                fluxo=-capital_inicial,
                acumulado=acumulado,
            )
        ]
        for r in fluxo_operacional:
            mes = r["mes"]
            operacao = r["liquido_operacional"]
            saida = saida_liquida if mes == p.horizonte_meses else ZERO
            # A operação é liquidada antes da venda no último mês.
            acumulado += operacao
            pico_caixa = max(pico_caixa, -acumulado)
            acumulado += saida
            pico_caixa = max(pico_caixa, -acumulado)
            aporte += max(ZERO, -operacao) + max(ZERO, -saida)
            liquido = operacao + saida
            vpl += liquido / (1 + taxa_desconto) ** mes
            fluxo.append(dict(**r, saida_liquida=saida, fluxo=liquido, acumulado=acumulado))
        return dict(
            nome=nome,
            preco_revenda=preco,
            comissao_venda=comissao,
            saida_liquida=saida_liquida,
            lucro=acumulado,
            capital_aportado=aporte,
            necessidade_maxima_caixa=pico_caixa,
            roi=acumulado / aporte if aporte else None,
            vpl=cent(vpl),
            fluxo=fluxo,
        )

    variacao = p.variacao_revenda_pct / CENTO
    cenarios = [
        calcular_saida("Adverso", p.preco_revenda * (1 - variacao)),
        calcular_saida("Base", p.preco_revenda),
        calcular_saida("Favorável", p.preco_revenda * (1 + variacao)),
    ]
    fluxo_base = cenarios[1].pop("fluxo")
    for c in (cenarios[0], cenarios[2]):
        c.pop("fluxo")
    return dict(
        premissas=p.model_dump(),
        compra=custo_compra,
        capital_inicial=capital_inicial,
        saldo_quitacao=saldo,
        preco_equilibrio=equilibrio,
        aluguel_total=sum((r["aluguel"] for r in fluxo_operacional), ZERO),
        custos_operacionais=sum((r["custo_mensal"] for r in fluxo_operacional), ZERO),
        juros_pagos=sum((r["juros"] for r in fluxo_operacional), ZERO),
        parcelas_pagas=sum((r["parcela"] for r in fluxo_operacional), ZERO),
        resultado_operacional=resultado_operacional,
        cenarios=cenarios,
        fluxo=fluxo_base,
        aviso="Hipóteses nominais, sem garantia de revenda, aluguel, aprovação de crédito ou rentabilidade.",
    )
