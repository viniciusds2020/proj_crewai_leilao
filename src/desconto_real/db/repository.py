import os
from functools import lru_cache

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from desconto_real import settings

from .models import Base, Coleta, Imovel, now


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
    ids = []
    for row in rows:
        attrs = dict(row)
        numero = attrs.pop("numero_caixa")
        if demo and not numero.startswith("DEMO-"):
            numero = f"DEMO-{numero}"
        item = upsert(
            db, Imovel, "numero_caixa", numero, **attrs, demo=demo, status="ativo", ultima_coleta=now()
        )
        ids.append(item.id)
    for item in db.scalars(select(Imovel).where(Imovel.uf == uf, Imovel.demo == demo, Imovel.id.not_in(ids))):
        item.status = "encerrado"
    coleta = Coleta(uf=uf, url=url, hash_arquivo=hash_arquivo, qtd_imoveis=len(ids))
    db.add(coleta)
    db.flush()
    return coleta.id, ids
