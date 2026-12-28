from pathlib import Path

from desconto_real.db.models import Imovel
from desconto_real.db.repository import registrar_coleta, session
from desconto_real.tools.caixa_csv_tool import CaixaListaImoveisTool, parse_csv

FIX = Path(__file__).parent / "fixtures/caixa_rj.csv"


def test_parser():
    rows = parse_csv(FIX.read_bytes(), "RJ")
    assert rows[0]["cidade"] == "Niterói"
    assert rows[0]["desconto_vitrine"] == 0.5


def test_coleta(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    url, digest, demo, rows = CaixaListaImoveisTool()._run("RJ")
    with session() as db:
        _, ids = registrar_coleta(db, "RJ", url, digest, demo, rows)
        registrar_coleta(db, "RJ", url, digest, demo, rows[:1])
        db.commit()
        assert db.get(Imovel, ids[1]).status == "encerrado"
