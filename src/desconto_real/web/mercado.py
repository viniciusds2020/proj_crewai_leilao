"""Consulta e agregação compartilhadas pelo feed e painel."""

from collections import Counter
from statistics import mean, median
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class Filtros(BaseModel):
    uf: str = "RJ"
    cidade: str = ""
    bairro: str = ""
    modalidade: str = ""
    tipo: str = ""
    preco_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    preco_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    area_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    area_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    desconto_min: float | None = Field(default=None, allow_inf_nan=False)
    financiamento: Literal["", "sim", "nao", "desconhecido"] = ""
    risco: Literal["", "baixo", "moderado", "alto"] = ""
    edital: Literal["", "disponivel", "indisponivel", "aprovado"] = ""
    edital_lido: bool = False
    page: int = Field(default=1, ge=1)

    @field_validator("preco_min", "preco_max", "area_min", "area_max", "desconto_min", mode="before")
    @classmethod
    def branco(cls, valor):
        return None if valor == "" else valor

    @field_validator("uf")
    @classmethod
    def uf_valida(cls, valor):
        from desconto_real.tools.caixa_csv_tool import UFS

        if valor.upper() not in UFS:
            raise ValueError("UF inválida")
        return valor.upper()

    @model_validator(mode="after")
    def validar_intervalos(self):
        for minimo, maximo in ((self.preco_min, self.preco_max), (self.area_min, self.area_max)):
            if minimo is not None and maximo is not None and minimo > maximo:
                raise ValueError("O mínimo não pode superar o máximo")
        return self


def resumo(rows):
    total = len(rows)
    descontos = [
        r["precificacao"]["desconto_liquido"]
        for r in rows
        if r["precificacao"]["desconto_liquido"] is not None
    ]

    def distribuicao(valores):
        return [
            {"nome": nome, "total": n, "percentual": round(n * 100 / total, 1)}
            for nome, n in Counter(valores).most_common()
        ]

    def faixa(preco):
        for limite, nome in [
            (100000, "Até R$ 100 mil"),
            (250000, "R$ 100–250 mil"),
            (500000, "R$ 250–500 mil"),
            (1000000, "R$ 500 mil–1 mi"),
        ]:
            if preco <= limite:
                return nome
        return "Acima de R$ 1 mi"

    return {
        "total": total,
        "preco_mediano": median(r["imovel"]["preco_minimo"] for r in rows) if total else None,
        "desconto_medio": mean(descontos) if descontos else None,
        "com_desconto_calculado": len(descontos),
        "negativos": sum(x < 0 for x in descontos),
        "editais_disponiveis": sum(bool(r["edital_url"]) for r in rows),
        "aprovados": sum(r["analisado"] for r in rows),
        "cidades": distribuicao(r["imovel"]["cidade"] for r in rows),
        "modalidades": distribuicao(r["imovel"]["modalidade"] for r in rows),
        "tipos": distribuicao(r["imovel"]["tipo"] or "Não informado" for r in rows),
        "riscos": distribuicao(r["risco"]["nivel"] for r in rows),
        "financiamento": distribuicao(
            {True: "Sim", False: "Não", None: "Não informado"}[r["imovel"]["financiamento_caixa"]]
            for r in rows
        ),
        "faixas_preco": distribuicao(faixa(r["imovel"]["preco_minimo"]) for r in rows),
    }
