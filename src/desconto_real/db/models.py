from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Imovel(Base):
    __tablename__ = "imovel"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero_caixa: Mapped[str] = mapped_column(String(80), unique=True)
    uf: Mapped[str] = mapped_column(String(2))
    cidade: Mapped[str]
    bairro: Mapped[str]
    endereco: Mapped[str]
    tipo: Mapped[str]
    area_m2 = mapped_column(Numeric(14, 2), nullable=True)
    area_base = mapped_column(String(16), nullable=True)
    modalidade: Mapped[str]
    financiamento_caixa = mapped_column(Boolean, nullable=True)
    preco_minimo = mapped_column(Numeric(14, 2))
    avaliacao = mapped_column(Numeric(14, 2), nullable=True)
    desconto_vitrine = mapped_column(Float, nullable=True)
    url_origem: Mapped[str]
    url_pdf: Mapped[str]
    demo: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(default="ativo")
    primeira_vez_visto = mapped_column(DateTime(timezone=True), default=now)
    ultima_coleta = mapped_column(DateTime(timezone=True), default=now)


class Coleta(Base):
    __tablename__ = "coleta"
    id: Mapped[int] = mapped_column(primary_key=True)
    uf: Mapped[str]
    url: Mapped[str]
    hash_arquivo: Mapped[str]
    qtd_imoveis: Mapped[int]
    executada_em = mapped_column(DateTime(timezone=True), default=now)
    sucesso: Mapped[bool] = mapped_column(default=True)
    erro = mapped_column(Text, nullable=True)


class Edital(Base):
    __tablename__ = "edital"
    id: Mapped[int] = mapped_column(primary_key=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), unique=True)
    url_pdf: Mapped[str]
    texto_extraido = mapped_column(JSON, default=list)
    status: Mapped[str]
    baixado_em = mapped_column(DateTime(timezone=True), default=now)
    documento_hash = mapped_column(String(64), nullable=True)
    origem_detalhe = mapped_column(Text, nullable=True)
    cache_hit = mapped_column(Boolean, nullable=True)
    qtd_paginas = mapped_column(Numeric(8, 0), nullable=True)


class AnaliseEdital(Base):
    __tablename__ = "analise_edital"
    id: Mapped[int] = mapped_column(primary_key=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), unique=True)
    campos = mapped_column(JSON, default=dict)
    citacoes = mapped_column(JSON, default=dict)
    modelo_llm: Mapped[str]
    criada_em = mapped_column(DateTime(timezone=True), default=now)


class Precificacao(Base):
    __tablename__ = "precificacao"
    id: Mapped[int] = mapped_column(primary_key=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), unique=True)
    lance_referencia = mapped_column(Numeric(14, 2))
    comissao = mapped_column(Numeric(14, 2))
    itbi = mapped_column(Numeric(14, 2))
    registro = mapped_column(Numeric(14, 2))
    debitos = mapped_column(Numeric(14, 2))
    desocupacao = mapped_column(Numeric(14, 2))
    custo_total = mapped_column(Numeric(14, 2))
    desconto_liquido = mapped_column(Float, nullable=True)
    margem = mapped_column(Numeric(14, 2), nullable=True)
    premissas = mapped_column(JSON)
    calculada_em = mapped_column(DateTime(timezone=True), default=now)


class Dossie(Base):
    __tablename__ = "dossie"
    id: Mapped[int] = mapped_column(primary_key=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), unique=True)
    resumo = mapped_column(Text)
    status: Mapped[str] = mapped_column(default="rascunho")
    aprovado_em = mapped_column(DateTime(timezone=True), nullable=True)


class ExecucaoFlow(Base):
    __tablename__ = "execucao_flow"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    flow_nome: Mapped[str] = mapped_column(default="DescontoRealFlow")
    inputs = mapped_column(JSON)
    estado_final = mapped_column(JSON, default=dict)
    rota_resumo = mapped_column(JSON, default=dict)
    iniciada_em = mapped_column(DateTime(timezone=True), default=now)
    terminada_em = mapped_column(DateTime(timezone=True), nullable=True)
    sucesso = mapped_column(Boolean, nullable=True)
    erro = mapped_column(Text, nullable=True)


class EventoEdital(Base):
    __tablename__ = "evento_edital"
    id: Mapped[int] = mapped_column(primary_key=True)
    execucao_id = mapped_column(ForeignKey("execucao_flow.id"), index=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"))
    origem_detalhe = mapped_column(Text, nullable=True)
    url_pdf = mapped_column(Text, nullable=True)
    documento_hash = mapped_column(String(64), nullable=True)
    status: Mapped[str]
    cache_hit: Mapped[bool] = mapped_column(default=False)
    qtd_paginas: Mapped[int] = mapped_column(default=0)
    bytes_pdf: Mapped[int] = mapped_column(default=0)
    latencia: Mapped[float]
    erro = mapped_column(Text, nullable=True)
    criada_em = mapped_column(DateTime(timezone=True), default=now)


class ChamadaLLM(Base):
    __tablename__ = "chamada_llm"
    id: Mapped[int] = mapped_column(primary_key=True)
    execucao_id = mapped_column(ForeignKey("execucao_flow.id"))
    modelo: Mapped[str]
    entrada: Mapped[int]
    saida: Mapped[int]
    entrada_real = mapped_column(Numeric(14, 0), nullable=True)
    saida_real = mapped_column(Numeric(14, 0), nullable=True)
    latencia: Mapped[float]
    sucesso: Mapped[bool]
    erro = mapped_column(Text, nullable=True)


class CacheLLM(Base):
    __tablename__ = "cache_llm"
    hash: Mapped[str] = mapped_column(primary_key=True)
    resultado = mapped_column(JSON)


class AlertaUsuario(Base):
    __tablename__ = "alerta_usuario"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str]
    uf: Mapped[str]
    cidade: Mapped[str]
    desconto_liquido_min = mapped_column(Float)
    preco_max = mapped_column(Numeric(14, 2))
    criado_em = mapped_column(DateTime(timezone=True), default=now)


class HistoricoImovel(Base):
    __tablename__ = "historico_imovel"
    __table_args__ = (UniqueConstraint("coleta_id", "imovel_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    coleta_id = mapped_column(ForeignKey("coleta.id"), index=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), index=True)
    tipo: Mapped[str]
    preco_anterior = mapped_column(Numeric(14, 2), nullable=True)
    preco_atual = mapped_column(Numeric(14, 2))
    avaliacao_anterior = mapped_column(Numeric(14, 2), nullable=True)
    avaliacao_atual = mapped_column(Numeric(14, 2), nullable=True)
    status_anterior = mapped_column(String(16), nullable=True)
    status_atual: Mapped[str]
    desconto_liquido = mapped_column(Float, nullable=True)
    criado_em = mapped_column(DateTime(timezone=True), default=now)


class Favorito(Base):
    __tablename__ = "favorito"
    id: Mapped[int] = mapped_column(primary_key=True)
    imovel_id = mapped_column(ForeignKey("imovel.id"), unique=True)
    criado_em = mapped_column(DateTime(timezone=True), default=now)


class RegraMonitor(Base):
    __tablename__ = "regra_monitor"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(100))
    uf: Mapped[str] = mapped_column(String(2))
    cidade: Mapped[str] = mapped_column(String(100), default="")
    preco_max = mapped_column(Numeric(14, 2), nullable=True)
    desconto_min = mapped_column(Float, nullable=True)
    tipos = mapped_column(JSON)
    apenas_favoritos: Mapped[bool] = mapped_column(default=False)
    notificar_email: Mapped[bool] = mapped_column(default=False)
    email = mapped_column(String(254), nullable=True)
    demo: Mapped[bool] = mapped_column(default=False)
    ativa: Mapped[bool] = mapped_column(default=True)
    criado_em = mapped_column(DateTime(timezone=True), default=now)


class EntregaMonitor(Base):
    __tablename__ = "entrega_monitor"
    __table_args__ = (UniqueConstraint("regra_id", "coleta_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    regra_id = mapped_column(ForeignKey("regra_monitor.id"), index=True)
    coleta_id = mapped_column(ForeignKey("coleta.id"), index=True)
    quantidade: Mapped[int]
    itens = mapped_column(JSON)
    estado: Mapped[str] = mapped_column(String(24), default="painel")
    criado_em = mapped_column(DateTime(timezone=True), default=now)
    tentado_em = mapped_column(DateTime(timezone=True), nullable=True)
    erro = mapped_column(String(100), nullable=True)
