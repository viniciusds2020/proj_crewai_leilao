# Desconto Real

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
  C -->|15% ou mais, até teto| D[Crew lê edital com citações]
  C -->|Abaixo de 15% ou avaliação inválida| E[Precificar em código]
  D --> E
  E --> F[Feed estimado e rascunhos]
  F --> G[Revisão humana]
  G -->|Aprovação| H[Aplicar condições citadas e recalcular]
```

CrewAI e crewai-tools 1.15.56 (PyPI, 28/12/2026), provider Groq via extra litellm. Flow nativo com @persist(), @start(), @listen(), @router() e estado Pydantic. Audit trail em execucao_flow a cada etapa, incluindo ID nativo do Flow; persistência nativa permite inspecionar estado. Para retomada operacional após interrupção, execute novo kickoff (upsert idempotente); retomada automática de etapa interrompida não implementada. SQLite por padrão, configurável via DATABASE_URL (PostgreSQL com postgresql+psycopg://; não validado em servidor real). Sem chave Groq, nenhum agente é instanciado; todos os imóveis são precificados em modo conservador. Rascunhos sem citação não podem ser aprovados. As condições extraídas são usadas para precificação pública **somente após aprovação**.

## Fontes e validação

- Caixa: página oficial de busca (https://venda-imoveis.caixa.gov.br/sistema/busca-imovel.asp) e lista completa por UF (https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp). Em 28/12/2026 a página de download abriu no navegador, oferecendo o seletor `cmb_estado` (RJ, demais UFs e Todos) e botão Próximo, sem dados pessoais; o download do arquivo e seu conteúdo não puderam ser confirmados. URL direta presumida, configurável em CAIXA_CSV_URL: https://venda-imoveis.caixa.gov.br/listaweb/Lista_imoveis_{uf}.csv. **Download automatizado ainda não confirmado.** O CSV oficial fornecido pelo usuário (gerado em 24/12/2026) foi validado em importação manual: 5.045 registros únicos, 41 cidades, latin-1, separador ;, cabeçalho de 12 colunas. A fixture sintética preserva o formato sem publicar o arquivo original. Com DEMO_MODE=false, indique CAIXA_CSV_FILE para importação manual, ou deixe vazio para download direto. Em falha real, a execução registra falha, não substitui nem encerra registros reais. Cache bruto SHA-256; demonstração separada de produção.
- Editais: apenas PDF HTTPS diretamente em caixa.gov.br, sem redirecionamentos. Sem URL ou texto extraível, indisponível; não faz OCR nem scraping de agregadores. Leiloeiros externos exigem futura validação de procedência e allowlist; não habilitados neste MVP. Fixture textual de edital fictício: tests/fixtures/edital_demo.txt. Sem armazenar texto integral de documentos reais, apenas citações extraídas (revisor deve remover/rejeitar dados pessoais).
- ITBI: alíquotas municipais não verificadas nesta sessão. Usa provisão padrão de 3% para todas as cidades (estimativa, não regra tributária). Edite config/itbi.json com alíquotas confirmadas pela autoridade municipal, por exemplo {"Cidade": 0.03}. Não é parecer jurídico ou tributário.

### Importar CSV oficial baixado manualmente

1. Abra a [lista completa da Caixa](https://venda-imoveis.caixa.gov.br/sistema/download-lista.asp), escolha RJ e salve o CSV completo.
2. Copie para `data/Lista_imoveis_RJ.csv`. Em `.env`, defina:

```dotenv
DEMO_MODE=false
CAIXA_CSV_FILE=data/Lista_imoveis_{uf}.csv
```

3. Execute `python -m desconto_real.main coletar --uf RJ`. O Flow usa as mesmas validações, hash, upsert e precificação da integração automática. Use somente o CSV oficial **completo e atualizado** da UF; arquivos parciais podem encerrar imóveis ausentes. Não agende importação manual sem atualizar o CSV. Para voltar ao download automático, esvazie CAIXA_CSV_FILE. O formulário de busca é somente fonte de consulta individual, não automatizamos CPF, telefone ou consentimento. O CSV oficial contém links para páginas de imóvel, mas não URLs diretas de editais. A descoberta controlada de PDF nesses links ainda é uma próxima etapa; sem PDF não há análise jurídica. Tipo e áreas são interpretados da descrição (privativa, depois total/terreno para construções; terreno prioriza área do lote), com zero tratado como desconhecido. Financiamento é informação da lista Caixa, separada da confirmação em edital. A modalidade edital único é preservada sem inferir número do leilão.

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

Leitor forte, sintetizador rápido. Chunks por página, citações literais verificadas contra o texto, campos contraditórios descartados. Validação literal não comprova por si só significado jurídico: revisão humana obrigatória. Resumo LLM restrito ao admin. Cache SHA-256 de modelo + papel + versão de prompt + contexto; sem chaves nos logs. Guard de chamadas serializadas, janela móvel de 60s, reserva conservadora de caracteres/3 + 400 + max_tokens, limita entrada+saída antes da chamada, inclui retries. Estimativa não é contabilidade exata de tokens; nenhum teste usa Groq real. Retry exponencial com jitter apenas 429/5xx/timeout e Retry-After numérico, no máximo 3 tentativas; até 2 tentativas de schema. Verifique limites e preços da conta em https://console.groq.com/docs/rate-limits e https://groq.com/pricing/; free tier pode mudar. Produção exige validação de consumo, privacidade, tratamento de editais e limites reais.

## CLI, API e agendamento

`python -m desconto_real.main coletar --uf RJ` (contagens no estado final). Troque RJ por outra UF oficial após validar a fonte e alterar DEMO_MODE=false; fixture disponível apenas RJ. Agendador: `python -m desconto_real.main agendar --uf RJ` em processo exclusivo, às 08:00 America/Sao_Paulo, máximo uma execução agendada diária por UF (não usar cron junto). Alternativa cron: `0 8 * * * cd /caminho/projeto && .venv/bin/python -m desconto_real.main coletar --uf RJ`. 

API:
- GET /api/imoveis (paginação via page e limit, padrão 100, total em X-Total-Count; cidade aceita acentos ou não), /api/imoveis/{numero}, /api/saude. A página web exibe 30 imóveis por página; sem filtro de desconto, inclui também descontos negativos abaixo de -100%.
- POST /api/imoveis/{numero}/simular, corpo {"lance": 150000}.
- POST /api/admin/coletar, corpo {"uf":"RJ"}, header Authorization: Bearer $ADMIN_TOKEN, retorna id.
- GET /api/admin/execucoes/{id}, com mesmo header.
- POST /api/admin/dossies/{numero}/aprovar ou rejeitar.
- /admin (Basic, token como senha), /sobre, /imovel/{numero}, / (feed).

Premissas editáveis: config/premissas.json e config/itbi.json. ITBI = taxa × max(lance, avaliação × 0,8), base conservadora de simulação, não base fiscal confirmada. Comissão padrão 5% leilão/licitação e 0% venda online/direta; registro 1,5% do lance, provisão de débitos 3% da avaliação, desocupação 2% se ocupado e 1% se desconhecido. Custo total soma seis componentes, arredondados em centavos; desconto líquido = 1 − custo total / avaliação. Ranking de ativos com avaliação positiva. Não considera reforma, custo de financiamento, liquidez, preço real de revenda ou tributos de alienação.

## Testes e limites

```bash
ruff check .
pytest -q
```

Testes offline: parser, ciclo de upsert/encerramento, cálculo manual, router, auditoria, fallback e retry mockados, aprovação e simulação. CI GitHub Actions incluída; instalação e execução local validadas. CSV oficial validado offline em importação manual; sem teste de download automatizado da Caixa ou Groq real, sem envio de alertas (apenas modelo e job esqueleto), sem OCR, sem integração com leiloeiros externos, sem lances, migração aditiva da coluna financiamento_caixa (demais migrações ainda ausentes), sem autenticação multiusuário, sem retomada automática de etapa. Não apague a base se houver histórico; cada coleta preserva o cadastro de imóveis encerrados. Resultados de preço/edital atuais são atualizados por imóvel; versionamento integral dos dossiês é evolução futura.

**Estimativa informativa. Confira edital e matrícula. Não é recomendação de investimento.**
