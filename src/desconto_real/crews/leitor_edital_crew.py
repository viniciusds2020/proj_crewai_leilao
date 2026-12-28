import hashlib
import json
import os
import random
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal

import yaml
from crewai import LLM, Agent, Crew, Process, Task
from pydantic import BaseModel, Field, PrivateAttr, ValidationError

from desconto_real.db.models import CacheLLM, ChamadaLLM
from desconto_real.db.repository import session
from desconto_real.domain.normalizador import chave
from desconto_real.tools.edital_pdf_tool import EditalPdfTool


class Citacao(BaseModel):
    pagina: int = Field(ge=1)
    trecho: str = Field(min_length=1, max_length=500)


class AnaliseEdital(BaseModel):
    ocupado: Literal["sim", "não"] | None = None
    debitos_responsavel: Literal["comprador", "banco"] | None = None
    comissao_pct: float | None = Field(default=None, ge=0, le=100)
    prazo: str | None = None
    aceita_financiamento: bool | None = None
    aceita_fgts: bool | None = None
    data_leilao: str | None = None
    citacoes: dict[str, Citacao] = Field(default_factory=dict)


def redigir_texto(texto):
    """Mascaramento conservador de CPFs, CNPJs, e-mails e telefones explícitos."""
    patterns = (
        r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)",
        r"(?<!\d)\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}(?!\d)",
        r"(?<!\d)\d{14}(?!\d)",
        r"(?<!\d)\d{11}(?!\d)",
        r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}",
        r"(?<!\d)\(\d{2}\)\s*\d{4,5}-\d{4}(?!\d)",
    )
    for pattern in patterns:
        texto = re.sub(pattern, "[DADO OMITIDO]", texto)
    return texto


def escopo_citacao(trecho, numero):
    if not numero:
        return True
    # Não se transfere uma condição de outro lote de um edital compartilhado.
    id_digits = re.sub(r"\D", "", str(numero))
    ids = re.findall(r"(?<!\d)\d{12}[- ]?\d(?!\d)", trecho)
    ids = {re.sub(r"\D", "", n) for n in ids}
    if ids:
        return ids == {id_digits}
    normal = chave(trecho)
    return any(x in normal for x in ("todososimoveis", "todososlotes", "todososbens")) and not any(
        x in normal for x in ("exceto", "salvo", "ressalva", "ressalvado")
    )


def validar(analise, paginas, numero=None):
    campos = analise.model_dump(exclude={"citacoes"})
    cit = {}
    for nome, valor in campos.items():
        c = analise.citacoes.get(nome)
        if (
            valor is not None
            and c
            and "[DADO OMITIDO]" not in c.trecho
            and escopo_citacao(c.trecho, numero)
            and any(
                p["pagina"] == c.pagina and " ".join(c.trecho.split()) in " ".join(p["texto"].split())
                for p in paginas
            )
        ):
            cit[nome] = c.model_dump()
        else:
            campos[nome] = None
    return {"campos": campos, "citacoes": cit}


def template(campos):
    return "Estimativa informativa; confira edital e matrícula. " + (
        "Campos extraídos aguardam revisão humana."
        if any(v is not None for v in campos.values())
        else "Sem leitura validada de edital; ocupação e débitos não confirmados."
    )


def retryable(exc):
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    return (
        status == 429
        or (isinstance(status, int) and 500 <= status < 600)
        or "timeout" in type(exc).__name__.lower()
    )


def retry(operation, sleep=time.sleep):
    for n in range(3):
        try:
            return operation()
        except Exception as exc:
            if n == 2 or not retryable(exc):
                raise
            headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
            try:
                wait = float(headers.get("Retry-After", 0))
            except ValueError:
                wait = 0
            sleep(max(wait, 2**n + random.random()))


LOCK = threading.Lock()
WINDOW = deque()


class GuardedLLM(LLM):
    _state = PrivateAttr()
    _calls: int = PrivateAttr(default=0)

    def call(self, messages, *args, **kwargs):
        state = self._state
        entrada = len(str(messages)) // 3 + 400
        saida = int(self.max_tokens or 1000)
        reserva = entrada + saida
        max_chamada = int(os.getenv("LLM_MAX_TOKENS_CHAMADA", "6000"))
        max_exec = int(os.getenv("LLM_MAX_TOKENS_EXECUCAO", "200000"))
        rpm, tpm = int(os.getenv("GROQ_RPM_LIMITE", "5")), int(os.getenv("GROQ_TPM_LIMITE", "12000"))
        parent = super().call

        def attempt():
            with LOCK:
                if (
                    rpm <= 0
                    or self._calls >= 3
                    or reserva > min(max_chamada, tpm)
                    or state.tokens + reserva > max_exec
                ):
                    raise ValueError("Orçamento LLM excedido")
                while True:
                    now = time.monotonic()
                    while WINDOW and now - WINDOW[0][0] >= 60:
                        WINDOW.popleft()
                    if len(WINDOW) < rpm and sum(t for _, t in WINDOW) + reserva <= tpm:
                        break
                    time.sleep(max(0.01, 60 - (now - WINDOW[0][0])))
                WINDOW.append((time.monotonic(), reserva))
                self._calls += 1
                state.tokens += reserva
                start = time.monotonic()
                try:
                    antes = self.get_token_usage_summary()
                except Exception:
                    antes = None
                ok = False
                error = None
                try:
                    result = parent(messages, *args, **kwargs)
                    ok = True
                    return result
                except Exception as exc:
                    error = type(exc).__name__
                    raise
                finally:
                    entrada_real = saida_real = None
                    try:
                        depois = self.get_token_usage_summary()
                        if antes and depois.successful_requests > antes.successful_requests:
                            entrada_real = depois.prompt_tokens - antes.prompt_tokens
                            saida_real = depois.completion_tokens - antes.completion_tokens
                            # Não liberar a reserva; contabilizar eventual excedente real.
                            extra = max(0, entrada_real + saida_real - reserva)
                            state.tokens += extra
                            if extra:
                                inicio, reservado = WINDOW.pop()
                                WINDOW.append((inicio, reservado + extra))
                    except Exception:
                        entrada_real = saida_real = None
                    with session() as db:
                        db.add(
                            ChamadaLLM(
                                execucao_id=state.execucao_id,
                                modelo=self.model,
                                entrada=entrada,
                                saida=saida,
                                entrada_real=entrada_real,
                                saida_real=saida_real,
                                latencia=time.monotonic() - start,
                                sucesso=ok,
                                erro=error,
                            )
                        )
                        db.commit()

        return retry(attempt)


class LeitorEditalCrew:
    def __init__(self, state):
        self.state = state
        config = Path(__file__).parent / "config"
        self.agents = yaml.safe_load((config / "agents.yaml").read_text())
        self.tasks = yaml.safe_load((config / "tasks.yaml").read_text())

    def _kick(self, papel, contexto, paginas=None):
        forte = papel == "leitor_edital"
        modelo = os.getenv(
            "GROQ_MODEL_FORTE" if forte else "GROQ_MODEL_RAPIDO",
            "groq/llama-3.3-70b-versatile" if forte else "groq/llama-3.1-8b-instant",
        )
        key = hashlib.sha256(
            json.dumps([modelo, papel, "v2-escopo-e-redacao", contexto], ensure_ascii=False).encode()
        ).hexdigest()
        with session() as db:
            cached = db.get(CacheLLM, key)
            if cached:
                return cached.resultado
        llm = GuardedLLM(
            model=modelo,
            api_key=os.environ["GROQ_API_KEY"],
            is_litellm=True,
            temperature=float(
                os.getenv(
                    "LLM_TEMPERATURE_EXTRACAO" if forte else "LLM_TEMPERATURE_REDACAO",
                    ".1" if forte else ".3",
                )
            ),
            max_tokens=1000,
            timeout=30,
            additional_params={"num_retries": 0},
        )
        llm._state = self.state
        agent = Agent(
            **self.agents[papel],
            llm=llm,
            allow_delegation=False,
            max_iter=1,
            max_retry_limit=0,
            tools=[EditalPdfTool(paginas=paginas or [])] if forte else [],
        )
        t = self.tasks["extrair" if forte else "resumir"]
        task = Task(**t, agent=agent, output_pydantic=AnaliseEdital if forte else None)
        output = Crew(
            agents=[agent],
            tasks=[task],
            process=Process.sequential,
            verbose=False,
            memory=False,
            planning=False,
            tracing=False,
        ).kickoff(inputs={"contexto": contexto})
        if forte:
            result = (output.pydantic or AnaliseEdital.model_validate_json(output.raw)).model_dump()
        else:
            result = "\n".join(output.raw.splitlines()[:5])[:1000]
        with session() as db:
            if not db.get(CacheLLM, key):
                db.add(CacheLLM(hash=key, resultado=result))
                db.commit()
        return result

    def analisar(self, paginas, numero=None):
        resultado = {"campos": {}, "citacoes": {}}
        if not os.getenv("GROQ_API_KEY"):
            return resultado, template({})
        paginas = [{"pagina": p["pagina"], "texto": redigir_texto(p["texto"])} for p in paginas]
        conflitos = set()
        limite = max(1, (int(os.getenv("LLM_MAX_TOKENS_CHAMADA", "6000")) - 3000) * 3)
        for page in paginas:
            for offset in range(0, len(page["texto"]), limite):
                chunk = {"pagina": page["pagina"], "texto": page["texto"][offset : offset + limite]}
                for attempt in range(2):
                    try:
                        context = dict(chunk)
                        if numero:
                            context["imovel_alvo"] = str(numero)
                            context["regra"] = (
                                "Não atribua condições de outros lotes; cite o identificador do imóvel ou aplicação explícita a todos os imóveis sem exceções."
                            )
                        raw = self._kick("leitor_edital", json.dumps(context, ensure_ascii=False), [chunk])
                        verified = validar(AnaliseEdital.model_validate(raw), [chunk], numero)
                        for k, v in verified["campos"].items():
                            if v is None or k in conflitos:
                                continue
                            if k in resultado["campos"] and resultado["campos"][k] != v:
                                resultado["campos"].pop(k)
                                resultado["citacoes"].pop(k)
                                conflitos.add(k)
                            else:
                                resultado["campos"][k] = v
                                resultado["citacoes"][k] = verified["citacoes"][k]
                        break
                    except ValidationError:
                        if attempt:
                            self.state.erros.append("Schema de edital inválido")
                    except Exception as exc:
                        self.state.erros.append(f"LLM: {type(exc).__name__}")
                        return resultado, template(resultado["campos"])
        resumo = template(resultado["campos"])
        if resultado["campos"]:
            try:
                resumo = self._kick("sintetizador_dossie", json.dumps(resultado, ensure_ascii=False))
            except Exception as exc:
                self.state.erros.append(f"Resumo: {type(exc).__name__}")
        return resultado, resumo
