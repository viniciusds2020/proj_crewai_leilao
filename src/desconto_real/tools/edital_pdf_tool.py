from io import BytesIO
from urllib.parse import urlsplit

import httpx
from crewai.tools import BaseTool
from pypdf import PdfReader

from desconto_real.tools.caixa_csv_tool import UA


def baixar_pdf(url):
    if not url:
        return []
    p = urlsplit(url)
    host = p.hostname or ""
    if (
        p.scheme != "https"
        or not (host == "caixa.gov.br" or host.endswith(".caixa.gov.br"))
        or p.port not in (None, 443)
        or p.username
    ):
        raise ValueError("Domínio de edital não autorizado")
    with httpx.stream("GET", url, headers={"User-Agent": UA}, timeout=20, follow_redirects=False) as r:
        r.raise_for_status()
        data = bytearray()
        for chunk in r.iter_bytes():
            data.extend(chunk)
            if len(data) > 15_000_000:
                raise ValueError("PDF excede limite")
    if not data.startswith(b"%PDF"):
        raise ValueError("Não é PDF")
    reader = PdfReader(BytesIO(data))
    if len(reader.pages) > 200:
        raise ValueError("PDF excede limite de páginas")
    return [{"pagina": n, "texto": page.extract_text() or ""} for n, page in enumerate(reader.pages, 1)]


class EditalPdfTool(BaseTool):
    name: str = "Consulta de página de edital"
    description: str = "Consulta somente texto da página pré-carregada pelo Flow; sem rede."
    paginas: list[dict] = []

    def _run(self, pagina: int):
        return next((p["texto"] for p in self.paginas if p["pagina"] == pagina), "Página indisponível")
