"""Benchmark comparativo robusto. Não confunde avaliações, anúncios e transações."""

import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from desconto_real.domain.normalizador import chave
from desconto_real.domain.precificador import D, cent

MIN_AMOSTRA = 5
MAX_AMOSTRA = 30
TOLERANCIA_AREA = D(".30")
BASES = ("privativa", "total", "terreno")
FONTES = {
    "caixa_avaliacao": "Avaliações informadas pela Caixa",
    "caixa_preco_minimo": "Preços mínimos anunciados pela Caixa",
    "externo_anuncio": "Anúncios externos informados pelo usuário",
    "externo_transacao": "Transações externas informadas pelo usuário",
}
AVISO = (
    "Referência estatística exploratória, não laudo ou previsão de preço. "
    "Faixa P25–P75 descreve a amostra, não é intervalo de confiança."
)


class ComparavelExterno(BaseModel):
    referencia: str = Field(min_length=1, max_length=250)
    uf: str = Field(min_length=2, max_length=2)
    cidade: str = Field(min_length=1, max_length=100)
    bairro: str = Field(default="", max_length=100)
    tipo: str = Field(min_length=1, max_length=100)
    area_base: Literal["privativa", "total", "terreno"]
    area_m2: Decimal = Field(gt=0, le=1_000_000, decimal_places=2, allow_inf_nan=False)
    preco: Decimal = Field(gt=0, le=1_000_000_000, decimal_places=2, allow_inf_nan=False)
    data_observacao: date


class AmostraExterna(BaseModel):
    fonte: Literal["externo_anuncio", "externo_transacao"]
    comparaveis: list[ComparavelExterno] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unicos(self):
        refs = [c.referencia.strip().casefold() for c in self.comparaveis]
        if not all(refs) or len(refs) != len(set(refs)):
            raise ValueError("Referências vazias ou duplicadas")
        return self


def ler_amostra_csv(fonte, texto):
    if len(texto) > 200_000:
        raise ValueError("Amostra excede 200 mil caracteres")
    reader = csv.DictReader(io.StringIO(texto.strip()), delimiter=";")
    campos = set(ComparavelExterno.model_fields)
    if not reader.fieldnames or len(reader.fieldnames) != len(campos) or set(reader.fieldnames) != campos:
        raise ValueError("Cabeçalho CSV inválido")
    rows = []
    for r in reader:
        if len(rows) >= 500 or None in r or any(v is None for v in r.values()):
            raise ValueError("Amostra inválida ou maior que 500 linhas")
        rows.append(r)
    return AmostraExterna.model_validate({"fonte": fonte, "comparaveis": rows})


def percentil(valores, q):
    """Interpolação linear tipo 7, preservando Decimal até a apresentação."""
    pos = D(len(valores) - 1) * q
    i = int(pos)
    return valores[i] + (pos - i) * (valores[min(i + 1, len(valores) - 1)] - valores[i])


def positivo(v):
    return v is not None and D(v).is_finite() and D(v) > 0


def estimar(alvo, candidatos, fonte, custo_total=None, hoje=None):
    """Compara mesma UF, cidade, tipo e base de área; bairro antes de cidade."""
    hoje = hoje or date.today()
    externo = fonte.startswith("externo_")
    area = alvo.get("area_m2")
    base = alvo.get("area_base")
    resultado = dict(
        fonte=fonte,
        rotulo_fonte=FONTES[fonte],
        aviso=AVISO,
        versao="0.5",
        tamanho_minimo=MIN_AMOSTRA,
        limite_amostra=MAX_AMOSTRA,
        tolerancia_area_pct=30,
        status="insuficiente",
        escopo=None,
        area_m2=area,
        area_base=base,
        candidatos_bairro=0,
        candidatos_cidade=0,
        amostra=0,
        mediana_m2=None,
        p25_m2=None,
        p75_m2=None,
        dispersao_iqr=None,
        referencia_central=None,
        faixa_inferior=None,
        faixa_superior=None,
        diferenca_preco_minimo=None,
        diferenca_custo_total=None,
        comparaveis=[],
        motivo=None,
        origem_dados="informada_pelo_usuario_nao_verificada" if externo else "base_local_caixa",
    )
    if not positivo(area) or base not in BASES:
        resultado["motivo"] = "Área sem metragem positiva ou sem base identificada; atualize a coleta."
        return resultado
    if not chave(alvo.get("tipo") or "") or not chave(alvo.get("cidade") or ""):
        resultado["motivo"] = "Tipo ou município não informado."
        return resultado

    area = D(area)
    tipo = chave(alvo["tipo"])
    cidade = chave(alvo["cidade"])
    bairro = chave(alvo.get("bairro") or "")
    elegiveis = []
    vistos = set()
    for c in candidatos:
        ref = str(c["referencia"]).strip()
        ref_normal = ref.casefold()
        if not ref or ref_normal == str(alvo["numero_caixa"]).strip().casefold() or ref_normal in vistos:
            continue
        if (
            c.get("uf", "").upper() != alvo["uf"].upper()
            or chave(c.get("cidade") or "") != cidade
            or chave(c.get("tipo") or "") != tipo
            or c.get("area_base") != base
        ):
            continue
        if fonte == "caixa_preco_minimo" and c.get("modalidade") != alvo.get("modalidade"):
            continue
        if not positivo(c.get("area_m2")) or not positivo(c.get("preco")):
            continue
        a = D(c["area_m2"])
        diferenca = abs(a - area) / area
        if diferenca > TOLERANCIA_AREA:
            continue
        if externo and not (hoje - timedelta(days=365) <= c["data_observacao"] <= hoje):
            continue
        vistos.add(ref_normal)
        elegiveis.append(
            {
                **c,
                "referencia": ref,
                "preco_m2": D(c["preco"]) / a,
                "distancia_area": diferenca,
            }
        )
    locais = [c for c in elegiveis if bairro and chave(c.get("bairro") or "") == bairro]
    resultado["candidatos_bairro"] = len(locais)
    resultado["candidatos_cidade"] = len(elegiveis)
    pool = locais if len(locais) >= MIN_AMOSTRA else elegiveis
    if len(pool) < MIN_AMOSTRA:
        resultado["motivo"] = "Amostra insuficiente: mínimo de cinco comparáveis elegíveis."
        return resultado
    pool = sorted(pool, key=lambda c: (c["distancia_area"], c["referencia"]))[:MAX_AMOSTRA]
    valores = sorted(c["preco_m2"] for c in pool)
    q1, q2, q3 = (percentil(valores, q) for q in (D(".25"), D(".50"), D(".75")))
    central = cent(q2 * area)

    # Não calcular diferenças sobre valor arredondado a zero.
    def diferenca(valor):
        return 1 - D(valor) / central if central and valor is not None else None

    resultado.update(
        status="disponivel",
        escopo="bairro" if len(locais) >= MIN_AMOSTRA else "cidade",
        amostra=len(pool),
        mediana_m2=cent(q2),
        p25_m2=cent(q1),
        p75_m2=cent(q3),
        dispersao_iqr=(q3 - q1) / q2,
        referencia_central=central,
        faixa_inferior=cent(q1 * area),
        faixa_superior=cent(q3 * area),
        diferenca_preco_minimo=diferenca(alvo.get("preco_minimo")),
        diferenca_custo_total=diferenca(custo_total),
        comparaveis=[{**c, "preco_m2": cent(c["preco_m2"])} for c in pool],
    )
    return resultado
