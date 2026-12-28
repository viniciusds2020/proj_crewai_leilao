from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect, select, text

from desconto_real.db.models import Imovel
from desconto_real.db.repository import engine, session
from desconto_real.domain.avaliacao import AmostraExterna, estimar, ler_amostra_csv
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.web.app import app

ALVO = dict(
    numero_caixa="alvo",
    uf="RJ",
    cidade="Niterói",
    bairro="Icaraí",
    tipo="Apartamento",
    area_m2=D(100),
    area_base="privativa",
    preco_minimo=D(150000),
    modalidade="venda online",
)


def comp(i, ppm=2000, **kw):
    return (
        dict(
            referencia=str(i),
            uf="RJ",
            cidade="NITEROI",
            bairro="ICARAI",
            tipo="APARTAMENTO",
            area_base="privativa",
            area_m2=D(100),
            preco=D(ppm) * 100,
            modalidade="venda online",
            data_observacao=date.today(),
        )
        | kw
    )


def test_mediana_percentis_e_exclusoes():
    rows = [comp(i, v) for i, v in enumerate([1000, 1500, 2000, 2500, 10000])]
    rows += [
        comp("alvo", 1),
        comp("terra", 1, area_base="terreno"),
        comp("outro_tipo", 1, tipo="Casa"),
        comp("longe", 1, area_m2=131),
        comp("fora", 1, cidade="Rio de Janeiro"),
        comp("zero", 0),
        comp("repetido", 1, uf="SP"),
        comp(0, 1),
    ]
    r = estimar(ALVO, rows, "caixa_avaliacao", D(180000))
    assert r["status"] == "disponivel" and r["escopo"] == "bairro" and r["amostra"] == 5
    assert r["mediana_m2"] == 2000 and r["p25_m2"] == 1500 and r["p75_m2"] == 2500
    assert r["referencia_central"] == 200000 and r["faixa_inferior"] == 150000
    assert r["faixa_superior"] == 250000 and r["dispersao_iqr"] == D(".5")
    assert r["diferenca_preco_minimo"] == D(".25") and r["diferenca_custo_total"] == D(".10")


def test_fallback_e_modalidade():
    rows = [comp(i) for i in range(4)] + [
        comp("outro_bairro", bairro="Santa Rosa"),
        comp("outra_modalidade", modalidade="leilão SFI"),
    ]
    r = estimar(ALVO, rows, "caixa_preco_minimo")
    assert r["escopo"] == "cidade" and r["amostra"] == 5
    assert r["candidatos_bairro"] == 4 and r["candidatos_cidade"] == 5
    assert estimar(ALVO, rows[:4], "caixa_avaliacao")["referencia_central"] is None
    assert estimar({**ALVO, "area_base": None}, rows, "caixa_avaliacao")["status"] == "insuficiente"


def test_limite_e_proximidade():
    rows = [comp(i, area_m2=D(100) + D(i) / 10) for i in range(40)]
    r = estimar(ALVO, list(reversed(rows)), "caixa_avaliacao")
    assert r["amostra"] == 30 and r["candidatos_cidade"] == 40
    assert {x["referencia"] for x in r["comparaveis"]} == set(map(str, range(30)))


def test_externo_data_e_referencias():
    hoje = date.today()
    rows = [comp(i) for i in range(5)]
    rows += [
        comp("antigo", 1, data_observacao=hoje - timedelta(days=366)),
        comp("futuro", 1, data_observacao=hoje + timedelta(days=1)),
    ]
    r = estimar(ALVO, rows, "externo_transacao", hoje=hoje)
    assert r["amostra"] == 5 and r["origem_dados"] == "informada_pelo_usuario_nao_verificada"
    with pytest.raises(ValidationError):
        AmostraExterna(fonte="externo_anuncio", comparaveis=[comp(1), comp(1)])
    with pytest.raises(ValueError):
        ler_amostra_csv("externo_anuncio", "a;b\n1;2")


def test_api_interface_e_isolamento(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/av.db")
    DescontoRealFlow().kickoff(inputs={"uf": "RJ"})
    c = TestClient(app)
    url = "/api/imoveis/DEMO-001/avaliacao"
    assert c.get(url).json()["benchmarks"][0]["status"] == "insuficiente"
    with session() as db:
        i = db.scalar(select(Imovel).where(Imovel.numero_caixa == "DEMO-001"))
        i.area_base = "privativa"
        for n in range(5):
            campos = {k.name: getattr(i, k.name) for k in i.__table__.columns if k.name != "id"}
            campos.update(numero_caixa=f"COMP-{n}", avaliacao=300000 + n * 1000)
            db.add(Imovel(**campos))
        # Não entram: imóvel encerrado e de modo real.
        for n, extras in enumerate([{"status": "encerrado"}, {"demo": False}]):
            campos = {k.name: getattr(i, k.name) for k in i.__table__.columns if k.name != "id"}
            campos.update(numero_caixa=f"EXCL-{n}", **extras)
            db.add(Imovel(**campos))
        db.commit()
    r = c.get(url).json()
    assert len(r["benchmarks"]) == 2
    assert all(b["amostra"] == 5 for b in r["benchmarks"])
    assert D(r["benchmarks"][0]["referencia_central"]) == 302000
    html = "/imovel/DEMO-001/avaliacao"
    assert c.get(html).status_code == 200
    assert "Usar referência como hipótese" in c.get(html).text
    rows = [comp(n, area_m2=65, preco=260000) for n in range(5)]
    data = {
        "fonte": "externo_anuncio",
        "comparaveis": [
            {
                **r,
                "data_observacao": r["data_observacao"].isoformat(),
                "area_m2": str(r["area_m2"]),
                "preco": str(r["preco"]),
            }
            for r in rows
        ],
    }
    external = c.post(url, json=data)
    assert external.status_code == 200
    assert external.json()["benchmarks"][2]["amostra"] == 5
    cab = "referencia;uf;cidade;bairro;tipo;area_base;area_m2;preco;data_observacao"
    csv = (
        cab
        + "\n"
        + "\n".join(
            f"ext{n};RJ;Niterói;Icaraí;Apartamento;privativa;65;260000;{date.today()}" for n in range(5)
        )
    )
    page = c.post(html, data={"fonte": "externo_transacao", "amostra": csv})
    assert page.status_code == 200 and "Transações externas" in page.text
    assert c.post(html, data={"fonte": "externo_anuncio", "amostra": "invalid"}).status_code == 422
    assert len(c.get(url).json()["benchmarks"]) == 2
    monkeypatch.setenv("DEMO_MODE", "false")
    assert c.get(url).status_code == 404


def test_migracao_area_base(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path}/old.db"
    original = engine(url)
    with original.begin() as conn:
        conn.execute(text("ALTER TABLE imovel DROP COLUMN area_base"))
    original.dispose()
    engine.cache_clear()
    monkeypatch.setenv("DATABASE_URL", url)
    with session() as db:
        assert "area_base" in {c["name"] for c in inspect(db.connection()).get_columns("imovel")}
