from fastapi.testclient import TestClient
from sqlalchemy import select

from desconto_real.db.models import AnaliseEdital, Dossie, Imovel
from desconto_real.db.repository import session, upsert
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.web.app import app


def test_e2e(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("ADMIN_TOKEN", "test-token")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    c = TestClient(app)
    rows = c.get("/api/imoveis").json()
    assert len(rows) == 3
    pag = c.get("/api/imoveis", params={"limit": 1, "page": 2})
    assert pag.headers["X-Total-Count"] == "3"
    assert len(pag.json()) == 1
    assert c.get("/api/imoveis", params={"cidade": "NITEROI"}).json()[0]["imovel"]["cidade"] == "Niterói"
    assert rows[0]["imovel"]["numero_caixa"] == "DEMO-001"
    assert rows[-1]["precificacao"]["desconto_liquido"] < 0
    assert not rows[0]["analisado"]
    assert rows[0]["risco"]["pontos"] == 65
    assert c.get("/").status_code == 200
    assert c.get("/imovel/DEMO-001").status_code == 200
    assert c.post("/api/admin/dossies/DEMO-001/aprovar").status_code == 401
    with session() as db:
        i = db.scalar(select(Imovel).where(Imovel.numero_caixa == "DEMO-001"))
        upsert(
            db,
            AnaliseEdital,
            "imovel_id",
            i.id,
            campos={"ocupado": "sim"},
            citacoes={"ocupado": {"pagina": 1, "trecho": "O imóvel encontra-se ocupado."}},
            modelo_llm="mock",
        )
        upsert(db, Dossie, "imovel_id", i.id, resumo="Fixture", status="rascunho")
        db.commit()
    assert not c.get("/api/imoveis/DEMO-001").json()["analisado"]
    assert (
        c.post(
            "/api/admin/dossies/DEMO-001/aprovar", headers={"Authorization": "Bearer test-token"}
        ).status_code
        == 200
    )
    detail = c.get("/api/imoveis/DEMO-001").json()
    assert detail["analisado"] and detail["campos"]["ocupado"] == "sim"
    assert detail["risco"]["campos_confirmados"] == 1
    assert detail["risco"]["pontos"] == 50
    approved = c.get("/api/imoveis", params={"edital_lido": True, "limit": 1})
    assert approved.headers["X-Total-Count"] == "1"
    assert len(approved.json()) == 1
    assert c.get("/api/dashboard", params={"edital": "aprovado"}).json()["total"] == 1
    p = c.post("/api/imoveis/DEMO-001/simular", json={"lance": 150000}).json()
    assert p["custo_total"] == detail["precificacao"]["custo_total"]
