import base64
import hmac
import os
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from desconto_real import settings  # noqa: F401
from desconto_real.db.models import (
    AnaliseEdital,
    ChamadaLLM,
    Coleta,
    Dossie,
    Edital,
    EventoEdital,
    ExecucaoFlow,
    Imovel,
    Precificacao,
    now,
)
from desconto_real.db.repository import session, upsert
from desconto_real.domain.alertas import alertas
from desconto_real.domain.normalizador import chave
from desconto_real.domain.precificador import precificar
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.tools.caixa_csv_tool import UFS

app = FastAPI(title="Desconto Real")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
AVISO = "Estimativa informativa. Confira edital e matrícula. Não é recomendação de investimento."


def moeda(v):
    if v is None:
        return "—"
    return "R$ " + f"{v:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def pct(v):
    return "—" if v is None else f"{100 * v:.1f}%".replace(".", ",")


templates.env.filters.update(moeda=moeda, pct=pct)


def admin(request: Request, authorization: str | None = Header(default=None)):
    token = os.getenv("ADMIN_TOKEN", "")
    candidate = ""
    basic = False
    if authorization:
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() == "bearer":
            candidate = credentials
        elif scheme.lower() == "basic":
            try:
                candidate = base64.b64decode(credentials).decode().partition(":")[2]
                basic = True
            except Exception:
                pass
    if not token or not hmac.compare_digest(token.encode(), candidate.encode()):
        raise HTTPException(
            401, "Administrador não autorizado", headers={"WWW-Authenticate": 'Basic realm="Desconto Real"'}
        )
    if basic and request.method != "GET" and request.headers.get("X-Admin-Action") != "1":
        raise HTTPException(403, "Cabeçalho de proteção obrigatório")


def serial(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


def detalhe(db, item):
    p = db.scalar(select(Precificacao).where(Precificacao.imovel_id == item.id))
    a = db.scalar(select(AnaliseEdital).where(AnaliseEdital.imovel_id == item.id))
    d = db.scalar(select(Dossie).where(Dossie.imovel_id == item.id))
    e = db.scalar(select(Edital).where(Edital.imovel_id == item.id))
    aprovado = bool(a and a.citacoes and d and d.status == "aprovado")
    fields = a.campos if aprovado else {}
    price = (
        serial(p)
        if p
        else precificar(item.preco_minimo, item.avaliacao, item.modalidade, item.cidade, fields)
    )
    info = serial(item)
    link = urlsplit(info["url_origem"])
    if link.scheme != "https" or not (
        link.hostname == "caixa.gov.br" or (link.hostname or "").endswith(".caixa.gov.br")
    ):
        info["url_origem"] = "https://venda-imoveis.caixa.gov.br/sistema/busca-imovel.asp"
    return dict(
        imovel=info,
        precificacao=price,
        analisado=aprovado,
        campos=fields,
        citacoes=a.citacoes if aprovado else {},
        edital_status=e.status if e else "indisponivel",
        edital_url=e.url_pdf if e and e.url_pdf and e.status in ("ok", "sem_texto") else None,
        edital_hash=e.documento_hash if e else None,
        alertas=alertas(price, fields, aprovado),
        aviso=AVISO,
    )


def feed(
    uf="RJ",
    cidade="",
    modalidade="",
    preco_min: float = 0,
    preco_max: float = 1e12,
    desconto_min: float | None = None,
    edital_lido: bool = False,
    page: int = 1,
    limit: int = 100,
):
    with session() as db:
        demo = os.getenv("DEMO_MODE", "true").lower() == "true"
        query = (
            select(Imovel)
            .join(Precificacao, Precificacao.imovel_id == Imovel.id)
            .where(
                Imovel.uf == uf.upper(),
                Imovel.status == "ativo",
                Imovel.demo == demo,
                Imovel.avaliacao > 0,
                Imovel.preco_minimo >= preco_min,
                Imovel.preco_minimo <= preco_max,
            )
        )
        if desconto_min is not None:
            query = query.where(Precificacao.desconto_liquido >= desconto_min / 100)
        if cidade.strip():
            # São poucas cidades distintas por UF; normalização independente do dialeto SQL.
            nomes = db.scalars(select(Imovel.cidade).where(Imovel.uf == uf.upper()).distinct())
            correspondencias = [nome for nome in nomes if chave(nome) == chave(cidade)]
            query = query.where(Imovel.cidade.in_(correspondencias))
        if modalidade:
            query = query.where(Imovel.modalidade == modalidade)
        if edital_lido:
            query = query.join(Dossie, Dossie.imovel_id == Imovel.id).where(Dossie.status == "aprovado")
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        query = (
            query.order_by(Precificacao.desconto_liquido.desc(), Imovel.id)
            .offset((page - 1) * limit)
            .limit(limit)
        )
        result = [detalhe(db, i) for i in db.scalars(query)]
        return [r for r in result if r["analisado"] or not edital_lido], total


@app.get("/api/imoveis")
def api_feed(
    response: Response,
    uf: str = "RJ",
    cidade: str = "",
    modalidade: str = "",
    preco_min: float = 0,
    preco_max: float = 1e12,
    desconto_min: float | None = None,
    edital_lido: bool = False,
    page: int = Query(1, ge=1),
    limit: int = Query(100, ge=1, le=500),
):
    rows, total = feed(uf, cidade, modalidade, preco_min, preco_max, desconto_min, edital_lido, page, limit)
    response.headers["X-Total-Count"] = str(total)
    return rows


@app.get("/")
def home(
    request: Request,
    uf: str = "RJ",
    cidade: str = "",
    modalidade: str = "",
    preco_min: float = 0,
    preco_max: float = 1e12,
    desconto_min: str = "",
    edital_lido: bool = False,
    page: int = Query(1, ge=1),
):
    try:
        desconto = float(desconto_min) if desconto_min.strip() else None
    except ValueError:
        raise HTTPException(422, "Desconto inválido") from None
    limit = 30
    rows, total = feed(uf, cidade, modalidade, preco_min, preco_max, desconto, edital_lido, page, limit)
    return templates.TemplateResponse(
        request=request,
        name="feed.html",
        context={
            "rows": rows,
            "aviso": AVISO,
            "demo": os.getenv("DEMO_MODE", "true").lower() == "true",
            "uf": uf,
            "cidade": cidade,
            "modalidade": modalidade,
            "preco_min": preco_min,
            "preco_max": preco_max,
            "desconto_min": desconto_min,
            "edital_lido": edital_lido,
            "page": page,
            "total": total,
            "prev_link": request.url.include_query_params(page=page - 1) if page > 1 else None,
            "next_link": request.url.include_query_params(page=page + 1) if page * limit < total else None,
        },
    )


def buscar(db, numero):
    i = db.scalar(select(Imovel).where(Imovel.numero_caixa == numero))
    if not i:
        raise HTTPException(404, "Imóvel não encontrado")
    return i


@app.get("/api/imoveis/{numero}")
def api_imovel(numero: str):
    with session() as db:
        return detalhe(db, buscar(db, numero))


@app.get("/imovel/{numero}")
def imovel(request: Request, numero: str):
    return templates.TemplateResponse(
        request=request, name="imovel.html", context={"r": api_imovel(numero), "aviso": AVISO}
    )


class Simulacao(BaseModel):
    lance: Decimal = Field(ge=0, le=1_000_000_000)


@app.post("/api/imoveis/{numero}/simular")
def simular(numero: str, data: Simulacao):
    with session() as db:
        item = buscar(db, numero)
        d = detalhe(db, item)
        return precificar(data.lance, item.avaliacao, item.modalidade, item.cidade, d["campos"])


@app.get("/imovel/{numero}/simular", response_class=HTMLResponse)
def simular_html(request: Request, numero: str, lance: Decimal):
    return templates.TemplateResponse(
        request=request, name="custos.html", context={"p": simular(numero, Simulacao(lance=lance))}
    )


class ColetaInput(BaseModel):
    uf: str = "RJ"


def run_flow(uf, execucao_id):
    try:
        DescontoRealFlow().kickoff(inputs={"uf": uf, "execucao_id": execucao_id})
    except Exception as exc:
        with session() as db:
            run = db.get(ExecucaoFlow, execucao_id)
            if run:
                run.sucesso = False
                run.erro = type(exc).__name__
                run.terminada_em = now()
                db.commit()


@app.post("/api/admin/coletar", dependencies=[Depends(admin)], status_code=202)
def coletar(data: ColetaInput, background_tasks: BackgroundTasks):
    uf = data.uf.upper()
    if uf not in UFS:
        raise HTTPException(422, "UF inválida")
    id_ = str(uuid.uuid4())
    with session() as db:
        db.add(ExecucaoFlow(id=id_, inputs={"uf": uf}, estado_final={"etapa": "fila"}))
        db.commit()
    background_tasks.add_task(run_flow, uf, id_)
    return {"id": id_, "status": "fila"}


@app.get("/api/admin/execucoes/{id_}", dependencies=[Depends(admin)])
def execucao(id_: str):
    with session() as db:
        r = db.get(ExecucaoFlow, id_)
        if not r:
            raise HTTPException(404, "Execução não encontrada")
        eventos = list(
            db.scalars(select(EventoEdital).where(EventoEdital.execucao_id == id_).order_by(EventoEdital.id))
        )
        llm = list(
            db.scalars(select(ChamadaLLM).where(ChamadaLLM.execucao_id == id_).order_by(ChamadaLLM.id))
        )
        return {
            **serial(r),
            "eventos_editais": [serial(e) for e in eventos],
            "chamadas_llm": [serial(chamada) for chamada in llm],
        }


@app.get("/admin", dependencies=[Depends(admin)])
def painel_admin(request: Request):
    with session() as db:
        rows = []
        for d, i, a in db.execute(
            select(Dossie, Imovel, AnaliseEdital)
            .join(Imovel, Imovel.id == Dossie.imovel_id)
            .join(AnaliseEdital, AnaliseEdital.imovel_id == Imovel.id)
        ):
            e = db.scalar(select(Edital).where(Edital.imovel_id == i.id))
            rows.append({"d": serial(d), "i": serial(i), "a": serial(a), "e": serial(e) if e else {}})
        runs = [
            serial(r)
            for r in db.scalars(select(ExecucaoFlow).order_by(ExecucaoFlow.iniciada_em.desc()).limit(30))
        ]
        return templates.TemplateResponse(
            request=request, name="admin.html", context={"rows": rows, "runs": runs, "aviso": AVISO}
        )


@app.post("/api/admin/dossies/{numero}/{acao}", dependencies=[Depends(admin)])
def revisar(numero: str, acao: str):
    if acao not in ("aprovar", "rejeitar"):
        raise HTTPException(422, "Ação não reconhecida")
    with session() as db:
        item = buscar(db, numero)
        d = db.scalar(select(Dossie).where(Dossie.imovel_id == item.id))
        a = db.scalar(select(AnaliseEdital).where(AnaliseEdital.imovel_id == item.id))
        if not d or not a:
            raise HTTPException(404, "Dossiê não existe")
        if acao == "aprovar" and not a.citacoes:
            raise HTTPException(409, "Sem extração citada para aprovar")
        d.status = "aprovado" if acao == "aprovar" else "rejeitado"
        d.aprovado_em = now() if acao == "aprovar" else None
        p = precificar(
            item.preco_minimo,
            item.avaliacao,
            item.modalidade,
            item.cidade,
            a.campos if acao == "aprovar" else {},
        )
        upsert(db, Precificacao, "imovel_id", item.id, **p, calculada_em=now())
        db.commit()
        return {"status": d.status}


@app.get("/api/saude")
def saude():
    with session() as db:
        latest = db.scalar(select(Coleta).order_by(Coleta.executada_em.desc()).limit(1))
        run = db.scalar(select(ExecucaoFlow).order_by(ExecucaoFlow.iniciada_em.desc()).limit(1))
        items = list(db.scalars(select(Imovel)))
        return {
            "status": "ok",
            "ultima_coleta": serial(latest) if latest else None,
            "ultima_execucao": serial(run) if run else None,
            "ativos": sum(i.status == "ativo" for i in items),
            "encerrados": sum(i.status == "encerrado" for i in items),
        }


@app.get("/sobre")
def sobre(request: Request):
    return templates.TemplateResponse(request=request, name="sobre.html", context={"aviso": AVISO})
