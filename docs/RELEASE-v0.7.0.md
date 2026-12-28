# Desconto Real v0.7.0 — Monitoramento inteligente

Primeira release versionada do projeto: plataforma de inteligência para imóveis
da Caixa, com CrewAI nativo e serviços determinísticos.

## Novidades
- Histórico de novos registros, variações de preço/avaliação, saída da lista e reativação.
- Registro inicial de referência para bases antigas, sem inventar histórico retroativo.
- Favoritos, regras por UF/cidade/teto de preço/desconto líquido/eventos, painel e API administrativa.
- Digests únicos por regra/coleta, gerados após a precificação, até 100 eventos exibidos.
- Fila SMTP com opt-in, TLS obrigatório e bloqueio de envios em demonstração.
- Agendamento diário já existente integrado à fila; falhas de coleta não encerram imóveis.
- Todas as entregas V0.1–V0.6 preservadas: pesquisa, análise de editais com revisão humana,
  precificação, mercado, score heurístico, simulação financeira, comparáveis e assistente CrewAI.

## Atualização
`git pull origin main`, `docker compose up -d --build`.
Novas tabelas são criadas automaticamente, sem apagar o banco.
Configure ADMIN_TOKEN e acesse `/monitoramento`.
O histórico começa na próxima coleta completa, sem retroagir.
O agendador é opcional e deve operar em um único processo.
SMTP fica desativado por padrão; configure as variáveis do .env.example
e autorize o destinatário na regra para enviar. Não são enviados e-mails
na coleta manual nem pelo painel; use o comando enviar-alertas ou agendador.
A entrega SMTP não garante leitura/recebimento; estados incerto/enviando
exigem revisão e não são reenviados automaticamente.

## Limites
Sem verificação ao vivo da Caixa, Groq ou SMTP nesta validação.
O sistema não recomenda compra ou garante rentabilidade. A saída de uma
propriedade da lista não significa necessariamente venda.

## Validação
56 testes locais aprovados; Ruff sem erros. Base real RJ de 5.045 imóveis
reimportada offline duas vezes: 5.045 referências iniciais, nenhum falso novo,
nenhum evento duplicado. Testes de entrega SMTP com transporte simulado.
