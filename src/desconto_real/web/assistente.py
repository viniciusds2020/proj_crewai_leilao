"""Contrato e execução somente leitura do assistente."""

import re
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from desconto_real.domain.investimento import PremissasInvestimento
from desconto_real.web.mercado import Filtros, resumo

Numero = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Intencao = Literal["buscar", "mercado", "dossie", "avaliacao", "investimento", "comparar", "esclarecer"]


class FiltrosChat(Filtros):
    model_config = ConfigDict(extra="forbid")
    cidade: str = Field(default="", max_length=100)
    bairro: str = Field(default="", max_length=100)
    tipo: str = Field(default="", max_length=100)
    modalidade: str = Field(default="", max_length=100)
    page: Literal[1] = 1


class ContextoChat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filtros: FiltrosChat = Field(default_factory=FiltrosChat)
    selecionado: Numero | None = None
    resultados: list[Numero] = Field(default_factory=list, max_length=10)


class PerguntaChat(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    pergunta: str = Field(min_length=1, max_length=1500)
    contexto: ContextoChat = Field(default_factory=ContextoChat)
    usar_ia: bool = False


class PlanoConsulta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intencao: Intencao
    filtros: FiltrosChat = Field(default_factory=FiltrosChat)
    numero: Numero | None = None
    numeros: list[Numero] = Field(default_factory=list, max_length=3)
    limite: int = Field(default=5, ge=1, le=10)
    premissas: PremissasInvestimento = Field(default_factory=PremissasInvestimento)


def normal(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def termo(texto, valor):
    return bool(valor and re.search(r"(?<!\w)" + re.escape(normal(valor)) + r"(?!\w)", texto))


def moeda(v):
    return "—" if v is None else "R$ " + f"{v:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def pct(v):
    return "—" if v is None else f"{v * 100:.1f}%".replace(".", ",")


VALOR = r"(?:r\$\s*)?(\d[\d.,]*)(?:\s*(milhoes|milhao|mil))?"


def valor_numero(n, unidade):
    n = n.rstrip(".,")
    if "," in n:
        n = n.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", n):
        n = n.replace(".", "")
    return Decimal(n) * {"mil": 1000, "milhao": 1000000, "milhoes": 1000000}.get(unidade, 1)


def extrair_valor(texto, rotulo):
    m = re.search(rotulo + r"\s*(?:de|por|em|:|=)?\s*" + VALOR, texto)
    return valor_numero(*m.groups()[-2:]) if m else None


def rotear_local(pergunta, contexto, catalogo):
    """Vocabulário local, sem rede. Comandos não reconhecidos pedem esclarecimento."""
    q = normal(pergunta)
    anterior = contexto.filtros
    if re.search(
        r"\b(aprove|aprovar|rejeite|rejeitar|exclua|excluir|delete|compre|comprar|colete|coletar|envie)\b", q
    ):
        return PlanoConsulta(intencao="esclarecer", filtros=anterior)
    follow = bool(re.search(r"^(e\s|agora\b|somente\b|apenas\b|ate\b|filtre\b|com\s)", q)) or q.strip(
        "? "
    ) in ("quantos", "quantos imoveis", "quantos resultados")
    f = anterior.model_dump() if follow else FiltrosChat(uf=anterior.uf).model_dump()
    uf = re.search(r"\b(?:uf|estado)\s+(?:de\s+)?([a-z]{2})\b", q)
    explicit = uf[1].upper() if uf else None
    if uf:
        f["uf"] = explicit
    else:
        from desconto_real.tools.caixa_csv_tool import UFS

        ufs = UFS
        explicit = next((s for s in re.findall(r"\b[A-Z]{2}\b", pergunta) if s in ufs), None)
        if explicit:
            f["uf"] = explicit
    cidades = sorted(
        {(c["cidade"], c["uf"]) for c in catalogo if c["cidade"] and termo(q, c["cidade"])},
        key=lambda c: (-len(c[0]), c[0], c[1]),
    )
    if cidades:
        cidade, estado = next((c for c in cidades if c[1] == f["uf"]), cidades[0])
        if explicit and estado != f["uf"]:
            return PlanoConsulta(intencao="esclarecer", filtros=anterior)
        f.update(cidade=cidade, uf=estado, bairro="")
    elif f["uf"] != anterior.uf:
        f.update(cidade="", bairro="")
    for tipo in ("Apartamento", "Casa", "Terreno", "Loja", "Sala", "Galpão"):
        if termo(q, tipo) or termo(q, tipo + "s"):
            f["tipo"] = tipo
            break
    bairros = sorted(
        {
            c["bairro"]
            for c in catalogo
            if c["bairro"]
            and c["uf"] == f["uf"]
            and (not f["cidade"] or normal(c["cidade"]) == normal(f["cidade"]))
            and termo(q, c["bairro"])
        },
        key=lambda b: (-len(b), b),
    )
    if bairros:
        f["bairro"] = bairros[0]
    for rotulo, campo in (
        (r"\b(?:ate|no maximo|preco maximo)", "preco_max"),
        (r"\b(?:a partir de|preco minimo)", "preco_min"),
    ):
        m = re.search(rotulo + r"\s*" + VALOR, q)
        if m and not re.match(r"\s*(?:%|m2|m\b)", q[m.end() :]):
            f[campo] = float(valor_numero(*m.groups()[-2:]))
    for padrao, campo in (
        (r"\bate\s+(\d+(?:[.,]\d+)?)\s*m2\b", "area_max"),
        (r"\b(?:a partir de|area minima)\s+(\d+(?:[.,]\d+)?)\s*m2\b", "area_min"),
    ):
        m_area = re.search(padrao, q)
        if m_area:
            f[campo] = float(m_area[1].replace(",", "."))
    m = re.search(
        r"desconto(?:\s+liquido)?\s*(?:minimo|de|maior que|acima de|>=|:)?\s*(?:de\s+)?(\d+(?:[.,]\d+)?)\s*%",
        q,
    )
    if m:
        f["desconto_min"] = float(m[1].replace(",", "."))
    if re.search(r"\b(?:aceita[m]? financiamento|com financiamento|financiaveis|financiamento sim)\b", q):
        f["financiamento"] = "sim"
    if termo(q, "sem financiamento"):
        f["financiamento"] = "nao"
    if termo(q, "edital aprovado"):
        f["edital"] = "aprovado"
    for nivel in ("baixo", "moderado", "alto"):
        if termo(q, "risco " + nivel):
            f["risco"] = nivel
    for mod in ("venda direta online", "venda online", "licitacao aberta"):
        if termo(q, mod):
            f["modalidade"] = "licitação aberta" if mod == "licitacao aberta" else mod
            break

    numero = next(iter(re.findall(r"\b(?:DEMO-\d+|\d{13})\b", pergunta, re.I)), None)
    if numero and numero.lower().startswith("demo-"):
        numero = numero.upper()
    for palavra, index in (("primeiro", 0), ("segundo", 1), ("terceiro", 2)):
        if termo(q, palavra):
            if index >= len(contexto.resultados):
                return PlanoConsulta(intencao="esclarecer", filtros=anterior)
            numero = contexto.resultados[index]
    numero = numero or contexto.selecionado

    if re.search(r"\b(comparar|compare|comparacao)\b", q):
        intencao = "comparar"
    elif re.search(
        r"\b(roi|rentabilidade|investimento|simule|simular|simulacao|fluxo de caixa|vpl|lucro)\b", q
    ):
        intencao = "investimento"
    elif re.search(
        r"\b(avaliacao|avalie|comparaveis|benchmark|metro quadrado|preco por m2|valor de mercado)\b", q
    ):
        intencao = "avaliacao"
    elif re.search(r"\b(dossie|edital|ocupacao|ocupado|divida|debitos|detalhes|detalhe)\b", q) and numero:
        intencao = "dossie"
    elif re.search(r"\b(mercado|painel|dashboard|quantos|quantidade|distribuicao|mediana)\b", q):
        intencao = "mercado"
    elif numero and (re.search(r"\b(imovel|primeiro|segundo|terceiro)\b", q) or termo(q, numero)):
        intencao = "dossie"
    elif (
        cidades
        or follow
        or re.search(r"\b(busque|buscar|mostre|liste|listar|imoveis|apartamentos|casas|terrenos)\b", q)
    ):
        intencao = "buscar"
    else:
        intencao = "esclarecer"
    if intencao in ("avaliacao", "investimento", "dossie") and not numero:
        intencao = "esclarecer"
    numeros = list(dict.fromkeys(re.findall(r"\b(?:DEMO-\d+|\d{13})\b", pergunta, re.I)))
    numeros = [n.upper() if n.lower().startswith("demo-") else n for n in numeros]
    if intencao == "comparar":
        ordinais = [
            contexto.resultados[i]
            for i, palavra in enumerate(("primeiro", "segundo", "terceiro"))
            if i < len(contexto.resultados) and termo(q, palavra)
        ]
        numeros = numeros or ordinais or contexto.resultados[:3]
        if len(numeros) < 2 or len(numeros) > 3:
            intencao = "esclarecer"
    else:
        numeros = []
    premissas = {}
    if intencao == "investimento":
        for rotulo, campo in (
            (r"\brevenda", "preco_revenda"),
            (r"\breforma", "reforma"),
            (r"\baluguel(?: mensal)?", "aluguel_mensal"),
            (r"\bcusto mensal", "custo_mensal"),
            (r"\blance", "lance"),
            (r"\bfinanciado", "financiado"),
        ):
            v = extrair_valor(q, rotulo)
            if v is not None:
                premissas[campo] = v
        m = re.search(r"\b(\d+)\s*meses\b", q)
        if m:
            premissas["horizonte_meses"] = int(m[1])
    limite = re.search(r"\b(?:top|primeiros|liste|mostre|busque)\s+(\d{1,2})\b", q)
    try:
        return PlanoConsulta(
            intencao=intencao,
            filtros=f,
            numero=numero,
            numeros=numeros,
            limite=min(10, max(1, int(limite[1]))) if limite else 5,
            premissas=premissas,
        )
    except ValueError:
        return PlanoConsulta(intencao="esclarecer", filtros=anterior)


def link(numero, secao=""):
    # Número validado pelo formato do cadastro/contrato, apenas caminhos internos.

    return "/imovel/" + quote(str(numero), safe="") + secao


def item_card(r):
    i, p = r["imovel"], r["precificacao"]
    return dict(
        titulo=f"{i['cidade']} · {i['bairro']} · {i['numero_caixa']}",
        detalhes=[
            f"{i['tipo']} · {i['modalidade']}",
            f"Preço mínimo: {moeda(i['preco_minimo'])}",
            f"Custo estimado: {moeda(p['custo_total'])}",
            f"Desconto líquido: {pct(p['desconto_liquido'])}",
            f"Sinais de risco: {r['risco']['nivel']} ({r['risco']['pontos']}/100)",
            "Edital aprovado" if r["analisado"] else "Edital sem revisão aprovada",
        ],
        links=[
            {"rotulo": "Dossiê", "url": link(i["numero_caixa"])},
            {"rotulo": "Avaliação", "url": link(i["numero_caixa"], "/avaliacao")},
            {"rotulo": "Simular", "url": link(i["numero_caixa"], "/investimento")},
        ],
    )


def executar(plano, contexto, servicos):
    """As funções de leitura são fornecidas pelo app; não há ferramentas arbitrárias."""
    intencao = plano.intencao
    resposta = dict(
        mensagem="", itens=[], contexto=contexto.model_copy(deep=True), plano=plano, avisos=[], total=None
    )
    c = resposta["contexto"]
    if intencao in ("buscar", "mercado"):
        rows = servicos["mercado"](plano.filtros)
        c.filtros = plano.filtros
        c.selecionado = None
        resposta["total"] = len(rows)
        if intencao == "buscar":
            selecionados = rows[: plano.limite]
            c.resultados = [r["imovel"]["numero_caixa"] for r in selecionados]
            resposta["mensagem"] = (
                f"Encontrei {len(rows)} imóveis; exibindo {len(selecionados)} por desconto líquido estimado."
            )
            resposta["itens"] = [item_card(r) for r in selecionados]
        else:
            c.resultados = []
            m = resumo(rows)
            resposta["mensagem"] = f"Mercado filtrado: {m['total']} imóveis ativos e precificados."
            resposta["itens"] = [
                {
                    "titulo": "Indicadores",
                    "detalhes": [
                        f"Preço mínimo mediano: {moeda(m['preco_mediano'])}",
                        f"Desconto líquido médio: {pct(m['desconto_medio'])}",
                        f"Desconto negativo: {m['negativos']}",
                        f"Editais aprovados: {m['aprovados']}",
                        f"PDFs disponíveis: {m['editais_disponiveis']}",
                    ],
                    "links": [],
                }
            ]
            resposta["itens"] += [
                {
                    "titulo": "Cidades com maior volume",
                    "detalhes": [f"{x['nome']}: {x['total']}" for x in m["cidades"][:5]],
                    "links": [],
                }
            ]
        resposta["avisos"].append(
            "Confira os filtros interpretados; no modo local, termos desconhecidos podem não ser reconhecidos. Ordenação e desconto não constituem recomendação de compra."
        )
    elif intencao == "comparar" and len(plano.numeros) >= 2:
        resposta["mensagem"] = (
            "Comparação das condições calculadas pela plataforma, sem recomendar aquisição."
        )
        resposta["itens"] = [item_card(servicos["dossie"](n)) for n in dict.fromkeys(plano.numeros)]
        c.resultados = list(dict.fromkeys(plano.numeros))
        c.selecionado = None
    elif intencao in ("dossie", "avaliacao", "investimento") and plano.numero:
        n = plano.numero
        r = servicos["dossie"](n)
        c.selecionado = n
        resposta["itens"].append(item_card(r))
        if intencao == "dossie":
            resposta["mensagem"] = "Dossiê e evidências disponíveis."
            detalhes = [
                "Nenhuma informação jurídica liberada." if not r["analisado"] else "Revisão humana aprovada."
            ]
            if r["analisado"]:
                for k, cit in r["citacoes"].items():
                    if r["campos"].get(k) is not None:
                        detalhes.append(f"{k}: {r['campos'][k]} — p. {cit['pagina']}: {cit['trecho']}")
            detalhes.extend(r["alertas"])
            if r["edital_hash"]:
                detalhes.append("SHA-256: " + r["edital_hash"])
            resposta["itens"].append(dict(titulo="Edital", detalhes=detalhes, links=[]))
        elif intencao == "avaliacao":
            resposta["mensagem"] = "Referências de imóveis semelhantes; não são preços de venda confirmados."
            for b in servicos["avaliacao"](n)["benchmarks"]:
                detalhes = (
                    [
                        f"Amostra: {b['amostra']} · {b['escopo']}",
                        f"Mediana/m²: {moeda(b['mediana_m2'])}",
                        f"Referência: {moeda(b['referencia_central'])}",
                        f"Faixa P25–P75: {moeda(b['faixa_inferior'])} – {moeda(b['faixa_superior'])}",
                    ]
                    if b["status"] == "disponivel"
                    else [b["motivo"]]
                )
                resposta["itens"].append(
                    dict(
                        titulo=b["rotulo_fonte"],
                        detalhes=detalhes,
                        links=[{"rotulo": "Comparáveis", "url": link(n, "/avaliacao")}],
                    )
                )
        else:
            v = servicos["investimento"](n, plano.premissas)
            b = v["cenarios"][1]
            p = v["premissas"]
            resposta["mensagem"] = (
                "Simulação hipotética. Confira as premissas antes de interpretar o resultado."
            )
            resposta["itens"].append(
                dict(
                    titulo="Cenário base",
                    detalhes=[
                        f"Lance: {moeda(p['lance'])} · revenda: {moeda(p['preco_revenda'])} ({v['origem_preco_revenda']})",
                        f"Reforma: {moeda(p['reforma'])} · aluguel mensal: {moeda(p['aluguel_mensal'])}",
                        f"Prazo: {p['horizonte_meses']} meses · financiado: {moeda(p['financiado'])}",
                        f"Capital inicial: {moeda(v['capital_inicial'])}",
                        f"Lucro/prejuízo: {moeda(b['lucro'])}",
                        f"ROI acumulado: {pct(b['roi'])}",
                        f"VPL: {moeda(b['vpl'])}",
                        f"Equilíbrio: {moeda(v['preco_equilibrio'])}",
                    ],
                    links=[
                        {
                            "rotulo": "Revisar todas as premissas",
                            "url": link(n, "/investimento") + "?" + urlencode(p),
                        }
                    ],
                )
            )
            resposta["premissas_aplicadas"] = p
            resposta["avisos"].extend(v["alertas"])
            resposta["avisos"].append(
                "Somente lance, revenda, reforma, aluguel, custo mensal, financiado e horizonte em meses são extraídos localmente; demais premissas usam valores padrão. Revise no simulador."
            )
    else:
        resposta["mensagem"] = (
            "Informe uma cidade e os filtros ou selecione um imóvel. "
            "Exemplos: 'Apartamentos em Niterói até R$ 300 mil', "
            "'Quantos imóveis em Niterói?', 'Detalhes do primeiro', "
            "'Avaliação do primeiro', 'Simule investimento do primeiro'."
        )
    return resposta
