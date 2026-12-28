from decimal import Decimal

from desconto_real.domain.precificador import precificar


def test_calculo():
    p = precificar(150000, 300000, "2º leilão SFI", "Niterói")
    assert p["custo_total"] == Decimal("178950")
    assert p["desconto_liquido"] == 0.4035


def test_venda_direta_negativa():
    p = precificar(295000, 300000, "venda direta online", "Rio De Janeiro")
    assert p["comissao"] == 0 and p["desconto_liquido"] < 0


def test_edital_prevalece():
    p = precificar(
        100000,
        200000,
        "1º leilão SFI",
        "Niterói",
        {"ocupado": "não", "debitos_responsavel": "banco", "comissao_pct": 0},
    )
    assert p["debitos"] == p["desocupacao"] == p["comissao"] == 0
