from pathlib import Path

from desconto_real.db.models import Imovel
from desconto_real.db.repository import registrar_coleta, session
from desconto_real.tools.caixa_csv_tool import CaixaListaImoveisTool, parse_csv

FIX = Path(__file__).parent / "fixtures/caixa_rj.csv"


def test_parser():
    rows = parse_csv(FIX.read_bytes(), "RJ")
    assert rows[0]["cidade"] == "Niterói"
    assert rows[0]["desconto_vitrine"] == 0.5
    assert rows[0]["area_base"] is None


def test_coleta(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    url, digest, demo, rows = CaixaListaImoveisTool()._run("RJ")
    with session() as db:
        _, ids = registrar_coleta(db, "RJ", url, digest, demo, rows)
        registrar_coleta(db, "RJ", url, digest, demo, rows[:1])
        db.commit()
        assert db.get(Imovel, ids[1]).status == "encerrado"


def test_importar_csv_manual(tmp_path, monkeypatch):
    arquivo = tmp_path / "Lista_imoveis_RJ.csv"
    arquivo.write_bytes(FIX.read_bytes().replace(b"DEMO-", b"100000"))
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("CAIXA_CSV_FILE", str(tmp_path / "Lista_imoveis_{uf}.csv"))
    url, digest, demo, rows = CaixaListaImoveisTool()._run("RJ")
    assert not demo
    assert len(rows) == 3
    assert len(digest) == 64
    assert url.endswith("#importacao-manual-RJ")


def test_rejeitar_fixture_como_oficial(monkeypatch):
    import pytest

    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("CAIXA_CSV_FILE", str(FIX))
    with pytest.raises(ValueError, match="Fixture demonstrativa"):
        CaixaListaImoveisTool()._run("RJ")


def test_layout_real_caixa():
    # Amostra sintética que replica o cabeçalho e formato do CSV oficial.
    raw = """\n Lista de Imóveis da Caixa;;Data de geração:;24/12/2026;;;;;;;
 N° do imóvel;UF;Cidade;Bairro;Endereço;Preço;Valor de avaliação;Desconto;Financiamento;Descrição;Modalidade de venda;Link de acesso
\n 9999999000001 ;RJ ;NITEROI ;CENTRO ;RUA FICTÍCIA;58.350,13;132.000,00;55.80;Não;Casa, 0.00 de área total, 58.46 de área privativa, 190.00 de área do terreno.;Leilão SFI - Edital Único;https://venda-imoveis.caixa.gov.br/sistema/detalhe-imovel.asp?hdnimovel=9999999000001
9999999000002;RJ;NITEROI;CENTRO;RUA FICTÍCIA;100.000,00;200.000,00;50.00;Sim;Terreno, 0.00 de área total, 0.00 de área privativa, 371.25 de área do terreno.;Venda Direta Online;https://venda-imoveis.caixa.gov.br/sistema/detalhe-imovel.asp?hdnimovel=9999999000002
""".encode("latin-1")
    from decimal import Decimal

    casa, terreno = parse_csv(raw, "RJ")
    assert casa["tipo"] == "Casa"
    assert casa["area_m2"] == Decimal("58.46")
    assert casa["area_base"] == "privativa"
    assert casa["financiamento_caixa"] is False
    assert casa["modalidade"] == "leilão SFI - edital único"
    assert terreno["area_m2"] == Decimal("371.25")
    assert terreno["area_base"] == "terreno"
    assert terreno["financiamento_caixa"] is True


def test_migracao_coluna_financiamento(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text

    from desconto_real.db.repository import engine

    url = f"sqlite:///{tmp_path}/anterior.db"
    original = engine(url)
    with original.begin() as conn:
        # Simular banco criado pela revisão anterior (sem coluna nova).
        conn.execute(text("ALTER TABLE imovel DROP COLUMN financiamento_caixa"))
    original.dispose()
    engine.cache_clear()
    with create_engine(url).connect() as conn:
        assert "financiamento_caixa" not in {c["name"] for c in inspect(conn).get_columns("imovel")}
    monkeypatch.setenv("DATABASE_URL", url)
    with session() as db:
        assert "financiamento_caixa" in {c["name"] for c in inspect(db.connection()).get_columns("imovel")}
