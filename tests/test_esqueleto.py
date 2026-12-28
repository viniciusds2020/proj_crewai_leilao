from fastapi.testclient import TestClient

from desconto_real.web.app import app


def test_saude():
    assert TestClient(app).get("/api/saude").json()["status"] == "ok"


def test_flow():
    from desconto_real.flows.desconto_real_flow import DescontoRealFlow

    flow = DescontoRealFlow()
    flow.kickoff(inputs={"uf": "RJ"})
    assert flow.state.uf == "RJ"
