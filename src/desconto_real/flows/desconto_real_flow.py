import hashlib
import os
import time
import uuid

from crewai.flow.flow import Flow, listen, or_, router, start
from crewai.flow.persistence import persist
from sqlalchemy import select

from desconto_real import settings  # noqa: F401
from desconto_real.db.models import (
    AnaliseEdital,
    Coleta,
    Dossie,
    Edital,
    EventoEdital,
    ExecucaoFlow,
    Imovel,
    Precificacao,
    now,
)
from desconto_real.db.repository import registrar_coleta, session, upsert
from desconto_real.domain.precificador import precificar
from desconto_real.services.monitoramento import gerar_alertas
from desconto_real.tools.caixa_csv_tool import CaixaListaImoveisTool

from .state import DescontoRealState


def selecionar_candidatos(imoveis, teto=20, tentativas=None):
    tentativas = tentativas or {}
    elegiveis = sorted(
        (
            i
            for i in imoveis
            if i.avaliacao
            and i.avaliacao > 0
            and i.desconto_vitrine is not None
            and i.desconto_vitrine >= 0.15
        ),
        key=lambda i: (tentativas.get(i.id, ""), -i.desconto_vitrine, i.id),
    )
    return [i.id for i in elegiveis[: max(0, teto)]], len(elegiveis)


def checkpoint(state, final=False, erro=None):
    with session() as db:
        fields = dict(
            estado_final=state.model_dump(mode="json"), rota_resumo=state.rota_resumo, inputs={"uf": state.uf}
        )
        if final:
            fields.update(sucesso=erro is None, terminada_em=now(), erro=erro)
        upsert(db, ExecucaoFlow, "id", state.execucao_id, **fields)
        db.commit()


def ler_candidato(item, state):
    from desconto_real.crews.leitor_edital_crew import LeitorEditalCrew, template
    from desconto_real.tools.edital_discovery import descobrir_edital
    from desconto_real.tools.edital_pdf_tool import carregar_documento

    start = time.monotonic()
    paginas = []
    status = "indisponivel"
    url_pdf = item.url_pdf
    hash_doc = None
    cache_hit = False
    bytes_pdf = 0
    erro = None
    origem = item.url_origem
    try:
        if item.demo:
            # Fixtures jamais consultam a rede.
            if item.numero_caixa == "DEMO-001":
                conteudo = (settings.ROOT / "tests/fixtures/edital_demo.txt").read_text()
                paginas = [{"pagina": 1, "texto": conteudo}]
                hash_doc = hashlib.sha256(conteudo.encode()).hexdigest()
        else:
            if not url_pdf and origem and os.getenv("EDITAL_DESCOBERTA_ENABLED", "true").lower() == "true":
                url_pdf = descobrir_edital(origem, item.numero_caixa) or ""
            if url_pdf:
                documento = carregar_documento(url_pdf)
                paginas, hash_doc = documento.paginas, documento.sha256
                cache_hit, bytes_pdf = documento.cache_hit, documento.bytes_pdf
        status = (
            "ok" if any(p["texto"].strip() for p in paginas) else ("sem_texto" if paginas else "indisponivel")
        )
    except Exception as exc:
        status = "erro"
        erro = type(exc).__name__
        state.erros.append(f"PDF {item.id}: {erro}")
    state.documentos[status] = state.documentos.get(status, 0) + 1
    if cache_hit:
        state.documentos["cache_hits"] = state.documentos.get("cache_hits", 0) + 1
    if url_pdf:
        state.documentos["links_encontrados"] = state.documentos.get("links_encontrados", 0) + 1

    with session() as db:
        old_pdf = db.scalar(select(Edital).where(Edital.imovel_id == item.id))
        previous = db.scalar(select(AnaliseEdital).where(AnaliseEdital.imovel_id == item.id))
        draft = db.scalar(select(Dossie).where(Dossie.imovel_id == item.id))
        # Só reaproveita análise/decisão humana se o MESMO documento foi verificado.
        reutilizar = bool(
            status == "ok"
            and hash_doc
            and old_pdf
            and old_pdf.documento_hash == hash_doc
            and previous
            and previous.citacoes
            and draft
        )
        if reutilizar:
            result = {"campos": previous.campos, "citacoes": previous.citacoes}
            resumo = draft.resumo
        else:
            result, resumo = {"campos": {}, "citacoes": {}}, template({})
            if status == "ok" and os.getenv("GROQ_API_KEY"):
                result, resumo = LeitorEditalCrew(state).analisar(
                    paginas, numero=None if item.demo else item.numero_caixa
                )
            upsert(
                db,
                AnaliseEdital,
                "imovel_id",
                item.id,
                **result,
                modelo_llm=os.getenv("GROQ_MODEL_FORTE", "groq/llama-3.3-70b-versatile")
                if result["campos"]
                else "template",
            )
            upsert(db, Dossie, "imovel_id", item.id, resumo=resumo, status="rascunho", aprovado_em=None)
        upsert(
            db,
            Edital,
            "imovel_id",
            item.id,
            url_pdf=url_pdf,
            status=status,
            texto_extraido=[],
            documento_hash=hash_doc,
            origem_detalhe=origem,
            cache_hit=cache_hit,
            qtd_paginas=len(paginas),
            baixado_em=now(),
        )
        db.add(
            EventoEdital(
                execucao_id=state.execucao_id,
                imovel_id=item.id,
                origem_detalhe=origem,
                url_pdf=url_pdf,
                documento_hash=hash_doc,
                status=status,
                cache_hit=cache_hit,
                qtd_paginas=len(paginas),
                bytes_pdf=bytes_pdf,
                latencia=time.monotonic() - start,
                erro=erro,
            )
        )
        db.commit()
    return bool(result["campos"])


@persist()
class DescontoRealFlow(Flow[DescontoRealState]):
    @start()
    def coletar(self):
        self.state.execucao_id = self.state.execucao_id or str(uuid.uuid4())
        self.state.etapa = "coletar"
        checkpoint(self.state)
        try:
            url, digest, demo, rows = CaixaListaImoveisTool()._run(self.state.uf)
            with session() as db:
                self.state.coleta_id, self.state.imoveis_ids = registrar_coleta(
                    db, self.state.uf, url, digest, demo, rows
                )
                db.commit()
            self.state.demo = demo
        except Exception as exc:
            self.state.erros.append(f"Coleta: {type(exc).__name__}")
            with session() as db:
                db.add(
                    Coleta(
                        uf=self.state.uf,
                        url="fonte indisponível",
                        hash_arquivo="",
                        qtd_imoveis=0,
                        sucesso=False,
                        erro=type(exc).__name__,
                    )
                )
                db.commit()
            checkpoint(self.state, True, self.state.erros[-1])
        checkpoint(self.state)

    @listen(coletar)
    def normalizar(self):
        self.state.etapa = "normalizar"
        # Os campos foram normalizados pelo parser antes do upsert atômico.
        checkpoint(self.state)

    @router(normalizar)
    def router_desconto(self):
        with session() as db:
            items = list(db.scalars(select(Imovel).where(Imovel.id.in_(self.state.imoveis_ids))))
            tentativas = {
                e.imovel_id: e.baixado_em.isoformat() if e.baixado_em else ""
                for e in db.scalars(select(Edital).where(Edital.imovel_id.in_(self.state.imoveis_ids)))
            }
            self.state.candidatos_ids, elegiveis = selecionar_candidatos(
                items, int(os.getenv("MAX_CANDIDATOS", "20")), tentativas
            )
        self.state.rota_resumo = {
            "feed_comum": len(items) - elegiveis,
            "analisar_edital": len(self.state.candidatos_ids),
            "adiados": elegiveis - len(self.state.candidatos_ids),
        }
        self.state.etapa = "router"
        checkpoint(self.state)
        return "analisar_edital" if self.state.candidatos_ids else "feed_comum"

    @listen("analisar_edital")
    def ler_editais(self):
        self.state.etapa = "ler_editais"
        for id_ in self.state.candidatos_ids:
            try:
                with session() as db:
                    item = db.get(Imovel, id_)
                    if ler_candidato(item, self.state):
                        self.state.analisados_ids.append(id_)
            except Exception as exc:
                self.state.erros.append(f"Edital {id_}: {type(exc).__name__}")
            checkpoint(self.state)

    @listen(or_(ler_editais, "feed_comum"))
    def precificar(self):
        self.state.etapa = "precificar"
        with session() as db:
            for item in db.scalars(select(Imovel).where(Imovel.id.in_(self.state.imoveis_ids))):
                draft = db.scalar(select(Dossie).where(Dossie.imovel_id == item.id))
                analysis = db.scalar(select(AnaliseEdital).where(AnaliseEdital.imovel_id == item.id))
                fields = analysis.campos if draft and draft.status == "aprovado" and analysis else {}
                p = precificar(item.preco_minimo, item.avaliacao, item.modalidade, item.cidade, fields)
                upsert(db, Precificacao, "imovel_id", item.id, **p, calculada_em=now())
            if self.state.coleta_id is not None:
                self.state.alertas_gerados = gerar_alertas(db, self.state.coleta_id, self.state.demo)
            db.commit()
        self.state.etapa = "finalizado"
        checkpoint(self.state, True, "Falha na coleta" if self.state.coleta_id is None else None)
        return self.state.model_dump()
