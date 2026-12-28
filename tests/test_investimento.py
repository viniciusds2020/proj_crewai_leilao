from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from desconto_real.domain.investimento import PremissasInvestimento, parcelas, simular_investimento
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.web.app import app


def sim(**kw):
    p = PremissasInvestimento(lance=100000, preco_revenda=kw.pop("preco_revenda", 150000), **kw)
    return simular_investimento({"custo_total": D(120000)}, p)


def test_avista_reforma_vacancia_revenda():
    r = sim(
        reforma=10000,
        custos_extras_compra=5000,
        aluguel_mensal=1000,
        meses_sem_aluguel=2,
        custo_mensal=500,
        comissao_venda_pct=5,
        custos_venda_fixos=2500,
    )
    b = r["cenarios"][1]
    assert r["capital_inicial"] == 135000
    assert r["resultado_operacional"] == 4000
    assert b["saida_liquida"] == 140000
    assert b["lucro"] == 9000 == sum(f["fluxo"] for f in r["fluxo"])
    assert b["capital_aportado"] == b["necessidade_maxima_caixa"] == 136000
    assert b["roi"] == D(9000) / D(136000)
    assert b["vpl"] == b["lucro"]
    assert r["preco_equilibrio"] == D("140526.32")
    assert r["cenarios"][0]["lucro"] < b["lucro"] < r["cenarios"][2]["lucro"]
    assert (
        sim(
            reforma=10000,
            custos_extras_compra=5000,
            aluguel_mensal=1000,
            meses_sem_aluguel=2,
            custo_mensal=500,
            comissao_venda_pct=5,
            custos_venda_fixos=2500,
            preco_revenda=r["preco_equilibrio"],
        )["cenarios"][1]["lucro"]
        == 0
    )


def test_sac_quitacao_na_venda():
    r = sim(
        financiado=60000, juros_mensais_pct=1, prazo_financiamento=12, horizonte_meses=3, amortizacao="SAC"
    )
    assert r["capital_inicial"] == 60000
    assert r["juros_pagos"] == 1650
    assert r["parcelas_pagas"] == 16650
    assert r["saldo_quitacao"] == 45000
    assert r["cenarios"][1]["saida_liquida"] == 105000
    assert r["cenarios"][1]["lucro"] == 28350
    assert r["fluxo"][3]["acumulado"] == 28350


@pytest.mark.parametrize("sistema", ["PRICE", "SAC"])
@pytest.mark.parametrize("taxa", [0, 1])
def test_quitacao_total_e_prazo_menor(sistema, taxa):
    p = PremissasInvestimento(
        lance=100000,
        financiado=100000,
        juros_mensais_pct=taxa,
        prazo_financiamento=3,
        horizonte_meses=5,
        amortizacao=sistema,
    )
    rows = list(parcelas(p))
    assert sum(r["amortizacao"] for r in rows) == 100000
    assert rows[2]["saldo_devedor"] == 0
    assert all(r["parcela"] == 0 for r in rows[3:])
    assert all(r["saldo_devedor"] >= 0 for r in rows)
    if sistema == "PRICE":
        assert rows[0]["parcela"] == rows[1]["parcela"]


def test_vpl_e_perda():
    r = sim(preco_revenda=100000, taxa_desconto_mensal_pct=1)
    b = r["cenarios"][1]
    assert b["lucro"] == -20000
    assert b["roi"] < 0
    assert b["vpl"] == (D(100000) / D("1.01") ** 12 - 120000).quantize(D(".01"))
    assert b["vpl"] < b["lucro"]


def test_premissas_invalidas():
    for kw in (
        {"lance": 100, "financiado": 101},
        {"horizonte_meses": 1, "meses_sem_aluguel": 2},
        {"lance": 0},
        {"custo_mensal": -1},
        {"juros_mensais_pct": "NaN"},
        {"horizonte_meses": 121},
        {"preco_revenda": "Infinity"},
    ):
        with pytest.raises(ValidationError):
            PremissasInvestimento(**kw)


def test_api_e_interface(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/investment.db")
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    c = TestClient(app)
    url = "/api/imoveis/DEMO-001/investimento"
    api = c.post(
        url,
        json={
            "reforma": 10000,
            "horizonte_meses": 6,
            "financiado": 100000,
            "prazo_financiamento": 120,
            "juros_mensais_pct": 1,
        },
    )
    assert api.status_code == 200
    r = api.json()
    assert D(r["capital_inicial"]) == D(r["compra"]["custo_total"]) + 10000 - 100000
    assert len(r["fluxo"]) == 7
    assert isinstance(r["capital_inicial"], str)
    assert sum(D(f["fluxo"]) for f in r["fluxo"]) == D(r["cenarios"][1]["lucro"])
    assert r["origem_preco_revenda"].startswith("Avaliação Caixa")
    assert r["edital_aprovado"] is False
    p = dict(r["premissas"])
    html = c.get("/imovel/DEMO-001/investimento", params=p)
    assert html.status_code == 200
    assert "Fluxo de caixa mensal" in html.text
    assert c.post(url, json={"financiado": 100000000}).status_code == 422
    assert c.post(url, json={"horizonte_meses": 0}).status_code == 422
    assert c.post("/api/imoveis/inexistente/investimento", json={}).status_code == 404
    assert c.get("/imovel/DEMO-001/investimento").status_code == 200
    assert "/imovel/DEMO-001/investimento" in c.get("/imovel/DEMO-001").text
    monkeypatch.setenv("DEMO_MODE", "false")
    assert c.post(url, json={}).status_code == 404
