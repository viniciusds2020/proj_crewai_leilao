import base64
import hmac
import os
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import defer

from desconto_real import settings  # noqa: F401
from desconto_real.crews.consultor_crew import ia_disponivel, planejar
from desconto_real.db.models import (
    AnaliseEdital,
    ChamadaLLM,
    Coleta,
    Dossie,
    Edital,
    EntregaMonitor,
    EventoEdital,
    ExecucaoFlow,
    Favorito,
    HistoricoImovel,
    Imovel,
    Precificacao,
    RegraMonitor,
    now,
)
from desconto_real.db.repository import session, upsert
from desconto_real.domain.alertas import alertas
from desconto_real.domain.avaliacao import AmostraExterna, estimar, ler_amostra_csv
from desconto_real.domain.investimento import PremissasInvestimento, simular_investimento
from desconto_real.domain.normalizador import chave
from desconto_real.domain.precificador import precificar
from desconto_real.domain.risco import avaliar_risco
from desconto_real.flows.desconto_real_flow import DescontoRealFlow
from desconto_real.services.monitoramento import ROTULOS, RegraInput, email_habilitado, modo_demo
from desconto_real.tools.caixa_csv_tool import UFS
from desconto_real.web.assistente import PerguntaChat, PlanoConsulta, executar, rotear_local
from desconto_real.web.mercado import Filtros, resumo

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
    return montar_detalhe(item, p, a, d, e)


def montar_detalhe(item, p, a, d, e):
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
        risco=avaliar_risco(price, fields, a.citacoes if aprovado else {}, aprovado),
        aprovado_em=d.aprovado_em if aprovado else None,
        modelo_llm=a.modelo_llm if aprovado else None,
        resumo_dossie=d.resumo if aprovado else None,
        edital_paginas=e.qtd_paginas if e else None,
        aviso=AVISO,
    )


def mercado(f: Filtros):
    with session() as db:
        demo = os.getenv("DEMO_MODE", "true").lower() == "true"
        query = (
            select(Imovel, Precificacao, AnaliseEdital, Dossie, Edital)
            .options(defer(Edital.texto_extraido))
            .join(Precificacao, Precificacao.imovel_id == Imovel.id)
            .outerjoin(AnaliseEdital, AnaliseEdital.imovel_id == Imovel.id)
            .outerjoin(Dossie, Dossie.imovel_id == Imovel.id)
            .outerjoin(Edital, Edital.imovel_id == Imovel.id)
            .where(Imovel.uf == f.uf, Imovel.status == "ativo", Imovel.demo == demo, Imovel.avaliacao > 0)
        )
        for valor, coluna, minimo in (
            (f.preco_min, Imovel.preco_minimo, True),
            (f.preco_max, Imovel.preco_minimo, False),
            (f.area_min, Imovel.area_m2, True),
            (f.area_max, Imovel.area_m2, False),
            (None if f.desconto_min is None else f.desconto_min / 100, Precificacao.desconto_liquido, True),
        ):
            if valor is not None:
                query = query.where(coluna >= valor if minimo else coluna <= valor)
        if f.modalidade:
            query = query.where(Imovel.modalidade == f.modalidade)
        if f.financiamento:
            query = query.where(
                Imovel.financiamento_caixa.is_(
                    {"sim": True, "nao": False, "desconhecido": None}[f.financiamento]
                )
            )
        query = query.order_by(Precificacao.desconto_liquido.desc().nulls_last(), Imovel.id)
        result = []
        for i, p, a, d, e in db.execute(query):
            if any(
                valor.strip() and chave(getattr(i, campo) or "") != chave(valor)
                for campo, valor in (("cidade", f.cidade), ("bairro", f.bairro), ("tipo", f.tipo))
            ):
                continue
            r = montar_detalhe(i, p, a, d, e)
            if (f.edital_lido or f.edital == "aprovado") and not r["analisado"]:
                continue
            if f.edital in ("disponivel", "indisponivel") and bool(r["edital_url"]) != (
                f.edital == "disponivel"
            ):
                continue
            if f.risco and r["risco"]["nivel"] != f.risco:
                continue
            result.append(r)
        return result


class FeedFiltros(Filtros):
    limit: int = Field(default=100, ge=1, le=500)


@app.get("/api/imoveis")
def api_feed(response: Response, f: Annotated[FeedFiltros, Query()]):
    rows = mercado(f)
    response.headers["X-Total-Count"] = str(len(rows))
    return rows[(f.page - 1) * f.limit : f.page * f.limit]


def contexto(request, f):
    params = f.model_dump(exclude_none=True, exclude={"page"})
    query = urlencode({k: v for k, v in params.items() if v != "" and v is not False})
    return dict(
        **f.model_dump(),
        aviso=AVISO,
        demo=os.getenv("DEMO_MODE", "true").lower() == "true",
        filtros=f,
        query=query,
        rota=request.url.path,
    )


@app.get("/")
def home(request: Request, f: Annotated[Filtros, Query()]):
    rows = mercado(f)
    total = len(rows)
    limit = 30
    return templates.TemplateResponse(
        request=request,
        name="feed.html",
        context=dict(
            **contexto(request, f),
            rows=rows[(f.page - 1) * limit : f.page * limit],
            total=total,
            prev_link=request.url.include_query_params(page=f.page - 1) if f.page > 1 else None,
            next_link=request.url.include_query_params(page=f.page + 1) if f.page * limit < total else None,
        ),
    )


@app.get("/api/dashboard")
def api_dashboard(f: Annotated[Filtros, Query()]):
    return resumo(mercado(f))


@app.get("/dashboard")
def dashboard(request: Request, f: Annotated[Filtros, Query()]):
    return templates.TemplateResponse(
        request=request, name="dashboard.html", context=dict(**contexto(request, f), m=api_dashboard(f))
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


def investimento(numero, dados):
    with session() as db:
        item = buscar(db, numero)
        if item.demo != (os.getenv("DEMO_MODE", "true").lower() == "true"):
            raise HTTPException(404, "Imóvel não encontrado neste modo")
        r = detalhe(db, item)
        if not item.avaliacao or item.avaliacao <= 0:
            raise HTTPException(422, "Imóvel sem avaliação válida")
        origem_preco = (
            "Hipótese informada" if dados.preco_revenda is not None else "Avaliação Caixa (referência)"
        )
        try:
            p = PremissasInvestimento.model_validate(
                {
                    **dados.model_dump(),
                    "lance": dados.lance if dados.lance is not None else item.preco_minimo,
                    "preco_revenda": dados.preco_revenda
                    if dados.preco_revenda is not None
                    else item.avaliacao,
                }
            )
        except ValueError as exc:
            raise HTTPException(422, "Lance/revenda inválidos ou financiamento superior ao lance") from exc
        compra = precificar(p.lance, item.avaliacao, item.modalidade, item.cidade, r["campos"])
        result = simular_investimento(compra, p)
        result["origem_preco_revenda"] = origem_preco
        result["imovel"] = r["imovel"]
        result["edital_aprovado"] = r["analisado"]
        result["risco"] = r["risco"]
        result["alertas"] = []
        if dados.preco_revenda is None:
            result["alertas"].append(
                "Preço de revenda inicial usa a avaliação Caixa, não uma cotação de mercado."
            )
        if not (p.comissao_venda_pct or p.custos_venda_fixos):
            result["alertas"].append(
                "Custos de venda zerados: informe comissão, tributos e despesas aplicáveis."
            )
        if not r["analisado"]:
            result["alertas"].append("Edital não aprovado: custos de aquisição usam provisões.")
        if p.lance < item.preco_minimo:
            result["alertas"].append("Lance hipotético inferior ao mínimo anunciado; pode ser inválido.")
        if p.financiado:
            result["alertas"].append(
                "Financiamento hipotético; confirme elegibilidade, CET, seguros e indexação."
            )
            if item.financiamento_caixa is not True:
                result["alertas"].append("Financiamento não informado como aceito na lista Caixa.")
            if r["campos"].get("aceita_financiamento") is False:
                result["alertas"].append("Edital aprovado informa que não aceita financiamento.")
        if item.status != "ativo":
            result["alertas"].append("Imóvel não consta como ativo na última coleta.")
        return result


@app.post("/api/imoveis/{numero}/investimento")
def api_investimento(numero: str, dados: PremissasInvestimento):
    return JSONResponse(jsonable_encoder(investimento(numero, dados), custom_encoder={Decimal: str}))


@app.get("/imovel/{numero}/investimento", response_class=HTMLResponse)
def investimento_html(request: Request, numero: str, dados: Annotated[PremissasInvestimento, Query()]):
    r = investimento(numero, dados)
    return templates.TemplateResponse(
        request=request, name="investimento.html", context={"r": r, "aviso": AVISO}
    )


def avaliacao(numero, externos=None):
    with session() as db:
        item = buscar(db, numero)
        demo = os.getenv("DEMO_MODE", "true").lower() == "true"
        if item.demo != demo:
            raise HTTPException(404, "Imóvel não encontrado neste modo")
        r = detalhe(db, item)
        alvo = r["imovel"]
        candidatos = []
        if item.area_m2 and item.area_m2 > 0 and item.area_base:
            query = select(Imovel).where(
                Imovel.uf == item.uf,
                Imovel.demo == demo,
                Imovel.status == "ativo",
                Imovel.id != item.id,
                Imovel.area_base == item.area_base,
                Imovel.area_m2 >= item.area_m2 * Decimal(".70"),
                Imovel.area_m2 <= item.area_m2 * Decimal("1.30"),
            )
            for i in db.scalars(query):
                candidatos.append(
                    dict(
                        referencia=i.numero_caixa,
                        uf=i.uf,
                        cidade=i.cidade,
                        bairro=i.bairro,
                        tipo=i.tipo,
                        area_base=i.area_base,
                        area_m2=i.area_m2,
                        avaliacao=i.avaliacao,
                        preco_minimo=i.preco_minimo,
                        modalidade=i.modalidade,
                        data_coleta=i.ultima_coleta.date() if i.ultima_coleta else None,
                    )
                )
        custo = r["precificacao"]["custo_total"]
        benchmarks = [
            estimar(alvo, [{**c, "preco": c[campo]} for c in candidatos], fonte, custo)
            for fonte, campo in (("caixa_avaliacao", "avaliacao"), ("caixa_preco_minimo", "preco_minimo"))
        ]
        if externos is not None:
            benchmarks.append(
                estimar(alvo, [c.model_dump() for c in externos.comparaveis], externos.fonte, custo)
            )
        return dict(
            imovel=alvo,
            custo_total=custo,
            benchmarks=benchmarks,
            risco=r["risco"],
            edital_aprovado=r["analisado"],
        )


@app.get("/api/imoveis/{numero}/avaliacao")
def api_avaliacao(numero: str):
    return JSONResponse(jsonable_encoder(avaliacao(numero), custom_encoder={Decimal: str}))


@app.post("/api/imoveis/{numero}/avaliacao")
def api_avaliacao_externa(numero: str, dados: AmostraExterna):
    return JSONResponse(jsonable_encoder(avaliacao(numero, dados), custom_encoder={Decimal: str}))


@app.get("/imovel/{numero}/avaliacao", response_class=HTMLResponse)
def avaliacao_html(request: Request, numero: str):
    return templates.TemplateResponse(
        request=request, name="avaliacao.html", context={"r": avaliacao(numero), "aviso": AVISO}
    )


@app.post("/imovel/{numero}/avaliacao", response_class=HTMLResponse)
def avaliacao_externa_html(
    request: Request,
    numero: str,
    fonte: Annotated[str, Form()],
    amostra: Annotated[str, Form(max_length=200_000)],
):
    erro = None
    dados = None
    try:
        dados = ler_amostra_csv(fonte, amostra)
    except ValueError:
        erro = "CSV inválido: confira cabeçalho, formato decimal, datas ISO, referências únicas e limite de 500 linhas."
    return templates.TemplateResponse(
        request=request,
        name="avaliacao.html",
        status_code=422 if erro else 200,
        context={
            "r": avaliacao(numero, dados),
            "aviso": AVISO,
            "erro": erro,
            "fonte_externa": fonte,
            "amostra_csv": amostra,
        },
    )


def dossie_chat(numero):
    with session() as db:
        item = buscar(db, numero)
        if item.demo != (os.getenv("DEMO_MODE", "true").lower() == "true"):
            raise HTTPException(404, "Imóvel não encontrado neste modo")
        return detalhe(db, item)


def catalogo_chat():
    with session() as db:
        demo = os.getenv("DEMO_MODE", "true").lower() == "true"
        rows = db.execute(
            select(Imovel.uf, Imovel.cidade, Imovel.bairro)
            .where(Imovel.demo == demo, Imovel.status == "ativo")
            .distinct()
        )
        return [dict(uf=u, cidade=c, bairro=b) for u, c, b in rows]


@app.post("/api/assistente")
def api_assistente(dados: PerguntaChat):
    try:
        local = rotear_local(dados.pergunta, dados.contexto, catalogo_chat())
    except (ValueError, ArithmeticError):
        local = PlanoConsulta(intencao="esclarecer", filtros=dados.contexto.filtros)
    plano, modo, execucao, aviso_ia = local, "local", None, None
    if dados.usar_ia:
        plano, modo, execucao, aviso_ia = planejar(dados.pergunta, dados.contexto, local)
    # A Crew não pode selecionar números ausentes da pergunta e do contexto tipado.
    permitidos = {x.upper() for x in re.findall(r"\b(?:DEMO-\d+|\d{13})\b", dados.pergunta, re.I)}
    permitidos.update(x.upper() for x in dados.contexto.resultados)
    if dados.contexto.selecionado:
        permitidos.add(dados.contexto.selecionado.upper())
    refs = [n for n in [plano.numero, *plano.numeros] if n]
    if any(n.upper() not in permitidos for n in refs):
        plano, modo, aviso_ia = local, "local", "Plano IA rejeitado: referência não informada."
    r = executar(
        plano,
        dados.contexto,
        {"mercado": mercado, "dossie": dossie_chat, "avaliacao": avaliacao, "investimento": investimento},
    )
    r.update(modo=modo, execucao_id=execucao, demo=os.getenv("DEMO_MODE", "true").lower() == "true")
    if aviso_ia:
        r["avisos"].append(aviso_ia)
    if r["demo"]:
        r["avisos"].append("Demonstração: dados fictícios.")
    r["avisos"].append(AVISO)
    return JSONResponse(jsonable_encoder(r, custom_encoder={Decimal: str}))


@app.get("/assistente", response_class=HTMLResponse)
def assistente_html(request: Request):
    return templates.TemplateResponse(
        request=request, name="assistente.html", context={"aviso": AVISO, "ia_disponivel": ia_disponivel()}
    )


def historico_imovel(numero, limit=100):
    with session() as db:
        i = buscar(db, numero)
        if i.demo != modo_demo():
            raise HTTPException(404, "Imóvel não encontrado neste modo")
        eventos = list(
            db.scalars(
                select(HistoricoImovel)
                .where(HistoricoImovel.imovel_id == i.id)
                .order_by(HistoricoImovel.id.desc())
                .limit(limit)
            )
        )
        return {"imovel": serial(i), "eventos": [serial(e) for e in eventos]}


@app.get("/api/imoveis/{numero}/historico")
def api_historico(numero: str, limit: int = Query(100, ge=1, le=500)):
    return JSONResponse(jsonable_encoder(historico_imovel(numero, limit), custom_encoder={Decimal: str}))


@app.get("/imovel/{numero}/historico", response_class=HTMLResponse)
def pagina_historico(request: Request, numero: str):
    return templates.TemplateResponse(
        request=request,
        name="historico.html",
        context={"r": historico_imovel(numero), "rotulos": ROTULOS, "aviso": AVISO},
    )


def dados_monitoramento():
    with session() as db:
        demo = modo_demo()
        regras = [
            serial(r)
            for r in db.scalars(
                select(RegraMonitor)
                .where(RegraMonitor.demo == demo)
                .order_by(RegraMonitor.id.desc())
                .limit(100)
            )
        ]
        entregas = [
            {"registro": serial(e), "regra": r.nome}
            for e, r in db.execute(
                select(EntregaMonitor, RegraMonitor)
                .join(RegraMonitor, RegraMonitor.id == EntregaMonitor.regra_id)
                .where(RegraMonitor.demo == demo)
                .order_by(EntregaMonitor.id.desc())
                .limit(50)
            )
        ]
        favoritos = [
            {
                "numero": i.numero_caixa,
                "cidade": i.cidade,
                "bairro": i.bairro,
                "preco": i.preco_minimo,
                "status": i.status,
            }
            for _, i in db.execute(
                select(Favorito, Imovel)
                .join(Imovel, Imovel.id == Favorito.imovel_id)
                .where(Imovel.demo == demo)
                .order_by(Favorito.id.desc())
                .limit(100)
            )
        ]
        eventos = [
            {"numero": i.numero_caixa, "cidade": i.cidade, "evento": serial(e)}
            for e, i in db.execute(
                select(HistoricoImovel, Imovel)
                .join(Imovel, Imovel.id == HistoricoImovel.imovel_id)
                .where(Imovel.demo == demo)
                .order_by(HistoricoImovel.id.desc())
                .limit(50)
            )
        ]
        return dict(
            regras=regras,
            entregas=entregas,
            favoritos=favoritos,
            eventos=eventos,
            email_habilitado=email_habilitado(),
            demo=demo,
        )


@app.get("/api/admin/monitoramento", dependencies=[Depends(admin)])
def api_monitoramento():
    return JSONResponse(jsonable_encoder(dados_monitoramento(), custom_encoder={Decimal: str}))


@app.get("/monitoramento", dependencies=[Depends(admin)], response_class=HTMLResponse)
def monitoramento_html(request: Request, numero: str = ""):
    return templates.TemplateResponse(
        request=request,
        name="monitoramento.html",
        context={"r": dados_monitoramento(), "aviso": AVISO, "rotulos": ROTULOS, "numero": numero},
    )


@app.post("/api/admin/monitoramento/regras", dependencies=[Depends(admin)], status_code=201)
def criar_regra(dados: RegraInput):
    with session() as db:
        regra = RegraMonitor(**dados.model_dump(), demo=modo_demo())
        db.add(regra)
        db.commit()
        return {"id": regra.id, "ativa": regra.ativa}


@app.post("/api/admin/monitoramento/regras/{id_}/desativar", dependencies=[Depends(admin)])
def desativar_regra(id_: int):
    with session() as db:
        r = db.get(RegraMonitor, id_)
        if not r or r.demo != modo_demo():
            raise HTTPException(404, "Regra não encontrada")
        r.ativa = False
        db.commit()
        return {"ativa": False}


@app.post("/api/admin/monitoramento/favoritos/{numero}/{acao}", dependencies=[Depends(admin)])
def favorito(numero: str, acao: str):
    if acao not in ("adicionar", "remover"):
        raise HTTPException(422, "Ação inválida")
    with session() as db:
        i = buscar(db, numero)
        if i.demo != modo_demo():
            raise HTTPException(404, "Imóvel não encontrado neste modo")
        f = db.scalar(select(Favorito).where(Favorito.imovel_id == i.id))
        if acao == "adicionar" and not f:
            db.add(Favorito(imovel_id=i.id))
        elif acao == "remover" and f:
            db.delete(f)
        db.commit()
        return {"favorito": acao == "adicionar"}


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
        run = db.scalar(
            select(ExecucaoFlow)
            .where(ExecucaoFlow.flow_nome == "DescontoRealFlow")
            .order_by(ExecucaoFlow.iniciada_em.desc())
            .limit(1)
        )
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
