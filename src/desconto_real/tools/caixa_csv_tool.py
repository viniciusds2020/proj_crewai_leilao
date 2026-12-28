import csv
import hashlib
import io
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from crewai.tools import BaseTool

from desconto_real import settings
from desconto_real.domain.normalizador import (
    chave,
    desconto,
    dinheiro,
    financiamento_caixa,
    modalidade,
    tipo_area_descricao,
)

UFS = set("AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split())
FIXTURE = settings.ROOT / "tests/fixtures/caixa_rj.csv"
UA = "DescontoReal-MVP/0.1 (coleta informativa; uma vez ao dia)"
CAIXA_BUSCA_URL = "https://venda-imoveis.caixa.gov.br/sistema/busca-imovel.asp"
CAIXA_DOWNLOAD_URL = "https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp"


def parse_csv(raw, uf):
    try:
        texto = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = raw.decode("latin-1")
    rows = list(csv.reader(io.StringIO(texto), delimiter=";"))
    header = next(
        (
            i
            for i, r in enumerate(rows)
            if any("imovel" in chave(c) and ("numero" in chave(c) or "n" == chave(c)[:1]) for c in r)
            and any("avaliacao" in chave(c) for c in r)
        ),
        None,
    )
    if header is None:
        raise ValueError("Cabeçalho Caixa não encontrado")
    names = [chave(c) for c in rows[header]]
    result = []
    for row in rows[header + 1 :]:
        if not any(row):
            continue
        if len(row) != len(names):
            raise ValueError("Linha CSV com número de colunas divergente")
        d = dict(zip(names, row))

        def get(*keys):
            return next((d[k].strip() for k in keys if k in d and d[k].strip()), "")

        numero = get("numerodoimovel", "nimovel", "ndoimovel", "nodoimovel", "numeroimovel", "imovel")
        preco, aval = (
            dinheiro(get("preco", "precominimo", "precominimodevenda", "valordevenda")),
            dinheiro(get("valordeavaliacao", "avaliacao")),
        )
        if not numero or preco is None:
            raise ValueError("Linha sem imóvel ou preço válido")
        row_uf = get("uf") or uf
        if row_uf.upper() != uf:
            raise ValueError("UF divergente")
        tipo_desc, area_desc = tipo_area_descricao(get("descricao"))
        result.append(
            dict(
                numero_caixa=numero,
                uf=uf,
                cidade=get("cidade", "municipio").title(),
                bairro=get("bairro").title(),
                endereco=get("endereco"),
                tipo=get("tipo") or tipo_desc,
                area_m2=dinheiro(get("area", "aream2")) or area_desc,
                financiamento_caixa=financiamento_caixa(get("financiamento")),
                modalidade=modalidade(get("modalidadedevenda", "modalidade")),
                preco_minimo=preco,
                avaliacao=aval,
                desconto_vitrine=desconto(preco, aval),
                url_origem=get("link", "linkdeacesso", "urlorigem"),
                url_pdf=get("linkdoedital", "edital", "urlpdf"),
            )
        )
    if not result or len({r["numero_caixa"] for r in result}) != len(result):
        raise ValueError("Lista vazia ou duplicada")
    return result


def coletar_csv(uf):
    if uf not in UFS:
        raise ValueError("UF inválida")
    demo = os.getenv("DEMO_MODE", "true").lower() == "true"
    if demo:
        if uf != "RJ":
            raise ValueError("Fixture disponível apenas para RJ")
        raw, url = FIXTURE.read_bytes(), "fixture:caixa_rj.csv"
    elif arquivo := os.getenv("CAIXA_CSV_FILE", "").strip():
        arquivo = Path(arquivo.format(uf=uf))
        raw = arquivo.read_bytes()
        url = f"{CAIXA_DOWNLOAD_URL}#importacao-manual-{uf}"
    else:
        url = os.getenv(
            "CAIXA_CSV_URL", "https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_{uf}.csv"
        ).format(uf=uf)
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != "venda-imoveis.caixa.gov.br"
            or parts.port not in (None, 443)
        ):
            raise ValueError("URL Caixa não permitida")
        response = httpx.get(url, headers={"User-Agent": UA}, timeout=30, follow_redirects=False)
        response.raise_for_status()
        raw = response.content
    hash_arquivo = hashlib.sha256(raw).hexdigest()
    rows = parse_csv(raw, uf)
    if not demo and any(row["numero_caixa"].startswith("DEMO-") for row in rows):
        raise ValueError("Fixture demonstrativa não pode ser importada como fonte oficial")
    cache = settings.DATA / "csv"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{hash_arquivo}.csv").write_bytes(raw)
    return url, hash_arquivo, demo, rows


class CaixaListaImoveisTool(BaseTool):
    name: str = "Lista oficial Caixa"
    description: str = "Coleta CSV por UF e normaliza registros."

    def _run(self, uf: str = "RJ"):
        return coletar_csv(uf)
