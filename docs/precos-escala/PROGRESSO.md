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
