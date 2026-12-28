"""Histórico transacional, regras somente após a precificação e outbox de e-mail."""

import os
import re
import smtplib
import ssl
from decimal import Decimal
from email.message import EmailMessage
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update

from desconto_real.db.models import (
    Coleta,
    EntregaMonitor,
    Favorito,
    HistoricoImovel,
    Imovel,
    Precificacao,
    RegraMonitor,
    now,
)
from desconto_real.db.repository import session
from desconto_real.domain.normalizador import chave
from desconto_real.tools.caixa_csv_tool import UFS

TipoEvento = Literal[
    "novo", "reativado", "preco_reduzido", "preco_aumentado", "avaliacao_alterada", "encerrado"
]
ROTULOS = {
    "novo": "Novo",
    "reativado": "Reativado",
    "preco_reduzido": "Redução de preço",
    "preco_aumentado": "Aumento de preço",
    "avaliacao_alterada": "Avaliação alterada",
    "encerrado": "Saiu da lista",
    "base": "Referência inicial",
}


def email_valido(v):
    return bool(
        v
        and len(v) <= 254
        and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", v)
    )


class RegraInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    nome: str = Field(min_length=1, max_length=100)
    uf: str = "RJ"
    cidade: str = Field(default="", max_length=100)
    preco_max: Decimal | None = Field(
        default=None, gt=0, le=1_000_000_000, decimal_places=2, allow_inf_nan=False
    )
    desconto_min: float | None = Field(default=None, ge=-1000, le=100, allow_inf_nan=False)
    tipos: list[TipoEvento] = Field(
        default_factory=lambda: ["novo", "reativado", "preco_reduzido"], min_length=1, max_length=6
    )
    apenas_favoritos: bool = False
    notificar_email: bool = False
    email: str | None = Field(default=None, max_length=254)

    @model_validator(mode="after")
    def validar(self):
        self.uf = self.uf.upper()
        if self.uf not in UFS or len(self.tipos) != len(set(self.tipos)):
            raise ValueError("UF ou tipos de evento inválidos")
        if self.notificar_email and not email_valido(self.email):
            raise ValueError("E-mail válido obrigatório para envio")
        if not self.notificar_email:
            self.email = None
        return self


def modo_demo():
    return os.getenv("DEMO_MODE", "true").lower() == "true"


def gerar_alertas(db, coleta_id, demo):
    """Chamado dentro da transação que consolida a precificação."""
    coleta = db.get(Coleta, coleta_id)
    if not coleta or not coleta.sucesso:
        return 0
    regras = list(
        db.scalars(
            select(RegraMonitor).where(
                RegraMonitor.uf == coleta.uf,
                RegraMonitor.demo == demo,
                RegraMonitor.ativa.is_(True),
                RegraMonitor.criado_em <= coleta.executada_em,
            )
        )
    )
    existentes = set(db.scalars(select(EntregaMonitor.regra_id).where(EntregaMonitor.coleta_id == coleta_id)))
    favoritos = set(db.scalars(select(Favorito.imovel_id).where(Favorito.criado_em <= coleta.executada_em)))
    rows = list(
        db.execute(
            select(HistoricoImovel, Imovel, Precificacao)
            .join(Imovel, Imovel.id == HistoricoImovel.imovel_id)
            .outerjoin(Precificacao, Precificacao.imovel_id == Imovel.id)
            .where(HistoricoImovel.coleta_id == coleta_id, Imovel.demo == demo)
            .order_by(HistoricoImovel.id)
        )
    )
    for e, _, p in rows:
        e.desconto_liquido = p.desconto_liquido if p else None
    total = 0
    for r in regras:
        if r.id in existentes:
            continue
        encontrados = []
        for e, i, _ in rows:
            if e.tipo not in r.tipos or (r.apenas_favoritos and i.id not in favoritos):
                continue
            if r.cidade and chave(i.cidade) != chave(r.cidade):
                continue
            if r.preco_max is not None and e.preco_atual > r.preco_max:
                continue
            if r.desconto_min is not None and (
                e.desconto_liquido is None or e.desconto_liquido < r.desconto_min / 100
            ):
                continue
            encontrados.append(
                {
                    "evento_id": e.id,
                    "numero": i.numero_caixa,
                    "cidade": i.cidade,
                    "bairro": i.bairro,
                    "tipo": e.tipo,
                    "preco_anterior": str(e.preco_anterior) if e.preco_anterior is not None else None,
                    "preco_atual": str(e.preco_atual),
                    "desconto_liquido": e.desconto_liquido,
                }
            )
        if encontrados:
            # Digest com amostra limitada; contagem completa e histórico permanecem no banco.
            db.add(
                EntregaMonitor(
                    regra_id=r.id,
                    coleta_id=coleta_id,
                    quantidade=len(encontrados),
                    itens=encontrados[:100],
                    estado="pendente" if r.notificar_email and not demo else "painel",
                )
            )
            total += 1
    db.flush()
    return total


def email_habilitado():
    return os.getenv("MONITOR_EMAIL_ENABLED", "false").lower() == "true" and not modo_demo()


def _config_smtp():
    host = os.getenv("SMTP_HOST", "").strip()
    remetente = os.getenv("SMTP_FROM", "").strip()
    modo = os.getenv("SMTP_MODE", "starttls").lower()
    if not host or not email_valido(remetente) or modo not in ("ssl", "starttls"):
        raise ValueError("Configuração SMTP incompleta ou insegura")
    porta = int(os.getenv("SMTP_PORT", "465" if modo == "ssl" else "587"))
    return host, porta, modo, remetente


def _enviar_mensagem(msg, cfg):
    host, porta, modo, _ = cfg
    ctx = ssl.create_default_context()
    cliente = (
        smtplib.SMTP_SSL(host, porta, timeout=20, context=ctx)
        if modo == "ssl"
        else smtplib.SMTP(host, porta, timeout=20)
    )
    with cliente as smtp:
        if modo == "starttls":
            smtp.starttls(context=ctx)
        usuario = os.getenv("SMTP_USERNAME", "")
        if usuario:
            smtp.login(usuario, os.getenv("SMTP_PASSWORD", ""))
        recusados = smtp.send_message(msg)
        if recusados:
            raise RuntimeError("Destinatário recusado")


def enviar_pendentes(limite=20, transport=_enviar_mensagem):
    """Envio explícito, claim atômico, sem reenvio automático após tentativa incerta."""
    if not email_habilitado():
        return {"habilitado": False, "enviados": 0, "falhas": 0}
    cfg = _config_smtp()
    enviados = falhas = 0
    with session() as db:
        ids = list(
            db.scalars(
                select(EntregaMonitor.id)
                .join(RegraMonitor, RegraMonitor.id == EntregaMonitor.regra_id)
                .where(
                    EntregaMonitor.estado == "pendente",
                    RegraMonitor.demo.is_(False),
                )
                .order_by(EntregaMonitor.id)
                .limit(max(1, min(100, limite)))
            )
        )
    for id_ in ids:
        with session() as db:
            claimed = db.execute(
                update(EntregaMonitor)
                .where(EntregaMonitor.id == id_, EntregaMonitor.estado == "pendente")
                .values(estado="enviando", tentado_em=now())
            )
            if claimed.rowcount != 1:
                db.rollback()
                continue
            db.commit()
            e = db.get(EntregaMonitor, id_)
            r = db.get(RegraMonitor, e.regra_id)
            if not r or not r.ativa or not r.notificar_email or not email_valido(r.email):
                e.estado = "cancelado"
                db.commit()
                continue
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = (
                cfg[3],
                r.email,
                "Desconto Real — monitoramento imobiliário",
            )
            linhas = [f"{e.quantidade} eventos correspondem à regra configurada. Até 100 exibidos no digest."]
            for x in e.itens:
                linhas.append(
                    f"{ROTULOS[x['tipo']]} | {x['cidade']} | imóvel {x['numero']} | R$ {x['preco_atual']}"
                )
            linhas += [
                "Consulte o painel de monitoramento e a fonte oficial Caixa para confirmar.",
                "Estimativas informativas, não recomendação de investimento.",
            ]
            msg.set_content("\n".join(linhas))
            try:
                transport(msg, cfg)
                e.estado = "enviado"
                enviados += 1
            except Exception as exc:
                e.estado = "incerto"
                e.erro = type(exc).__name__
                falhas += 1
            db.commit()
    return {"habilitado": True, "enviados": enviados, "falhas": falhas}
