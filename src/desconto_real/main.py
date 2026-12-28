import argparse
import json
import logging
from datetime import datetime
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


def agendar(uf):
    from apscheduler.schedulers.blocking import BlockingScheduler
    from sqlalchemy import select

    from desconto_real.db.models import Coleta
    from desconto_real.db.repository import session

    tz = ZoneInfo("America/Sao_Paulo")

    def job():
        with session() as db:
            ultima = db.scalar(
                select(Coleta).where(Coleta.uf == uf).order_by(Coleta.executada_em.desc()).limit(1)
            )
            if ultima and ultima.executada_em.date() == datetime.now(tz).date():
                return
        coletar(uf)
        logging.info("Alertas: envio desativado no MVP; apenas cadastro.")

    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(job, "cron", hour=8, minute=0, max_instances=1, coalesce=True)
    scheduler.start()


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("coletar", "agendar"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--uf", default="RJ")
    sub.add_parser("servir")
    args = parser.parse_args()
    if args.command == "servir":
        import uvicorn

        uvicorn.run("desconto_real.web.app:app", host="0.0.0.0", port=8000)
    elif args.command == "agendar":
        agendar(args.uf.upper())
    else:
        state = coletar(args.uf)
        if state.coleta_id is None:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
