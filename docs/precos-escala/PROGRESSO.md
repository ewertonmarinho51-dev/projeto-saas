# Escala da pesquisa de preços — progresso (persistente)

Arquivo de continuidade: quem retomar este trabalho começa por aqui.
Autorização do operador (29/11/2026): código, migrações seguras, otimização
do banco, testes controlados, merge, deploy e religar o importador, com
validação, proteção dos dados, rollback e monitoramento. NÃO autorizado:
desligar segurança, comprometer isolamento entre organizações, contratar
infraestrutura paga.

## Critérios de entrega (do pedido)

1. Busca do índice do PNCP auditada e otimizada (EXPLAIN ANALYZE, índices, planos).
2. Particionamento, GIN, cache, gravação em lote: só o comprovado por teste.
3. Carga isolada com 1, 5, 10 e 20 milhões; recall não pode cair.
4. 198 datas impossíveis: quarentena com o original preservado; causa corrigida na origem.
5. Importador nacional religado depois da busca estável.
6. Rampa de paralelo e req/s na API do PNCP; capacidade sustentável medida.
7. Controle adaptativo: cotação do usuário primeiro; mais coleta fora do horário.
8. Importação contínua: 12 meses primeiro, histórico desde 01/01/2023, novas publicações.
9. 404, parciais e pendentes investigados (404 não prova exclusão).
10. Previsão realista de conclusão da carga nacional.
11. E2E: importação e cotação ao mesmo tempo, sem uma prejudicar a outra.

## Linha de base em produção (29/11/2026, antes de qualquer mudança)

- Postgres 17.6, `shared_buffers` 256 MB, `effective_cache_size` 768 MB (~1 GB de RAM), `statement_timeout` de `authenticated` = 8 s.
- `precos_pncp_resultados`: 957.457 linhas, heap 1.328 MB + TOAST 913 MB; linha média 2.241 B (`bruto` 1.359 B, `busca` 230 B, descrições 308 B).
- Índices: GIN `busca` 66 MB; btree (uf, data) 10 MB; pkey 75 MB; (numero_controle, numero_item) 76 MB.
- `precos_pncp_buscar`: 1.579 ms em média, máx. 7.998 ms, 2.830 chamadas (pg_stat_statements).
- EXPLAIN ANALYZE "cabo flexível" (3 variantes): 4.396 candidatos no GIN em 102 ms; 2.774 blocos lidos do disco; **333 ms**.
- EXPLAIN ANALYZE "papel A4" (5 variantes): 6.275 candidatos; 4.162 blocos; **440 ms**.
- Diagnóstico: o custo é ler do disco CADA linha casada (≈3 linhas por página) para ranquear; cresce linear com os casamentos. Em 20 M linhas: ~20× mais leituras (≈8–10 s) e ~44 GB de tabela.
- Lote real de 28/11: 62 `statement timeout` nessa RPC.
- Importador: pausado desde 24/11 ("aliviar o banco para a carga do SINAPI"); campanha `nacional-2026-11` com 1.364 dias do Compras.gov, 86.049 contratações e 20.048 partições de descoberta pendentes; 68 falhas HTTP 404; 198 resultados com ano 1858/1900/8202.
- Extensões disponíveis: rum, pg_trgm, btree_gin, pg_partman, pg_cron.

## Diário

- 29/11 — linha de base medida (acima). PR #239 mesclado (lâmpada/haste, rodada final).
- 29/11 — **achado principal**: a aplicação manda as PALAVRAS de cada variante e a RPC as juntava com OU; o banco ranqueava toda linha com qualquer palavra (39.477 blocos, **12.083 ms** num item) e a aplicação descartava depois o que não tinha metade dos termos. É a causa dos 62 timeouts do lote real.
- 29/11 — **0052** (metade dos termos no banco, pelos termos raros — casa dos pombos): recall provado (antigas aproveitáveis ⊆ novas) em corpus real, CI com ensaio obrigatório verde (6.053 provas). **Aplicada em produção** (`m0052_precos_pncp_buscar_termos_raros`). Medida como `authenticated`: 6.263 ms (antes: cortada em 8 s). Como `postgres` era 899 ms: `pg_stats` some para quem tem RLS → escolha dos raros virava alfabética.
- 29/11 — **0054**: `precos_pncp_frequencias()` (definer estreito, sem argumento) + estatística 1000. O ensaio do CI recusou a 1ª versão (conferência com `any((select …))`); corrigida; aguardando CI para aplicar.
- 29/11 — **datas impossíveis**: 199 linhas (135 em 1858 de uma plataforma, 62 em 1900, 1 em 8202, 1 no futuro), publicadas assim no PNCP. Regra `modelo.data_do_resultado` na origem comum (importador e leitura da cotação) + **0053** (coluna `data_resultado_corrigida`, correção das existentes, bruto intacto, rollback no cabeçalho). Ordem: 0053 antes do código.
- 29/11 — **404**: as 68 contratações em falha respondem **410 "A contratação informada foi excluída"** na API de consulta (68 de 68, conferido uma a uma). Importador agora pergunta à consulta antes de concluir: excluída → invalida no índice (guardado, com motivo) e conclui; existe → tenta de novo; ausente nas duas → falha explícita.
- 29/11 — **controle adaptativo** (`Regulador`): cotação viva → 1 executor e 30% do ritmo; madrugada (22h–6h Belém) → todos e 200%; dia → metade; gravação > 5 s → 10 min reduzido; leitura falhou → trata como cotação.
- 29/11 — **bancada** isolada (`scripts/bench_indice`, workflow `bench-indice-pncp.yml`, ramo `bench/indice-pncp`): rodando 1/5/10/20 M.

- 29/11 — **ordem no histórico do Supabase**: a 0051 (oráculo de existência entre prefeituras, PR #236) estava mesclada e **não aplicada**. Conferida no catálogo (única chamadora: `registrar_evento_governanca`, definer) e aplicada (`m0051…`, 20261129042017). Fica depois da 0052 no histórico; são independentes (objetos distintos). Depois: 0053 e 0054, em ordem de arquivo.
- 29/11 — **0053 aplicada**: 245 linhas corrigidas (135×1858, 62×1900, 46×04/12/2026 — futura —, 1×2027, 1×8202), todas por `dataInclusao`; 0 impossíveis; total/vigentes inalterados.
- 29/11 — **0054 aplicada**. O `ANALYZE` com alvo 1000 passou dos 2 min da aplicação de migração e derrubou a transação (conferido: nada ficou pela metade). Saiu da migração, rodou à parte: 8.209 palavras ranqueadas (eram 1.000).
- 29/11 — **busca em produção como `authenticated`**, 20 itens reais, janela de 12 meses:

  | momento | média | P50 | P95 | máx |
  |---|---|---|---|---|
  | antes da 0054 | 5.511 ms | 4.806 | 11.594 | 14.376 |
  | 0054, frio | 3.064 ms | 2.160 | 9.597 | 13.505 |
  | 0054, quente | **86 ms** | 70 | 210 | 240 |

  Antes, metade passava do teto de 8 s do `authenticated`. Depois, o algoritmo está resolvido (quente) e o que sobra é **ler disco**: linha de 2,2 KB, tabela de 2,2 GB, 1 GB de RAM.
- 29/11 — **bancada, 1ª rodada** (cancelada no 5 M para virar matriz; resultado parcial):

  | desenho | 1M frio P50/P95 | 5M frio P50/P95 | recall |
  |---|---|---|---|
  | larga, antiga | 2.293 / 5.813 ms | 8.655 / 14.503 ms | ref. |
  | larga, raros (= produção) | 536 / 1.897 ms | — | 1,0 |
  | enxuta, raros | 25 / 603 ms | 2.400 / 6.139 ms | 1,0 |
  | enxuta + RUM | 33 / 438 ms | — | **0,83** → descartado |
  | enxuta por ano, raros | 13 / 291 ms | (2ª rodada) | 1,0 |

  Na enxuta a 5 M, quente ≈ frio: o custo virou **CPU por candidato**, não disco. O que escala é o **recorte por data** (a cotação olha 12 meses): com partição o custo segue a janela, não o histórico.
- 29/11 — bancada virou matriz (um job por volume, tetos por fase, média/P99, CPU, memória, blocos lidos; variante `enxuta+larga` = custo real de buscar na enxuta e ler as 50 linhas inteiras).
- 29/11 — **custo de disco**: plano **Pro**, 8 GB incluídos; o excedente cresce sozinho e é **cobrado**. Banco em 3,1 GB. Na largura atual, ~2 M linhas a mais estouram. Regulador **pausa a 85% do limite** (`--limite-disco-gb`, padrão 8). Passar disso é decisão do dono (custo).
- 29/11 — **regulador, sinais** (0055 `precos_pncp_saude()`, só `service_role`, só contagens): pausa por disco do banco ou disco local; pressão por latência > 1,5 s, conexões ≥ 85%, ≥ 3 consultas > 30 s, ≥ 5 bloqueios, CPU do VPS > 1,5/CPU, memória < 8%, ≥ 5×429 em 5 min, ≥ 2 timeouts de gravação em 10 min. Provas com mutação.

## Próximas ações

1. Bancada matriz: decidir o desenho (enxuta particionada por data?) e escrever a migração com sincronização.
2. CI verde → PR → merge → imagens → promover (dono) → aplicar 0055.
3. Reabrir as 68 falhas (410) e religar o importador com regulador; rampa.
4. Medir contratações/h, referências/h, impacto na cotação; previsões.
