from sqlalchemy import select

from desconto_real.db.models import ExecucaoFlow, Precificacao
from desconto_real.db.repository import session
from desconto_real.flows import desconto_real_flow as mod


def test_flow_router(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    chamados = []
    monkeypatch.setattr(mod, "ler_candidato", lambda item, state: chamados.append(item.numero_caixa))
    f = mod.DescontoRealFlow()
    f.kickoff(inputs={"uf": "RJ"})
    assert chamados == ["DEMO-001"]
    assert f.state.rota_resumo == {"feed_comum": 2, "analisar_edital": 1, "adiados": 0}
    with session() as db:
        assert db.get(ExecucaoFlow, f.state.execucao_id).estado_final["etapa"] == "finalizado"
        assert len(list(db.scalars(select(Precificacao)))) == 3
