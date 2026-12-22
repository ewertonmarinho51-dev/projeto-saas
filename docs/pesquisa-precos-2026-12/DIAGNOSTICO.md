# Diagnóstico — Operação Alva (22/12/2026)

Estado medido, não suposto. Fonte de cada número entre parênteses.

## Produção

| O quê | Estado | Como foi conferido |
|---|---|---|
| SHA em produção | `sha-6dbe8765f186` (api, worker, web) desde 22/12 19:02 UTC; antes `sha-e722be3282a2` | Hostinger Connector `vps_docker_list` |
| Promoção | workflow **Gov Conect - promover** rodou às 15:00 UTC, aprovado pelo dono, `promovido: sha-e722be3282a2` | `gh run view`, log do job |
| Rollback | `sha-842250f8c5a8` (mesmo código de aplicação; e722be3 só traz workflow, scripts e documentação) | `git log` |
| CI do `main` | verde em `e722be3` (CI e imagens) | `gh run list` |
| Flags de preços ligadas | `cotacao_automatica_teto`, `precos_saneamento_pre_cesta`, `price_source_pncp_indice`, `precos_busca_indice_camadas`, `precos_busca_indice_novos`, `precos_compras_gov_prazo_no_lote`, `precos_motor_sombra`, `precos_sonda_paginada`, `precos_sonda_desconhecido_reabre`, `precos_relatorio_visual`, `precos_ciencia_emissao` | `config_app` |

## PRs abertos

| PR | Situação | Decisão |
|---|---|---|
| #269 importador: reler só o que mudou | verde, sem conflito; revisado aqui, sem defeito bloqueante | merge depende do dono; sessão de origem aguardando resposta |
| #245 prova sem banco | conflito desde 01/12 | reconciliar ou fechar |
| #184 [P0] teto 5 / CV 25 (rascunho) | superado pelo que está no `main` (teto 5 e barreira do CV em produção desde 26/11) | fechar como duplicado |
| #62 auditoria fase 2 | conflito desde 27/10 | reconciliar ou fechar |

## P0 — a cotação automática não fecha itens

Nos últimos 30 dias, 240 itens criados: **0 cotados automaticamente**, 177
incompletos (74%), 63 em revisão (`pesquisa_preco_itens`).

| Cotação | Itens | Prontos | Incompletos | Revisão |
|---|---|---|---|---|
| TESTE 210 itens, motor v2 (19/12) | 210 | 0 | 155 | 55 |
| materiais de construção (real, 15/11) | 383 | 3 | 256 | 124 |

Diagnóstico gravado do caso de 210 (último `busca_concluida` por item):

| diagnóstico | itens | brutas (média) | elegíveis (média) |
|---|---|---|---|
| amostra_insuficiente | 127 | 192 | 19,3 |
| ok | 55 | 172 | 24,3 |
| sem_comparaveis | 27 | 264 | 0 |
| zero_resultados | 1 | 0 | 0 |

**Causa:** não falta preço. A cesta das 5 primeiras da ordem técnica
(fonte, comparabilidade, rodízio) é testada no CV e, reprovada, vai inteira
para revisão — mesmo com dezenas de elegíveis coerentes atrás dela.

| Item | Elegíveis | Mediana | CV das 5 escolhidas |
|---|---|---|---|
| Apagador para quadro branco | 182 | R$ 4,37 | 36,6% |
| Lápis preto nº 2 | 134 | R$ 0,59 | 29,3% |
| Envelope 260×360 | 114 | R$ 0,73 | 28,4% |
| Quadro branco 120×90 | 152 | R$ 377,31 | 43,0% |

**Correção (PR #272, mesclado em 6dbe876; flag `precos_cesta_coerente`,
desligada):** reprovada no CV, a cesta é refeita com a combinação de menor
soma de posições na MESMA ordem técnica com CV < 25% e sem atípico IQR/MAD
— o preço só veta. Escolha de pessoa conta no CV e no mínimo de 3.

| Lote (mesmo recorte das fontes reais) | Sem a flag | Com a flag |
|---|---|---|
| Desenvolvimento — 105 pares | 2 prontos (1,9%), 24 revisar_cv | 17 (16,2%), 5 revisar_cv |
| Validação — 105 ímpares, sem ajuste | 4 prontos (3,8%), 26 revisar_cv | 19 (18,1%), 4 revisar_cv |

Arquivos em `medicao/`. Implantado em 22/12 19:02 UTC (`sha-6dbe8765f186`,
workflow "Gov Conect - promover", conferido no conector: api, worker e web
na versão, saudáveis). Flag ligada em 22/12 19:09 UTC.

**Validado em produção (22/12 19:19 UTC):** cotação TESTE `29eeef0b` (15
itens do lote de validação que viraram prontos na medição; job `9ae0f7aa`,
3 min; arquivada). A trilha grava `coerencia` versão `2026-12-22.coerencia.3`;
7 itens recompostos (k de 3 a 5), os 7 prontos para revisão. Total: 8
prontos, 2 atípicos, 4 consulta parcial (Compras.gov em `failure`,
transitório) e 1 similaridade.

Achado na validação: o Jev (análise por IA) roda DEPOIS de gravar e pode
mandar para revisão preços que a cesta escolheu — no item 9, 2 de 5. A
barreira do CV registrada é a da cesta antes do Jev (19,11% com 5); a
gravada ficou com 3 (CV 17%). Isso já valia para qualquer cesta, sem a
flag; a próxima melhoria é refazer a cesta coerente depois do parecer do
Jev, não antes.

O que falta para a meta de 95%: os itens restantes não são de CV — na
validação, 28 similaridade, 17 consulta parcial, 15 amostra insuficiente, 9
sem referência compatível, 2 falha técnica.

## Importação e 57014

- `precos_pncp_resultados`: ~9,9 mi linhas, 23 GB; `precos_pncp_tarefas`:
  ~3,2 mi linhas, 5,5 GB (`pg_stat_user_tables`).
- 30 cancelamentos por `statement_timeout` em 24 h (`postgres_logs`):
  - **upsert do importador** em `precos_pncp_resultados` (9 no período
    amostrado);
  - **função de busca da cotação** (`p_termos, p_uf, p_desde, p_ate,
    p_limite`) às 12:53 e 14:13 de 22/12, durante cotações de teste — o
    índice do PNCP falha em parte das buscas e o item fica com menos preço.
- `precos_pncp_resultados_busca_idx` (GIN, 594 MB): **`idx_scan = 0`**. As
  quatro funções de busca leem `precos_interno.busca` (particionada, GIN
  próprio). O índice morto é mantido em toda gravação. Migração **0067**
  **aplicada em produção em 22/12 ~18:12 UTC** (antes e depois no cabeçalho); a coluna `busca` fica (gatilho e
  `precos_pncp_frequencias` dependem dela).
- O gatilho de UPDATE já só sincroniza quando muda algo da busca (`WHEN`).

## Fornecedores e rastreabilidade

Existe só a cotação direta lançada pelo servidor, com a proposta anexada
(`src/precos/cotacao.py`). Não há página externa para o fornecedor, nem
código de verificação ou QR Code no relatório. Funcionalidade nova inteira.
