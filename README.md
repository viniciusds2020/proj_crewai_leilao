# Desconto Real — v0.7 Monitoramento Inteligente

MVP informativo de imóveis da Caixa — desconto líquido estimado, não desconto de vitrine. **Agente propõe; Flow decide; código calcula; humano aprova.** Não executa lances nem recomenda investimentos.

## Subida local em três comandos

Python 3.12 recomendado. Na raiz do projeto:

```bash
cp .env.example .env
python -m pip install -e '.[dev]'
python -m desconto_real.main coletar --uf RJ && python -m desconto_real.main servir
```

Acesse http://localhost:8000. A demonstração é padrão e usa exclusivamente registros fictícios do RJ (IDs DEMO-*), claramente separados de dados oficiais. Para o admin, configure um ADMIN_TOKEN forte no .env; em /admin, usuário qualquer e senha igual ao token. Em produção use HTTPS e controle de acesso de infraestrutura.

Docker (um serviço): `cp .env.example .env`, configure o token, `docker compose up -d --build`, depois `docker compose exec desconto-real python -m desconto_real.main coletar --uf RJ`. Dados persistidos em ./data. A porta fica ligada a localhost.

## Arquitetura

```mermaid
flowchart TD
  A[Coletar CSV e upsert] --> B[Normalizar]
  B --> C{Router determinístico}
  C -->|15% ou mais, até teto| X[Busca restrita do PDF oficial]
  X --> Y[Cache local e SHA-256]
  Y --> D[Crew lê edital com citações]
  C -->|Abaixo de 15% ou avaliação inválida| E[Precificar em código]
  D --> E
  E --> F[Feed estimado e rascunhos]
  F --> G[Revisão humana]
  G -->|Aprovação| H[Aplicar condições citadas e recalcular]
```

CrewAI e crewai-tools 1.15.56 (PyPI, 28/12/2026), provider Groq via extra litellm. Flow nativo com @persist(), @start(), @listen(), @router() e estado Pydantic. Audit trail em execucao_flow a cada etapa, incluindo ID nativo do Flow; persistência nativa permite inspecionar estado. Para retomada operacional após interrupção, execute novo kickoff (upsert idempotente); retomada automática de etapa interrompida não implementada. SQLite por padrão, configurável via DATABASE_URL (PostgreSQL com postgresql+psycopg://; não validado em servidor real). Sem chave Groq, nenhum agente é instanciado; todos os imóveis são precificados em modo conservador. Rascunhos sem citação não podem ser aprovados. As condições extraídas são usadas para precificação pública **somente após aprovação**.

## Fontes e validação

- Caixa: página oficial de busca (https://venda-imoveis.caixa.gov.br/sistema/busca-imovel.asp) e lista completa por UF (https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp). Em 28/12/2026 a página de download abriu no navegador, oferecendo o seletor `cmb_estado` (RJ, demais UFs e Todos) e botão Próximo, sem dados pessoais; o download do arquivo e seu conteúdo não puderam ser confirmados. URL direta presumida, configurável em CAIXA_CSV_URL: https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_{uf}.csv. **Download automatizado implementado e testado com mock, mas não confirmado em produção:** tentativa direta no navegador Brave em 28/12/2026 retornou ERR_BLOCKED_BY_CLIENT. Nenhum bloqueio foi contornado. O CSV oficial fornecido pelo usuário (gerado em 24/12/2026) foi validado em importação manual: 5.045 registros únicos, 41 cidades, latin-1, separador ;, cabeçalho de 12 colunas. A fixture sintética preserva o formato sem publicar o arquivo original. Com DEMO_MODE=false, indique CAIXA_CSV_FILE para importação manual, ou deixe vazio para download direto. Em falha real, a execução registra falha, não substitui nem encerra registros reais. Cache bruto SHA-256; demonstração separada de produção.
- Editais: descoberta do link público na página oficial do imóvel, validada em 28/12/2026 no navegador para um imóvel do CSV do RJ. O botão 'Baixar edital e anexos' usa o atributo onclick ExibeDoc('/editais/...PDF'); ao clicar, abriu um PDF em https://venda-imoveis.caixa.gov.br/editais/. O parser só aceita links rotulados como edital no host oficial, path /editais/ e extensão PDF; nunca executa JavaScript. PDF via HTTPS caixa.gov.br, sem redirects, até 15 MB/200 páginas. Sem URL ou texto extraível, indisponível/sem_texto. Não faz OCR nem scraping de agregadores. Leiloeiros externos ainda desabilitados. Cache binário local optativo; texto integral não armazenado no banco.
- ITBI: alíquotas municipais não verificadas nesta sessão. Usa provisão padrão de 3% para todas as cidades (estimativa, não regra tributária). Edite config/itbi.json com alíquotas confirmadas pela autoridade municipal, por exemplo {"Cidade": 0.03}. Não é parecer jurídico ou tributário.

### Importar CSV oficial baixado manualmente

1. Abra a [lista completa da Caixa](https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp), escolha RJ e salve o CSV completo.
2. Copie para `data/Lista_imoveis_RJ.csv`. Em `.env`, defina:

```dotenv
DEMO_MODE=false
CAIXA_CSV_FILE=data/Lista_imoveis_{uf}.csv
```

3. Execute `python -m desconto_real.main coletar --uf RJ`. O Flow usa as mesmas validações, hash, upsert e precificação da integração automática. Use somente o CSV oficial **completo e atualizado** da UF; arquivos parciais podem encerrar imóveis ausentes. Não agende importação manual sem atualizar o CSV. Para voltar ao download automático, esvazie CAIXA_CSV_FILE. O formulário de busca é somente fonte de consulta individual, não automatizamos CPF, telefone ou consentimento. O CSV oficial contém links para páginas de imóvel, mas não URLs diretas de editais. A V0.2 descobre PDFs via links oficiais, com teto de candidatos. Sem PDF/texto não há análise jurídica. Para testar o CSV offline, configure EDITAL_DESCOBERTA_ENABLED=false. Tipo e áreas são interpretados da descrição (privativa, depois total/terreno para construções; terreno prioriza área do lote), com zero tratado como desconhecido. Financiamento é informação da lista Caixa, separada da confirmação em edital. A modalidade edital único é preservada sem inferir número do leilão.

## Groq

Catálogo oficial verificado em 28/12/2026: https://console.groq.com/docs/models. Os modelos abaixo estão listados como **Enterprise**; disponibilidade depende da conta. Se não habilitados, configure um modelo vigente acessível no console. Sem credencial ou em falha, o projeto continua com template.

```dotenv
GROQ_API_KEY=
GROQ_MODEL_RAPIDO=groq/llama-3.1-8b-instant
GROQ_MODEL_FORTE=groq/llama-3.3-70b-versatile
LLM_MAX_TOKENS_EXECUCAO=200000
LLM_MAX_TOKENS_CHAMADA=6000
GROQ_RPM_LIMITE=5
GROQ_TPM_LIMITE=12000
MAX_CANDIDATOS=20
LLM_TEMPERATURE_EXTRACAO=0.1
LLM_TEMPERATURE_REDACAO=0.3
```

Leitor forte, sintetizador rápido. Chunks por página, citações literais verificadas contra o texto, campos contraditórios descartados. Em edital compartilhado, só aceita citação com identificador do imóvel alvo ou aplicação explícita a todos os imóveis, sem exceções identificadas. Mascaramento básico de CPFs, CNPJs, telefones e e-mails antes da Crew; não garante anonimização (por exemplo nomes livres). Requer revisão de privacidade antes de habilitar Groq real. Cache de prompt separado por imóvel. Validação literal não comprova por si só significado jurídico: revisão humana obrigatória. Resumo LLM restrito ao admin. Cache SHA-256 de modelo + papel + versão de prompt + contexto; sem chaves nos logs. Guard de chamadas serializadas, janela móvel de 60s, reserva conservadora de caracteres/3 + 400 + max_tokens, limita entrada+saída antes da chamada, inclui retries. Estimativa conservadora não é contabilidade exata; tokens reais são registrados quando a API fornece métricas, sem logs de prompts. Nenhum teste usa Groq real. Retry exponencial com jitter apenas 429/5xx/timeout e Retry-After numérico, no máximo 3 tentativas; até 2 tentativas de schema. Verifique limites e preços da conta em https://console.groq.com/docs/rate-limits e https://groq.com/pricing/; free tier pode mudar. Produção exige validação de consumo, privacidade, tratamento de editais e limites reais.

## V0.2 — descoberta, cache e observabilidade

```dotenv
DEMO_MODE=false
CAIXA_CSV_FILE=
CAIXA_INTERVALO_SEGUNDOS=1
EDITAL_DESCOBERTA_ENABLED=true
EDITAL_CACHE_TTL_SEGUNDOS=86400
EDITAL_CACHE_DIR=data/editais
MAX_CANDIDATOS=20
COLETA_HORA=8
COLETA_MINUTO=0
```

Apenas o Flow consulta a fonte: HTTP com limite de bytes, intervalo entre requisições, sem redirects; Crew recebe texto em memória. Os candidatos elegíveis não tentados são priorizados; os demais são rotacionados pela data da última tentativa, ordenados por desconto dentro de cada prioridade. Isso evita que uma lista diária sempre favoreça o mesmo grupo, mas não garante atualização de todos os candidatos em prazo curto. Para revalidar um edital, aguarde a rotação ou rode coleta adicional com teto adequado e respeite a fonte.

PDFs ficam exclusivamente no volume local, sob nome derivado do hash da URL, arquivo temporário privado e substituição atômica; TTL define atualização, não a eliminação de arquivos antigos. Para desativar cache em disco use EDITAL_CACHE_TTL_SEGUNDOS=0 e remova os PDFs antigos conforme sua política de retenção. Não compartilhe o diretório, não publique documentos reais; use armazenamento protegido e políticas de retenção em produção. O hash do conteúdo é auditado. Se o documento está legível e o hash for idêntico, preserva análise/aprovação existente sem gastar novos tokens. PDF mudado, inacessível ou ambíguo invalida a confirmação anterior quando o candidato é reprocessado e retorna para rascunho. A validade jurídica não é comprovada por hash nem por citação: revisão humana essencial.

Validação V0.2: navegador confirmou o atributo ExibeDoc e a abertura de PDF oficial. A etapa HTTP e a leitura de PDF são verificadas com transporte mockado e PDF sintético. O CSV entregue pelo usuário foi novamente importado offline com descoberta desabilitada: 5.045 imóveis e preços persistidos, zero erros. Não houve requisições reais da aplicação a Caixa/Groq durante os testes.

## CLI, API e agendamento

`python -m desconto_real.main coletar --uf RJ` (contagens no estado final). Troque RJ por outra UF oficial após validar a fonte e alterar DEMO_MODE=false; fixture disponível apenas RJ. Agendador: `python -m desconto_real.main agendar --uf RJ` em processo exclusivo, às 08:00 America/Sao_Paulo (COLETA_HORA e COLETA_MINUTO ajustáveis), registro de uma tentativa por dia/UF e modo; mantenha apenas um processo agendador (sem coordenação distribuída) e não use cron junto. Em produção, DEMO_MODE=false e CAIXA_CSV_FILE vazio; o agendador rejeita arquivo manual para evitar reimportar lista obsoleta. Alternativa cron: `0 8 * * * cd /caminho/projeto && .venv/bin/python -m desconto_real.main coletar --uf RJ`. 

API:
- GET /api/imoveis (paginação via page e limit, padrão 100, total em X-Total-Count; cidade aceita acentos ou não), /api/imoveis/{numero}, /api/saude. A página web exibe 30 imóveis por página; sem filtro de desconto, inclui também descontos negativos abaixo de -100%.
- POST /api/imoveis/{numero}/simular, corpo {"lance": 150000}.
- POST /api/admin/coletar, corpo {"uf":"RJ"}, header Authorization: Bearer $ADMIN_TOKEN, retorna id.
- GET /api/admin/execucoes/{id}, com mesmo header: estado, eventos de editais por imóvel (status, origem, hash, páginas, bytes, latência, cache, erro) e chamadas LLM com reservas e uso real quando disponível.
- POST /api/admin/dossies/{numero}/aprovar ou rejeitar.
- /admin (Basic, token como senha), /sobre, /imovel/{numero}, / (feed).

Premissas editáveis: config/premissas.json e config/itbi.json. ITBI = taxa × max(lance, avaliação × 0,8), base conservadora de simulação, não base fiscal confirmada. Comissão padrão 5% leilão/licitação e 0% venda online/direta; registro 1,5% do lance, provisão de débitos 3% da avaliação, desocupação 2% se ocupado e 1% se desconhecido. Custo total soma seis componentes, arredondados em centavos; desconto líquido = 1 − custo total / avaliação. Ranking de ativos com avaliação positiva. Não considera reforma, custo de financiamento, liquidez, preço real de revenda ou tributos de alienação.

## Testes e limites

```bash
ruff check .
pytest -q
```

Testes offline: parser, ciclo de upsert/encerramento, cálculo manual, router, auditoria, fallback e retry mockados, aprovação e simulação. CI GitHub Actions incluída; instalação e execução local validadas. CSV oficial validado offline em importação manual; sem teste de download automatizado da Caixa ou Groq real, sem envio real de alertas nos testes históricos (V0.7 adiciona fila e SMTP opt-in), sem OCR, sem integração com leiloeiros externos, sem lances, migrações aditivas das colunas financiamento_caixa, metadados de edital e uso real LLM; versionamento de schema completo ainda ausente, sem autenticação multiusuário, sem retomada automática de etapa. Não apague a base se houver histórico; cada coleta preserva o cadastro de imóveis encerrados. Resultados de preço/edital atuais são atualizados por imóvel; versionamento integral dos dossiês é evolução futura.

**Estimativa informativa. Confira edital e matrícula. Não é recomendação de investimento.**

## V0.3 — inteligência de mercado

- Painel em `/dashboard` e JSON em `/api/dashboard`: volume, mediana do preço mínimo,
  média do desconto líquido, negativos, PDFs disponíveis e revisão aprovada; distribuições
  por cidade, modalidade, tipo, preço, financiamento e sinais de risco.
- Feed e painel compartilham o universo de imóveis ativos, precificados, com avaliação
  positiva, UF e modo real/demo. Os filtros de cidade/bairro/tipo ignoram acentos e caixa;
  áreas desconhecidas são excluídas se o filtro de área estiver preenchido.
- `/api/imoveis` mantém a lista paginada e o cabeçalho X-Total-Count após todos os filtros.
  Novos parâmetros: bairro, tipo, area_min, area_max, financiamento (sim/nao/desconhecido),
  edital (disponivel/indisponivel/aprovado), risco (baixo/moderado/alto).
- Dossiê apresenta score explicável (0–100, não calibrado como probabilidade):
  25 pontos sem revisão aprovada, ocupação 30 (20 sem evidência), débitos do comprador
  25 (20 sem evidência), desconto líquido negativo/indisponível 20.
  As classes são baixo (<25), moderado (25–49) e alto (>=50). Ocupação e débitos só são
  confirmados com aprovação e citações específicas. Ausência de sinais não garante segurança.
  Pesos heurísticos iniciais; não são um modelo estatístico validado.
- Nenhuma migração de banco necessária. Consulta conjunta evita N+1 e calcula sinais
  e agregações em memória por UF; para volumes maiores, evoluir para materialização/indexação.
- CrewAI Flow e trilha documental V0.2 preservados.

Validação V0.3: 30 testes automatizados aprovados e Ruff sem erros. Importação offline
do CSV oficial RJ fornecido pelo usuário (24/12/2026): 5.045 imóveis em 41 cidades,
60 em Niterói, 68 com financiamento informado como aceito, 1.301 com desconto
líquido negativo e 3.740 com desconto líquido >=15%. Mediana do preço mínimo R$
102.831,13 e desconto líquido médio 18,52%. API, HTML e consistência entre totais
filtrados do painel e feed verificados. Sem chamadas reais à Caixa/Groq nesta
validação e sem editais aprovados na amostra; todos os imóveis receberam sinal alto
por falta de evidência documental. A suíte usa citações/PDFs simulados.

## V0.4 — Investment Intelligence

Em qualquer imóvel, **Simular investimento** abre `/imovel/{numero}/investimento`.
A API `POST /api/imoveis/{numero}/investimento` recebe um JSON de premissas
(exemplo exclusivamente ilustrativo):

```json
{
  "lance": 100000,
  "preco_revenda": 150000,
  "reforma": 10000,
  "custos_extras_compra": 5000,
  "horizonte_meses": 12,
  "aluguel_mensal": 1000,
  "meses_sem_aluguel": 2,
  "custo_mensal": 500,
  "comissao_venda_pct": 5,
  "custos_venda_fixos": 2500,
  "financiado": 0,
  "juros_mensais_pct": 0,
  "prazo_financiamento": 240,
  "amortizacao": "PRICE",
  "taxa_desconto_mensal_pct": 0,
  "variacao_revenda_pct": 10
}
```

- O precificador V0.3 continua responsável por lance, comissão de compra, ITBI,
  registro, provisões de débitos e desocupação. Reforma e extras de compra são
  adicionados no mês 0, sem duplicar os custos já computados.
- Lance inicial = preço mínimo; revenda inicial = avaliação Caixa (não preço
  confirmado de mercado). Demais custos, juros e receitas iniciam em zero,
  horizonte em 12 meses, sensibilidade de revenda em 10%. Revise todos os valores.
- SAC e Price, juros mensais efetivos constantes, sem correção monetária, CET,
  seguros automáticos ou tarifas; prestação e juros em centavos. Limite de
  financiamento = lance; prazo de contrato até 420 meses; horizonte até 120
  meses. A venda ocorre depois da operação do último mês, com quitação do saldo
  anterior à venda. Simulação não garante elegibilidade.
- Fluxos do mês 0 e mensais, incluindo o impacto de vacância inicial. Não assume
  valorização, reajuste de aluguel, inflação ou cálculo fiscal automático.
- Lucro = soma dos fluxos; ROI acumulado = lucro / (capital inicial + saídas
  operacionais negativas + eventual saída líquida negativa), sem compensar
  aportes com retiradas anteriores. Não anualizado. Se não há aportes, ROI nulo.
  Necessidade máxima de caixa considera o maior déficit acumulado, inclusive
  imediatamente antes da venda. VPL usa taxa de desconto mensal informada
  (zero = lucro nominal). Equilíbrio = preço de revenda nominal que cobre os
  fluxos e custos de saída. Três cenários variam somente o preço de saída.
- Valores decimais da nova API são serializados como strings para preservar
  precisão monetária. As demais APIs mantêm contrato anterior. Sem migração,
  sem persistência de simulações e sem alteração do CrewAI Flow.
- Testes: 39 aprovados, Ruff OK. Smoke test offline em 3 imóveis reais de Niterói
  da base RJ previamente importada (24/12/2026), 6 cenários à vista/financiados
  e 3 páginas HTML; conferido fechamento em centavos e ordenação de sensibilidade.
  Sem requisições reais à Caixa ou Groq nesta etapa.

## V0.5 — Property Valuation Intelligence

Acesse **Avaliação comparativa** no dossiê ou `GET /imovel/{numero}/avaliacao`.
A API em `GET /api/imoveis/{numero}/avaliacao` devolve dois benchmarks separados:
avaliações da Caixa e preços mínimos anunciados na Caixa (estes últimos limitados
à mesma modalidade de venda). Não são preços de transações de mercado.

- A coluna aditiva `imovel.area_base` (privativa, total, terreno ou nulo) registra
  a natureza da metragem identificada na descrição oficial. Um campo genérico
  de área que não coincide com a metragem identificada permanece sem base.
  Registros anteriores ficam nulos, sem inferência; **execute nova coleta oficial
  completa** para preencher a coluna. Não é necessário apagar o banco.
- Comparáveis: mesma UF, município, tipo normalizado e base de área, área positiva
  no intervalo de ±30%, preço positivo, exclusão do próprio imóvel. Somente ativos
  no mesmo modo real/demo. Prioridade ao bairro com no mínimo 5 observações;
  se insuficiente, expande apenas ao município. Até 30 mais próximos em área,
  desempate por referência; sem amostra suficiente, nenhuma estimativa.
- Mediana do preço por m² multiplicada pela área do alvo; percentis 25 e 75
  interpolados linearmente (tipo 7), faixa empírica, não intervalo de confiança.
  IQR/mediana descreve heterogeneidade. Diferença = 1 - preço (ou custo total
  estimado) / referência central. Mediana robusta a extremos, sem exclusões
  automáticas de outliers. Referências distintas não garantem independência.
- Amostra externa informada manualmente: formulário CSV separado por ponto e
  vírgula ou `POST /api/imoveis/{numero}/avaliacao` com JSON de até 500 registros.
  Fonte obrigatória `externo_anuncio` ou `externo_transacao`, nunca misturadas
  no mesmo cálculo, observações dos últimos 365 dias (inclusive), sem acesso
  automático a portais, verificação independente ou persistência.

Exemplo de estrutura JSON (dados fictícios; mínimo de 5 comparáveis elegíveis
para emitir estimativa):

```json
{
  "fonte": "externo_anuncio",
  "comparaveis": [
    {
      "referencia": "referencia-ficticia-1",
      "uf": "RJ",
      "cidade": "Niterói",
      "bairro": "Icaraí",
      "tipo": "Apartamento",
      "area_base": "privativa",
      "area_m2": "80.00",
      "preco": "450000.00",
      "data_observacao": "2026-12-24"
    }
  ]
}
```

Cabeçalho do CSV: `referencia;uf;cidade;bairro;tipo;area_base;area_m2;preco;data_observacao`.
Números com ponto decimal, datas ISO AAAA-MM-DD, referências únicas. Dados
externos não verificados; não fornecer informação pessoal desnecessária.
Valores Decimal serializados como strings nas novas APIs. O botão de uso
na simulação V0.4 exige ação explícita e conserva o preço como hipótese;
não modifica o score de risco nem a avaliação Caixa.

**Limitações:** não controla andar, conservação, vagas, amenidades, ocupação,
data original da avaliação ou efeito temporal nos preços. Apenas um benchmark
estatístico exploratório, não AVM calibrado nem laudo de avaliação. Não há
integração automática com dados externos. CrewAI nativo preservado.

Validação: 45 testes aprovados e Ruff OK. Nova importação offline do CSV RJ
de 24/12/2026: 5.045 imóveis, 4.967 com área privativa, 77 de terreno e um
sem base identificada. 120 benchmarks nos 60 imóveis de Niterói:
37 referências de avaliação Caixa disponíveis, 23 insuficientes; 29
referências de preço mínimo disponíveis, 31 insuficientes. Conferidos
percentis, tamanho da amostra, ausência do próprio imóvel e base da área;
páginas HTML com e sem estimativa verificadas. Dados externos testados com
amostras sintéticas, sem chamadas reais à Caixa/Groq/portais nesta etapa.

## V0.6 — Agentic Real Estate Advisor

Acesse **Assistente** em `/assistente`; a API `POST /api/assistente` recebe:

```json
{
  "pergunta": "Apartamentos em Niterói até R$ 300 mil com desconto mínimo de 15%",
  "usar_ia": false
}
```

Envie o objeto `contexto` devolvido pela API na próxima pergunta. O contexto
contém filtros tipados, imóvel selecionado e até 10 referências recentes;
não há histórico persistido de conversas no aplicativo. A interface mantém
esse estado em memória até iniciar nova conversa ou recarregar a página.

Intenções permitidas: buscar, mercado, dossie, avaliacao, investimento,
comparar (até três imóveis) e esclarecer. Exemplos:

- "Quantos imóveis em Niterói?"
- "Apartamentos em Niterói até R$ 300 mil com desconto mínimo de 15%"
- "Agora até R$ 200 mil"
- "Detalhes do primeiro"
- "Avaliação do primeiro"
- "Simule investimento do primeiro com reforma de 10 mil e 12 meses"
- "Compare os primeiros"

**Modo local:** sem chamadas LLM, vocabulário limitado de PT-BR e filtros
conhecidos (cidade/bairro da base, UF, tipo, preço/área, desconto, financiamento,
modalidade, risco e edital aprovado). Termos não reconhecidos podem ser
ignorados; o plano/filtros efetivamente usados são devolvidos para revisão.
Premissas financeiras reconhecidas localmente: lance, revenda, reforma,
aluguel, custo mensal, financiado e horizonte; demais valores são os defaults
hipotéticos da V0.4. Link abre o simulador com as premissas efetivamente usadas
para revisão. Não automatiza compra, aprovação, coleta ou alteração.

**Modo CrewAI/Groq opt-in:** configure `ADVISOR_LLM_ENABLED=true`,
`GROQ_API_KEY` e opcionalmente `ADVISOR_GROQ_MODEL` no ambiente local (não
compartilhe chaves); selecione o checkbox na interface ou envie `usar_ia:true`.
Planejamento por CrewAI nativo: especialista de intenção (pesquisador, mercado,
documental, avaliação, financeiro, comparação ou intenção geral) e supervisor
sequencial, ambos com saída Pydantic e sem ferramentas. Os agentes não
consultam diretamente o banco, não avaliam evidência bruta, não escrevem SQL
e não geram fatos/respostas financeiras. O código valida o plano, bloqueia
referências não presentes na pergunta/contexto, ignora premissas financeiras
do LLM e executa os serviços somente leitura; responde com cartões
determinísticos e links de origem, nunca com texto financeiro inventado
pelo modelo. Sem IA, em erro ou se ocupado, usa o plano local.

A pergunta/contexto tipado (com mascaramento conservador de dados pessoais)
é enviado ao provedor somente no modo opt-in; não enviar informações
pessoais/credenciais. Não são enviados PDFs, citações nem resultados do banco
ao LLM. Sem registro de pergunta no audit do aplicativo; a biblioteca/provedor
podem ter políticas próprias. GuardedLLM reaproveita orçamento, limites RPM/TPM,
máximo de três tentativas por instância, timeout e trilha de chamadas.
Só uma sessão Crew do assistente por processo entra simultaneamente; não
expor API com credenciais habilitadas à internet sem autenticação e limites
adicionais (Docker por padrão liga porta a localhost).
Execuções `ConsultorCrew` são auditáveis no admin sem misturar a última
coleta na saúde. Nenhuma migração nova. Crew e Flow documentais preservados.

Validação: 49 testes locais aprovados e Ruff OK. Testes incluem Crew nativa
com kickoff simulado, resposta sem chave, referência inventada bloqueada,
aprovação humana e isolamento real/demo. Smoke test no banco RJ previamente
importado de 24/12/2026: conversa de sete perguntas, contagem 60 em Niterói,
31 apartamentos com preço até R$ 300 mil e desconto líquido >=15%,
25 ao reduzir teto para R$ 200 mil, dossiê, avaliação, simulação e comparação
com contexto; HTML verificado. Sem teste de chamadas reais ao Groq ou Caixa
nesta versão. O modo local não é um NLP geral nem aconselhamento financeiro.

## V0.7 — Opportunity Monitoring

Acesse `/monitoramento` com ADMIN_TOKEN (autenticação Basic ou Bearer).
É um painel de administração de instalação única, não multi-tenant. Não expor
à Internet sem autenticação e controles de produção. Dados real/demo isolados.
A API `GET /api/admin/monitoramento` lista regras, favoritos, eventos e digests.
Crie regras com `POST /api/admin/monitoramento/regras`, desative por
`POST /api/admin/monitoramento/regras/{id}/desativar` e adicione/remova favoritos
com `POST /api/admin/monitoramento/favoritos/{numero}/adicionar` ou `/remover`.
O histórico individual é acessível em `/imovel/{numero}/historico` e
`GET /api/imoveis/{numero}/historico`; sem destinatários ou regras no endpoint público.

- Event sourcing leve: um evento por imóvel e coleta quando entra, reativa, muda
  preço/avaliação ou sai da lista. Se preço e avaliação mudarem juntos, o tipo
  prioriza preço, mas ambos os valores são armazenados. Base existente recebe
  referência inicial na coleta seguinte, não falsos novos anúncios. Reimportação
  idêntica não gera novo evento. Sem histórico anterior à instalação da V0.7.
- Regras ativas na data da coleta, no mesmo modo e UF, com cidade normalizada,
  teto de preço mínimo anunciado, desconto líquido mínimo sobre avaliação (em
  pontos percentuais) e filtro opcional de favoritos. Digests separados por
  regra/coleta, idempotentes, com total completo e até 100 itens exibidos;
  histórico mantém todos os eventos. Favorito sozinho não envia e-mail:
  combine com regra de favoritos. Regra desativada cancela envio pendente.
- Ao final da precificação, eventos recebem desconto calculado e alertas são
  gerados na mesma transação. Coleta vazia/falha não encerra a lista. Se a
  precificação falhar após a coleta, os eventos ficam registrados sem alerta;
  não há replay automático de coletas incompletas. Não execute coletas
  simultâneas para a mesma UF (agendador único).
- E-mail: `MONITOR_EMAIL_ENABLED=false` por padrão; `SMTP_HOST`, `SMTP_PORT`,
  `SMTP_MODE=starttls|ssl`, `SMTP_FROM`, `SMTP_USERNAME`, `SMTP_PASSWORD`.
  TLS obrigatório, nada de chaves no repositório. Regra exige autorização
  expressa e destinatário válido. DEMO_MODE nunca envia. O CLI
  `python -m desconto_real.main enviar-alertas` processa até 20 digests pendentes;
  agendador diário também chama o envio, coleta manual só gera fila.
  Status: painel/pendente/enviando/enviado/incerto/cancelado. Claim atômico
  evita duplicação por workers concorrentes; falha ou interrupção após claim
  exige revisão administrativa, sem reenvio automático para evitar duplicatas.
  SMTP aceito não significa entrega confirmada. Sem tarefa automática criada
  fora do projeto; inicie o agendador no ambiente pretendido.
- Para produção com Docker: `docker compose exec desconto-real python -m desconto_real.main agendar --uf RJ`
  em processo dedicado e com fonte oficial automática configurada; não usar
  CSV manual fixo no agendador. Horário em America/Sao_Paulo (08h por padrão).
- Release v0.7.0: a CI publica no GitHub apenas após pytest/Ruff passarem em
  push na main com versão 0.7.0. Job de publicação exclusivo desta release,
  token com permissão contents:write restrita ao job, sem republicar.

**Validação V0.7:** 56 testes locais aprovados, Ruff OK. Importação offline
duas vezes do CSV RJ de 24/12/2026 em cópia da base V0.5 com 5.045 imóveis:
5.045 eventos de referência inicial, zero falsos novos anúncios, zero eventos
duplicados na segunda importação e zero digests sem regras. HTML/API
verificados; mudanças de preço, encerramento, reativação, filtros, favoritos,
idempotência e transporte de e-mail mockados. Nenhum e-mail real enviado.
