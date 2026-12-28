import pytest


@pytest.fixture(autouse=True)
def ambiente_isolado(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("CAIXA_CSV_FILE", "")
    monkeypatch.setenv("EDITAL_DESCOBERTA_ENABLED", "false")
    monkeypatch.setenv("CAIXA_INTERVALO_SEGUNDOS", "0")
    monkeypatch.setenv("EDITAL_CACHE_DIR", str(tmp_path / "pdf"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/isolado.db")
