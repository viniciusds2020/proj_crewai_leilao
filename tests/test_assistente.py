from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from desconto_real.crews.consultor_crew import planejar
from desconto_real.db.models import AnaliseEdital, Dossie, ExecucaoFlow, Imovel
from desconto_real.db.repository import session, upsert
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.web.app import app
from desconto_real.web.assistente import ContextoChat, PlanoConsulta, rotear_local

CAT = [
    {"uf": "RJ", "cidade": "Niterói", "bairro": "Icaraí"},
    {"uf": "RJ", "cidade": "Rio De Janeiro", "bairro": "Tijuca"},
]


def test_parser_local_e_contexto():
    p = rotear_local("Apartamentos em Niterói até R$ 300 mil com desconto mínimo de 15%", ContextoChat(), CAT)
    assert p.intencao == "buscar"
    assert p.filtros.cidade == "Niterói" and p.filtros.tipo == "Apartamento"
    assert p.filtros.preco_max == 300000 and p.filtros.desconto_min == 15
    c = ContextoChat(filtros=p.filtros, resultados=["DEMO-001", "DEMO-002"])
    follow = rotear_local("Agora até R$ 200 mil", c, CAT)
    assert follow.filtros.cidade == "Niterói" and follow.filtros.preco_max == 200000
    assert rotear_local("Detalhes do segundo", c, CAT).numero == "DEMO-002"
    assert rotear_local("Compare o primeiro e segundo", c, CAT).numeros == c.resultados
    assert rotear_local("Avaliação do terceiro", c, CAT).intencao == "esclarecer"
    assert rotear_local("Aprove o edital do primeiro", c, CAT).intencao == "esclarecer"
    p = rotear_local(
        "Simule investimento do primeiro com reforma de 10 mil, revenda por 300 mil e 12 meses", c, CAT
    )
    assert p.intencao == "investimento" and p.premissas.reforma == 10000
    assert p.premissas.preco_revenda == 300000 and p.premissas.horizonte_meses == 12


def test_conversa_e_aprovacao(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/chat.db")
    monkeypatch.setenv("ADVISOR_LLM_ENABLED", "false")
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    c = TestClient(app)
    endpoint = "/api/assistente"
    r = c.post(endpoint, json={"pergunta": "Apartamentos em Niterói até R$ 300 mil", "usar_ia": True})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["modo"] == "local" and data["total"] == 1
    assert data["contexto"]["resultados"] == ["DEMO-001"]
    ctx = data["contexto"]
    with session() as db:
        i = db.scalar(select(Imovel).where(Imovel.numero_caixa == "DEMO-001"))
        upsert(
            db,
            AnaliseEdital,
            "imovel_id",
            i.id,
            campos={"ocupado": "sim"},
            citacoes={"ocupado": {"pagina": 1, "trecho": "CITACAO RESERVADA"}},
            modelo_llm="mock",
        )
        upsert(db, Dossie, "imovel_id", i.id, resumo="Rascunho", status="rascunho")
        db.commit()
    d = c.post(endpoint, json={"pergunta": "Detalhes do primeiro", "contexto": ctx})
    assert d.status_code == 200 and "CITACAO RESERVADA" not in d.text
    assert d.json()["contexto"]["selecionado"] == "DEMO-001"
    with session() as db:
        i = db.scalar(select(Imovel).where(Imovel.numero_caixa == "DEMO-001"))
        dossier = db.scalar(select(Dossie).where(Dossie.imovel_id == i.id))
        dossier.status = "aprovado"
        db.commit()
    d = c.post(endpoint, json={"pergunta": "Detalhes do primeiro", "contexto": ctx})
    assert "CITACAO RESERVADA" in d.text
    a = c.post(endpoint, json={"pergunta": "Avaliação do primeiro", "contexto": ctx})
    assert a.status_code == 200 and a.json()["plano"]["intencao"] == "avaliacao"
    s = c.post(
        endpoint, json={"pergunta": "Simule investimento do primeiro com reforma de 10 mil", "contexto": ctx}
    )
    assert s.status_code == 200 and s.json()["premissas_aplicadas"]["reforma"] == "10000"
    assert c.post(endpoint, json={"pergunta": "Quantos imóveis em Niterói?"}).json()["total"] == 1
    assert c.post(endpoint, json={"pergunta": "Liste imóveis até R$ 1..2"}).status_code == 200
    assert c.get("/assistente").status_code == 200
    assert c.post(endpoint, json={"pergunta": "x" * 1501}).status_code == 422
    monkeypatch.setenv("DEMO_MODE", "false")
    assert c.post(endpoint, json={"pergunta": "Detalhes do primeiro", "contexto": ctx}).status_code == 404


def test_crewai_nativo_planejamento_e_supervisao(monkeypatch, tmp_path):
    from crewai import Crew

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/crew.db")
    monkeypatch.setenv("ADVISOR_LLM_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "mock")
    received = []

    def mock(self, inputs):
        received.append((self, inputs))
        return SimpleNamespace(pydantic=PlanoConsulta(intencao="buscar"), raw="")

    monkeypatch.setattr(Crew, "kickoff", mock)
    local = PlanoConsulta(intencao="buscar")
    p, modo, run, aviso = planejar("Mostre imóveis", ContextoChat(), local)
    assert modo == "crewai" and p.intencao == "buscar" and aviso is None
    crew, inputs = received[0]
    assert len(crew.agents) == len(crew.tasks) == 2
    assert crew.agents[1].role == "Supervisor de consultas"
    assert not crew.agents[0].tools and not crew.agents[1].tools
    assert "Mostre imóveis" in inputs["entrada"]
    with session() as db:
        r = db.get(ExecucaoFlow, run)
        assert r.sucesso and r.flow_nome == "ConsultorCrew" and "Mostre imóveis" not in str(r.inputs)


def test_crewai_fallback_e_id_inventado(monkeypatch, tmp_path):
    from desconto_real.web import app as mod

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/fallback.db")
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    monkeypatch.setattr(
        mod,
        "planejar",
        lambda *x: (PlanoConsulta(intencao="dossie", numero="DEMO-999"), "crewai", None, None),
    )
    c = TestClient(app)
    r = c.post("/api/assistente", json={"pergunta": "Liste imóveis", "usar_ia": True})
    assert r.status_code == 200 and r.json()["modo"] == "local"
    assert "referência não informada" in r.text
