import hashlib
import os
import tempfile
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from crewai.tools import BaseTool
from pypdf import PdfReader

from desconto_real import settings
from desconto_real.tools.caixa_http import baixar, validar_url

MAX_PDF_BYTES = 15_000_000


@dataclass(frozen=True)
class Documento:
    paginas: list[dict]
    sha256: str
    bytes_pdf: int
    cache_hit: bool


def texto_pdf(data):
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF"):
        raise ValueError("Não é PDF válido ou excede limite")
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted or len(reader.pages) > 200:
        raise ValueError("PDF protegido ou excede limite de páginas")
    return [{"pagina": n, "texto": page.extract_text() or ""} for n, page in enumerate(reader.pages, 1)]


def carregar_documento(url, *, client=None):
    validar_url(url)
    ttl = max(0, int(os.getenv("EDITAL_CACHE_TTL_SEGUNDOS", "86400")))
    cache_dir = Path(os.getenv("EDITAL_CACHE_DIR", str(settings.DATA / "editais")))
    path = cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
    hit = False
    if ttl and path.is_file() and time.time() - path.stat().st_mtime < ttl:
        if path.stat().st_size <= MAX_PDF_BYTES:
            try:
                raw = path.read_bytes()
                pages = texto_pdf(raw)
                hit = True
            except Exception:
                hit = False
    if not hit:
        raw = baixar(url, MAX_PDF_BYTES, client=client)
        pages = texto_pdf(raw)
        if ttl:
            cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(dir=cache_dir, delete=False) as tmp:
                tmp.write(raw)
                name = tmp.name
            os.replace(name, path)
    return Documento(pages, hashlib.sha256(raw).hexdigest(), len(raw), hit)


def baixar_pdf(url):
    return carregar_documento(url).paginas if url else []


class EditalPdfTool(BaseTool):
    name: str = "Consulta de página de edital"
    description: str = "Consulta somente texto da página pré-carregada pelo Flow; sem rede."
    paginas: list[dict] = []

    def _run(self, pagina: int):
        return next((p["texto"] for p in self.paginas if p["pagina"] == pagina), "Página indisponível")
