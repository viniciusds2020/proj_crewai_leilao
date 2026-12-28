import argparse
import json
import logging
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from desconto_real import settings  # noqa: F401


def coletar(uf):
    from desconto_real.flows.desconto_real_flow import DescontoRealFlow, checkpoint

    flow = DescontoRealFlow()
    try:
        flow.kickoff(inputs={"uf": uf.upper()})
    except Exception as exc:
        if flow.state.execucao_id:
            checkpoint(flow.state, True, type(exc).__name__)
        raise
    print(json.dumps(flow.state.model_dump(), ensure_ascii=False))
    return flow.state


def dia_local(data):
    if data.tzinfo is None:
        data = data.replace(tzinfo=timezone.utc)
    return data.astimezone(ZoneInfo("America/Sao_Paulo")).date()


def coleta_ja_executada(uf, data):
    from sqlalchemy import select

    from desconto_real.db.models import Coleta
    from desconto_real.db.repository import session

    with session() as db:
        coletas = db.scalars(
            select(Coleta).where(Coleta.uf == uf).order_by(Coleta.executada_em.desc()).limit(100)
        )
        demo = os.getenv("DEMO_MODE", "true").lower() == "true"
        return any(
            c.sucesso
            and dia_local(c.executada_em) == dia_local(data)
            and c.url.startswith("fixture:") == demo
            for c in coletas
        )


def agendar(uf):
    from apscheduler.schedulers.blocking import BlockingScheduler

    from desconto_real.tools.caixa_csv_tool import UFS

    if uf not in UFS:
        raise ValueError("UF inválida")
    if os.getenv("CAIXA_CSV_FILE", "").strip() and os.getenv("DEMO_MODE", "true").lower() != "true":
        raise ValueError(
            "Agendamento automático exige CAIXA_CSV_FILE vazio; arquivo manual pode ficar desatualizado"
        )
    tz = ZoneInfo("America/Sao_Paulo")

    def job():
        from desconto_real.services.monitoramento import enviar_pendentes

        if coleta_ja_executada(uf, datetime.now(tz)):
            logging.info("Coleta diária já registrada para %s", uf)
        else:
            state = coletar(uf)
            if state.coleta_id is None:
                logging.error("Fonte indisponível; histórico preservado (%s)", uf)
        try:
            logging.info("Alertas: %s", enviar_pendentes())
        except Exception as exc:
            logging.error("Envio de alertas não realizado: %s", type(exc).__name__)

    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(
        job,
        "cron",
        hour=int(os.getenv("COLETA_HORA", "8")),
        minute=int(os.getenv("COLETA_MINUTO", "0")),
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.start()


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("coletar", "agendar"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--uf", default="RJ")
    sub.add_parser("servir")
    sub.add_parser("enviar-alertas")
    args = parser.parse_args()
    if args.command == "servir":
        import uvicorn

        uvicorn.run("desconto_real.web.app:app", host="0.0.0.0", port=8000)
    elif args.command == "enviar-alertas":
        from desconto_real.services.monitoramento import enviar_pendentes

        print(json.dumps(enviar_pendentes(), ensure_ascii=False))
    elif args.command == "agendar":
        agendar(args.uf.upper())
    else:
        state = coletar(args.uf)
        if state.coleta_id is None:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
