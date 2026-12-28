from desconto_real.crews.leitor_edital_crew import AnaliseEdital, LeitorEditalCrew, retry, validar
from desconto_real.flows.state import DescontoRealState


def test_citacao():
    a = AnaliseEdital(
        ocupado="sim",
        debitos_responsavel="banco",
        citacoes={"ocupado": {"pagina": 1, "trecho": "Imóvel ocupado"}},
    )
    assert validar(a, [{"pagina": 1, "texto": "Imóvel ocupado"}])["campos"]["debitos_responsavel"] is None


def test_fallback(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    result, _ = LeitorEditalCrew(DescontoRealState()).analisar([{"pagina": 1, "texto": "teste"}])
    assert result["campos"] == {}


def test_retry():
    class Rate(Exception):
        status_code = 429

    calls = []

    def op():
        calls.append(1)
        if len(calls) < 3:
            raise Rate()
        return "ok"

    assert retry(op, sleep=lambda _: None) == "ok"
    assert len(calls) == 3


def test_modelos_mock(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "mock")
    calls = []

    def kick(self, papel, contexto, paginas=None):
        calls.append(papel)
        if papel == "leitor_edital":
            return {"ocupado": "sim", "citacoes": {"ocupado": {"pagina": 1, "trecho": "Imóvel ocupado"}}}
        return "Resumo"

    monkeypatch.setattr(LeitorEditalCrew, "_kick", kick)
    result, resumo = LeitorEditalCrew(DescontoRealState()).analisar(
        [{"pagina": 1, "texto": "Imóvel ocupado"}]
    )
    assert calls == ["leitor_edital", "sintetizador_dossie"]
    assert result["campos"]["ocupado"] == "sim" and resumo == "Resumo"


def test_crew_modelos_reais_configurados(monkeypatch):
    from types import SimpleNamespace

    from crewai import Crew

    monkeypatch.setenv("GROQ_API_KEY", "mock")
    monkeypatch.setenv("GROQ_MODEL_FORTE", "groq/llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_MODEL_RAPIDO", "groq/llama-3.1-8b-instant")
    models = []

    def mocked(self, inputs):
        models.append(self.agents[0].llm.model)
        if len(models) == 1:
            return SimpleNamespace(
                pydantic=AnaliseEdital(
                    ocupado="sim", citacoes={"ocupado": {"pagina": 1, "trecho": "Imóvel ocupado"}}
                ),
                raw="",
            )
        return SimpleNamespace(raw="Resumo fictício")

    monkeypatch.setattr(Crew, "kickoff", mocked)
    result, resumo = LeitorEditalCrew(DescontoRealState()).analisar(
        [{"pagina": 1, "texto": "Imóvel ocupado"}]
    )
    assert models == ["groq/llama-3.3-70b-versatile", "groq/llama-3.1-8b-instant"]
    assert result["campos"]["ocupado"] == "sim"
    assert resumo == "Resumo fictício"
