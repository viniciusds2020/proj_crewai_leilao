from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from desconto_real.db.models import (
    Coleta,
    EntregaMonitor,
    HistoricoImovel,
    Imovel,
    Precificacao,
    RegraMonitor,
)
from desconto_real.db.repository import registrar_coleta, session, upsert
from desconto_real.domain.precificador import precificar
from desconto_real.services.monitoramento import RegraInput, enviar_pendentes, gerar_alertas
from desconto_real.web.app import app

AUTH = {"Authorization": "Bearer test-token"}


def row(n="1000000000001", preco=150000, cidade="Niterói"):
    return dict(
        numero_caixa=n,
        uf="RJ",
        cidade=cidade,
        bairro="Icaraí",
        endereco="Fictício",
        tipo="Apartamento",
        area_m2=D(60),
        area_base="privativa",
        modalidade="venda direta online",
        financiamento_caixa=True,
        preco_minimo=D(preco),
        avaliacao=D(300000),
        desconto_vitrine=float(1 - D(preco) / 300000),
        url_origem="",
        url_pdf="",
    )


def coletar(rows, demo=False):
    with session() as db:
        cid, ids = registrar_coleta(
            db, "RJ", "fixture:caixa" if demo else "local:caixa", "digest", demo, rows
        )
        for i in db.scalars(select(Imovel).where(Imovel.id.in_(ids))):
            p = precificar(i.preco_minimo, i.avaliacao, i.modalidade, i.cidade)
            upsert(db, Precificacao, "imovel_id", i.id, **p)
        qtd = gerar_alertas(db, cid, demo)
        db.commit()
        return cid, qtd


def test_eventos_deduplicados_e_reativacao(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    n1, n2 = "1000000000001", "1000000000002"
    coletar([row(n1), row(n2)])
    coletar([row(n1), row(n2)])
    coletar([row(n1, 130000)])
    coletar([row(n1, 140000), row(n2)])
    with session() as db:
        eventos = list(db.scalars(select(HistoricoImovel).order_by(HistoricoImovel.id)))
        assert [x.tipo for x in eventos] == [
            "novo",
            "novo",
            "preco_reduzido",
            "encerrado",
            "preco_aumentado",
            "reativado",
        ]
        assert eventos[2].preco_anterior == 150000 and eventos[2].preco_atual == 130000
        assert eventos[3].status_atual == "encerrado" and eventos[-1].status_atual == "ativo"
        with pytest.raises(ValueError):
            registrar_coleta(db, "RJ", "local", "hash", False, [])
        db.rollback()
        assert all(i.status == "ativo" for i in db.scalars(select(Imovel)))


def test_base_existente_sem_falso_novo():
    with session() as db:
        db.add(Imovel(**row(), demo=False))
        db.commit()
    coletar([row()])
    coletar([row()])
    with session() as db:
        assert list(db.scalars(select(HistoricoImovel.tipo))) == ["base"]


def test_regras_favoritos_e_api(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("ADMIN_TOKEN", "test-token")
    n1, n2 = "1000000000001", "1000000000002"
    coletar([row(n1), row(n2, cidade="São Gonçalo")])
    c = TestClient(app)
    assert c.get("/api/admin/monitoramento").status_code == 401
    assert c.post("/api/admin/monitoramento/favoritos/" + n1 + "/adicionar", headers=AUTH).status_code == 200
    dados = {
        "nome": "Niterói",
        "cidade": "NITEROI",
        "preco_max": 140000,
        "desconto_min": 15,
        "tipos": ["preco_reduzido"],
        "apenas_favoritos": True,
    }
    regra = c.post("/api/admin/monitoramento/regras", headers=AUTH, json=dados)
    assert regra.status_code == 201
    cid, qtd = coletar([row(n1, 130000), row(n2, 130000, cidade="São Gonçalo")])
    assert qtd == 1
    with session() as db:
        assert gerar_alertas(db, cid, False) == 0
        e = db.scalar(select(EntregaMonitor))
        assert e.quantidade == 1 and e.estado == "painel" and e.itens[0]["numero"] == n1
    assert c.get("/monitoramento", headers=AUTH).status_code == 200
    assert c.get("/imovel/" + n1 + "/historico").status_code == 200
    hist = c.get("/api/imoveis/" + n1 + "/historico").json()["eventos"]
    assert len(hist) == 2 and hist[0]["tipo"] == "preco_reduzido"
    assert hist[0]["preco_atual"] == "130000.00"
    assert (
        c.post(f"/api/admin/monitoramento/regras/{regra.json()['id']}/desativar", headers=AUTH).status_code
        == 200
    )
    assert coletar([row(n1, 120000), row(n2, 120000, cidade="São Gonçalo")])[1] == 0
    monkeypatch.setenv("DEMO_MODE", "true")
    assert c.get("/api/imoveis/" + n1 + "/historico").status_code == 404
    assert c.get("/api/admin/monitoramento", headers=AUTH).json()["regras"] == []


def test_email_opt_in_claim_e_incerto(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("MONITOR_EMAIL_ENABLED", "false")
    with session() as db:
        for email in ("local@example.com", "fail@example.com"):
            p = RegraInput(nome=email, notificar_email=True, email=email)
            db.add(RegraMonitor(**p.model_dump(), demo=False))
        db.commit()
    _, qtd = coletar([row()])
    assert qtd == 2
    chamadas = []

    def smtp(msg, cfg):
        chamadas.append(msg["To"])
        if msg["To"] == "fail@example.com":
            raise TimeoutError()

    assert not enviar_pendentes(transport=smtp)["habilitado"] and chamadas == []
    monkeypatch.setenv("MONITOR_EMAIL_ENABLED", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "from@example.com")
    r = enviar_pendentes(transport=smtp)
    assert r["enviados"] == r["falhas"] == 1
    assert enviar_pendentes(transport=smtp)["enviados"] == 0 and len(chamadas) == 2
    with session() as db:
        assert set(db.scalars(select(EntregaMonitor.estado))) == {"enviado", "incerto"}


def test_demo_nunca_envia(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("MONITOR_EMAIL_ENABLED", "true")
    with session() as db:
        p = RegraInput(nome="Demo", notificar_email=True, email="demo@example.com")
        db.add(RegraMonitor(**p.model_dump(), demo=True))
        db.commit()
    assert coletar([row()], demo=True)[1] == 1
    with session() as db:
        assert db.scalar(select(EntregaMonitor)).estado == "painel"
    assert enviar_pendentes(transport=lambda *_: pytest.fail("Envio em demo"))["habilitado"] is False


def test_regras_invalidas():
    for kw in (
        {"uf": "ZZ"},
        {"notificar_email": True, "email": "a@x.com\r\nBcc:evil@example.com"},
        {"tipos": []},
        {"preco_max": -1},
    ):
        with pytest.raises(ValueError):
            RegraInput(nome="x", **kw)


def test_coleta_falha_nao_impede_nova_tentativa(monkeypatch):
    from datetime import datetime, timezone

    from desconto_real.main import coleta_ja_executada

    monkeypatch.setenv("DEMO_MODE", "false")
    with session() as db:
        db.add(Coleta(uf="RJ", url="fonte indisponível", hash_arquivo="", qtd_imoveis=0, sucesso=False))
        db.commit()
    assert not coleta_ja_executada("RJ", datetime.now(timezone.utc))
