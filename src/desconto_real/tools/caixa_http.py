"""I/O oficial limitado; sem redirecionamentos ou navegação por JavaScript."""

import os
import threading
import time
from urllib.parse import urlsplit

import httpx

CAIXA_HOST = "venda-imoveis.caixa.gov.br"
UA = "DescontoReal/0.2 (consulta informativa de fontes oficiais)"
LOCK = threading.Lock()
_LAST = 0.0


def validar_url(url: str, *, host_exato=False):
    p = urlsplit(url)
    hostname = p.hostname or ""
    approved = (
        hostname == CAIXA_HOST
        if host_exato
        else (hostname == "caixa.gov.br" or hostname.endswith(".caixa.gov.br"))
    )
    if (
        p.scheme != "https"
        or not approved
        or p.port not in (None, 443)
        or p.username is not None
        or p.password is not None
        or p.fragment
    ):
        raise ValueError("URL Caixa não autorizada")
    return p


def baixar(url: str, max_bytes: int, *, host_exato=False, client=None):
    """Uma requisição limitada, sem seguir redirect; retry fica para a próxima coleta."""
    global _LAST
    validar_url(url, host_exato=host_exato)
    intervalo = max(0.0, float(os.getenv("CAIXA_INTERVALO_SEGUNDOS", "1")))
    with LOCK:
        time.sleep(max(0, intervalo - (time.monotonic() - _LAST)))
        _LAST = time.monotonic()
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=False)
    try:
        with client.stream("GET", url, headers={"User-Agent": UA}, timeout=30, follow_redirects=False) as r:
            r.raise_for_status()
            if r.headers.get("Content-Length", "").isdigit() and int(r.headers["Content-Length"]) > max_bytes:
                raise ValueError("Resposta excede limite")
            data = bytearray()
            for chunk in r.iter_bytes():
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("Resposta excede limite")
            return bytes(data)
    finally:
        if own:
            client.close()
