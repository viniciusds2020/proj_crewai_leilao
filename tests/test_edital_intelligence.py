import hashlib
from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import select

from desconto_real.crews.leitor_edital_crew import AnaliseEdital, validar
from desconto_real.db.models import Dossie, Edital, EventoEdital, Imovel
from desconto_real.db.repository import session, upsert
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.tools import edital_discovery, edital_pdf_tool
from desconto_real.tools.caixa_http import baixar

DETAIL = "https://venda-imoveis.caixa.gov.br/sistema/detalhe-imovel.asp?hdnimovel=9999999000001"
PDF = "https://venda-imoveis.caixa.gov.br/editais/ELTESTE.PDF"
HTML = b"""<a href="#" onclick="javascript:ExibeDoc('/matriculas/NAO.PDF')">Baixar matricula</a>
<a href="#" onclick="javascript:ExibeDoc('/editais/ELTESTE.PDF')"><strong>Baixar edital e anexos</strong></a>"""


def pdf_bytes(text="Ocupado"):
    w = PdfWriter()
    page = w.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 60 700 Td ({text}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = w._add_object(stream)
    buffer = BytesIO()
    w.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def fake_caixa(monkeypatch, tmp_path):
    monkeypatch.setenv("CAIXA_INTERVALO_SEGUNDOS", "0")
    monkeypatch.setenv("EDITAL_CACHE_DIR", str(tmp_path / "pdf"))
    monkeypatch.setenv("EDITAL_CACHE_TTL_SEGUNDOS", "86400")
    calls = []

    def handler(r):
        calls.append(str(r.url))
        if str(r.url) == DETAIL:
            return httpx.Response(200, content=HTML)
        if str(r.url) == PDF:
            return httpx.Response(200, content=pdf_bytes())
        raise AssertionError(f"URL não prevista: {r.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        yield client, calls


def test_discovery_cache(fake_caixa):
    client, calls = fake_caixa
    assert edital_discovery.descobrir_edital(DETAIL, "9999999000001", client=client) == PDF
    d1 = edital_pdf_tool.carregar_documento(PDF, client=client)
    d2 = edital_pdf_tool.carregar_documento(PDF, client=client)
    assert d1.paginas[0]["texto"] == "Ocupado"
    assert not d1.cache_hit and d2.cache_hit
    assert d1.sha256 == d2.sha256
    assert calls == [DETAIL, PDF]


def test_link_malicioso_e_matricula():
    html = b"""<a href="https://attacker.invalid/editais/x.pdf">Baixar edital</a>
<a href="/editais/matricula.pdf">Baixar matricula</a>
<a href="#" onclick="ExibeDoc('/editais/x.pdf');alert(1)">Baixar edital</a>"""
    assert edital_discovery.extrair_url_edital(html, DETAIL) is None


def test_multiplos_links_e_identidade():
    with pytest.raises(ValueError, match="Múltiplos"):
        edital_discovery.extrair_url_edital(HTML + b'<a href="/editais/other.pdf">Edital</a>', DETAIL)
    with pytest.raises(ValueError, match="não corresponde"):
        edital_discovery.validar_detalhe(DETAIL, "9999999000002")


def test_sem_redirect_ou_resposta_grande(monkeypatch):
    monkeypatch.setenv("CAIXA_INTERVALO_SEGUNDOS", "0")
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"location": "https://attacker.invalid/a"})
        )
    ) as client:
        with pytest.raises(httpx.HTTPStatusError):
            baixar(PDF, 100, client=client)
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"x" * 101))
    ) as client:
        with pytest.raises(ValueError, match="limite"):
            baixar(PDF, 100, client=client)


def test_escopo_e_citacao():
    pages = [{"pagina": 1, "texto": "Imóvel 9999999000002 ocupado. Todos os imóveis têm comissão de 5%."}]
    a = AnaliseEdital(
        ocupado="sim",
        comissao_pct=5,
        citacoes={
            "ocupado": {"pagina": 1, "trecho": "Imóvel 9999999000002 ocupado."},
            "comissao_pct": {"pagina": 1, "trecho": "Todos os imóveis têm comissão de 5%."},
        },
    )
    v = validar(a, pages, "9999999000001")
    assert v["campos"]["ocupado"] is None
    assert v["campos"]["comissao_pct"] == 5


def test_e2e_edital_real_mock(monkeypatch, tmp_path, fake_caixa):
    client, calls = fake_caixa
    arquivo = tmp_path / "manual.csv"
    arquivo.write_text(
        "Número do imóvel;UF;Cidade;Preço;Valor de avaliação;Modalidade;Link\n"
        f"9999999000001;RJ;Niteroi;100.000,00;200.000,00;Leilão SFI - Edital Único;{DETAIL}\n"
    )
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("CAIXA_CSV_FILE", str(arquivo))
    monkeypatch.setenv("EDITAL_DESCOBERTA_ENABLED", "true")
    original_discover = edital_discovery.descobrir_edital
    original_load = edital_pdf_tool.carregar_documento
    monkeypatch.setattr(
        edital_discovery, "descobrir_edital", lambda url, num: original_discover(url, num, client=client)
    )
    monkeypatch.setattr(edital_pdf_tool, "carregar_documento", lambda url: original_load(url, client=client))
    f = DescontoRealFlow()
    f.kickoff(inputs={"uf": "RJ"})
    assert f.state.documentos == {"ok": 1, "links_encontrados": 1}
    with session() as db:
        e = db.scalar(select(Edital))
        assert e.documento_hash and e.url_pdf == PDF and e.texto_extraido == []
        assert db.scalar(select(EventoEdital)).status == "ok"
        assert db.scalar(select(Dossie)).status == "rascunho"
        imovel = db.scalar(select(Imovel))
        from desconto_real.db.models import AnaliseEdital

        upsert(
            db,
            AnaliseEdital,
            "imovel_id",
            imovel.id,
            campos={"ocupado": "sim"},
            citacoes={"ocupado": {"pagina": 1, "trecho": "Ocupado"}},
            modelo_llm="mock",
        )
        db.scalar(select(Dossie)).status = "aprovado"
        db.commit()
    # Mesmo hash: mantém aprovação, sem repagar a Crew.
    f2 = DescontoRealFlow()
    f2.kickoff(inputs={"uf": "RJ"})
    assert f2.state.documentos["cache_hits"] == 1
    with session() as db:
        assert db.scalar(select(Dossie)).status == "aprovado"
        assert len(list(db.scalars(select(EventoEdital)))) == 2
    # Mudança documentada invalida decisão anterior, mesmo sem chave Groq.
    raw = pdf_bytes("Nova versao")
    monkeypatch.setattr(
        edital_pdf_tool,
        "carregar_documento",
        lambda url: edital_pdf_tool.Documento(
            [{"pagina": 1, "texto": "Nova versao"}], hashlib.sha256(raw).hexdigest(), len(raw), False
        ),
    )
    f3 = DescontoRealFlow()
    f3.kickoff(inputs={"uf": "RJ"})
    with session() as db:
        assert db.scalar(select(Dossie)).status == "rascunho"
    assert calls.count(PDF) == 1


def test_csv_automatico_mock(monkeypatch):
    from desconto_real.tools import caixa_csv_tool

    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("CAIXA_CSV_FILE", "")
    raw = (
        f"Número do imóvel;UF;Cidade;Preço;Valor de avaliação;Link\n"
        f"9999999000001;RJ;Niteroi;100.000,00;200.000,00;{DETAIL}\n"
    ).encode()
    seen = []

    def mock(url, limit, **kwargs):
        seen.append(url)
        return raw

    monkeypatch.setattr(caixa_csv_tool, "baixar", mock)
    url, digest, demo, rows = caixa_csv_tool.coletar_csv("RJ")
    assert seen == [url] and url.endswith("Lista_imoveis_RJ.csv") and not demo
    assert digest == hashlib.sha256(raw).hexdigest() and len(rows) == 1


def test_rotacao_sem_fome():
    from types import SimpleNamespace

    from desconto_real.flows.desconto_real_flow import selecionar_candidatos

    items = [
        SimpleNamespace(id=1, avaliacao=100, desconto_vitrine=0.8),
        SimpleNamespace(id=2, avaliacao=100, desconto_vitrine=0.6),
    ]
    assert selecionar_candidatos(items, 1) == ([1], 2)
    assert selecionar_candidatos(items, 1, {1: "2026-12-28T08:00:00"}) == ([2], 2)


def test_dia_local_agendamento(monkeypatch):
    from datetime import datetime, timezone

    from desconto_real.db.models import Coleta
    from desconto_real.main import coleta_ja_executada

    monkeypatch.setenv("DEMO_MODE", "false")
    with session() as db:
        db.add(
            Coleta(
                uf="RJ",
                url="fixture:caixa_rj.csv",
                hash_arquivo="1",
                qtd_imoveis=3,
                executada_em=datetime(2026, 12, 29, 1, tzinfo=timezone.utc),
            )
        )
        db.commit()
    agora = datetime(2026, 12, 28, 23, tzinfo=timezone.utc)
    assert not coleta_ja_executada("RJ", agora)
    with session() as db:
        db.add(
            Coleta(
                uf="RJ",
                url="https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_RJ.csv",
                hash_arquivo="2",
                qtd_imoveis=3,
                executada_em=datetime(2026, 12, 29, 1, tzinfo=timezone.utc),
            )
        )
        db.commit()
    assert coleta_ja_executada("RJ", agora)


def test_redacao_identificadores():
    from desconto_real.crews.leitor_edital_crew import redigir_texto

    txt = redigir_texto("CPF 000.000.000-00, contato exemplo@example.invalid, bem 9999999000001.")
    assert "000.000.000-00" not in txt and "exemplo@example.invalid" not in txt
    assert "9999999000001" in txt
