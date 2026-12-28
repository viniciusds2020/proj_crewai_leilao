"""Descobre somente o edital explicitamente anunciado pela página oficial do imóvel."""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin

from desconto_real.domain.normalizador import chave
from desconto_real.tools.caixa_http import baixar, validar_url

EXIBE_DOC = re.compile(r"""^\s*(?:javascript:\s*)?ExibeDoc\(\s*(['"])([^'"]+)\1\s*\)\s*;?\s*$""", re.I)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.current = [dict(attrs), []]

    def handle_data(self, data):
        if self.current:
            self.current[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.current:
            self.links.append(self.current)
            self.current = None


def validar_detalhe(url, numero):
    p = validar_url(url, host_exato=True)
    params = {k.lower(): v for k, v in parse_qs(p.query).items()}
    if p.path.lower() != "/sistema/detalhe-imovel.asp" or params.get("hdnimovel") != [str(numero)]:
        raise ValueError("URL de detalhe não corresponde ao imóvel")


def extrair_url_edital(html: bytes, detalhe_url: str):
    try:
        decoded = html.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = html.decode("latin-1")
    parser = _Links()
    parser.feed(decoded)
    urls = set()
    for attrs, texts in parser.links:
        label = chave(" ".join(texts))
        if "edital" not in label or "matricula" in label:
            continue
        href = attrs.get("href") or ""
        match = EXIBE_DOC.fullmatch(attrs.get("onclick") or "")
        if match:
            href = match.group(2)
        if not href or href == "#":
            continue
        absolute = urljoin(detalhe_url, href)
        try:
            p = validar_url(absolute, host_exato=True)
        except ValueError:
            continue
        # A Caixa publicou este mecanismo no detalhe verificado: /editais/*.PDF.
        # Não inferir nomes, não seguir leiloeiros externos nem executar JavaScript.
        if p.path.lower().startswith("/editais/") and p.path.lower().endswith(".pdf"):
            urls.add(absolute)
    if len(urls) > 1:
        raise ValueError("Múltiplos editais possíveis; revisão necessária")
    return next(iter(urls), None)


def descobrir_edital(detalhe_url, numero, *, client=None):
    validar_detalhe(detalhe_url, numero)
    html = baixar(detalhe_url, 2_000_000, host_exato=True, client=client)
    return extrair_url_edital(html, detalhe_url)
