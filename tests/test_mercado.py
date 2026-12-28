from fastapi.testclient import TestClient

from desconto_real.domain.risco import avaliar_risco
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.web.app import app


def test_risco_exige_evidencia_aprovada():
    preco = {"desconto_liquido": 0.2}
    campos = {"ocupado": "não", "debitos_responsavel": "banco"}
    citacoes = {k: {"pagina": 1, "trecho": "Evidência"} for k in campos}
    r = avaliar_risco(preco, campos, citacoes, False)
    assert r["pontos"] == 65 and r["campos_confirmados"] == 0
    assert avaliar_risco(preco, campos, citacoes, True)["pontos"] == 0
    r = avaliar_risco(preco, campos, {"ocupado": citacoes["ocupado"]}, True)
    assert r["pontos"] == 20 and r["campos_confirmados"] == 1
    r = avaliar_risco({"desconto_liquido": -0.1}, {}, {}, False)
    assert r["pontos"] == 85 and r["nivel"] == "alto"


def test_dashboard_filtros_e_paginacao(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/market.db")
    monkeypatch.setenv("DEMO_MODE", "true")
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    c = TestClient(app)
    dashboard = c.get("/api/dashboard")
    assert dashboard.status_code == 200
    m = dashboard.json()
    assert m["total"] == 3 and m["negativos"] == 2
    for campo in ("cidades", "tipos", "modalidades", "riscos", "financiamento", "faixas_preco"):
        assert sum(d["total"] for d in m[campo]) == m["total"]
    for params in (
        {"cidade": "NITEROI"},
        {"risco": "alto"},
        {"risco": "baixo"},
        {"preco_max": 200000},
        {"edital": "aprovado"},
        {"area_min": 100},
    ):
        total = c.get("/api/dashboard", params=params).json()["total"]
        feed = c.get("/api/imoveis", params={**params, "limit": 1})
        assert feed.status_code == 200 and int(feed.headers["X-Total-Count"]) == total
        assert len(feed.json()) == min(total, 1)
    assert c.get("/dashboard", params={"preco_min": "", "desconto_min": ""}).status_code == 200
    assert c.get("/api/dashboard", params={"preco_min": 10, "preco_max": 1}).status_code == 422
    assert c.get("/api/imoveis", params={"desconto_min": "nan"}).status_code == 422
    assert c.get("/api/dashboard", params={"cidade": "inexistente"}).json()["preco_mediano"] is None
