import os
from functools import lru_cache

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from desconto_real import settings

from .models import Base, Coleta, HistoricoImovel, Imovel, now


@lru_cache
def engine(url):
    settings.DATA.mkdir(parents=True, exist_ok=True)
    e = create_engine(
        url, **({"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {})
    )
    Base.metadata.create_all(e)
    # Migração aditiva para instalações da versão anterior, sem apagar histórico.
    with e.begin() as conn:
        additions = {
            "imovel": {"financiamento_caixa": "BOOLEAN", "area_base": "VARCHAR(16)"},
            "chamada_llm": {"entrada_real": "NUMERIC(14, 0)", "saida_real": "NUMERIC(14, 0)"},
            "edital": {
                "documento_hash": "VARCHAR(64)",
                "origem_detalhe": "TEXT",
                "cache_hit": "BOOLEAN",
                "qtd_paginas": "NUMERIC(8, 0)",
            },
        }
        for table, fields in additions.items():
            columns = {c["name"] for c in inspect(conn).get_columns(table)}
            for name, definition in fields.items():
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
    return e


def session():
    return Session(engine(os.getenv("DATABASE_URL", f"sqlite:///{settings.DATA / 'desconto_real.db'}")))


def upsert(session, model, key, value, **fields):
    obj = session.scalar(select(model).where(getattr(model, key) == value))
    if obj is None:
        obj = model(**{key: value})
        session.add(obj)
    for k, v in fields.items():
        setattr(obj, k, v)
    session.flush()
    return obj


def registrar_coleta(db, uf, url, hash_arquivo, demo, rows):
    if not rows:
        raise ValueError("Coleta vazia não pode encerrar imóveis")
    anteriores = {
        i.numero_caixa: i for i in db.scalars(select(Imovel).where(Imovel.uf == uf, Imovel.demo == demo))
    }
    historicos = set(
        db.scalars(
            select(HistoricoImovel.imovel_id)
            .join(Imovel, Imovel.id == HistoricoImovel.imovel_id)
            .where(Imovel.uf == uf, Imovel.demo == demo)
            .distinct()
        )
    )
    coleta = Coleta(uf=uf, url=url, hash_arquivo=hash_arquivo, qtd_imoveis=len(rows))
    db.add(coleta)
    db.flush()
    ids = []
    vistos = set()

    def registrar_evento(item, antigo, tipo):
        db.add(
            HistoricoImovel(
                coleta_id=coleta.id,
                imovel_id=item.id,
                tipo=tipo,
                preco_anterior=antigo[0] if antigo else None,
                preco_atual=item.preco_minimo,
                avaliacao_anterior=antigo[1] if antigo else None,
                avaliacao_atual=item.avaliacao,
                status_anterior=antigo[2] if antigo else None,
                status_atual=item.status,
            )
        )

    for row in rows:
        attrs = dict(row)
        numero = attrs.pop("numero_caixa")
        if demo and not numero.startswith("DEMO-"):
            numero = f"DEMO-{numero}"
        if numero in vistos or attrs.get("uf") != uf:
            raise ValueError("Registro duplicado ou UF divergente")
        vistos.add(numero)
        prev = anteriores.get(numero)
        antigo = (prev.preco_minimo, prev.avaliacao, prev.status) if prev else None
        item = upsert(
            db, Imovel, "numero_caixa", numero, **attrs, demo=demo, status="ativo", ultima_coleta=now()
        )
        ids.append(item.id)
        if antigo is None:
            tipo = "novo"
        elif antigo[2] != "ativo":
            tipo = "reativado"
        elif item.preco_minimo < antigo[0]:
            tipo = "preco_reduzido"
        elif item.preco_minimo > antigo[0]:
            tipo = "preco_aumentado"
        elif item.avaliacao != antigo[1]:
            tipo = "avaliacao_alterada"
        elif item.id not in historicos:
            tipo = "base"
        else:
            tipo = None
        if tipo:
            registrar_evento(item, antigo, tipo)
    for numero, item in anteriores.items():
        if numero not in vistos and item.status == "ativo":
            antigo = (item.preco_minimo, item.avaliacao, item.status)
            item.status = "encerrado"
            registrar_evento(item, antigo, "encerrado")
    db.flush()
    return coleta.id, ids
