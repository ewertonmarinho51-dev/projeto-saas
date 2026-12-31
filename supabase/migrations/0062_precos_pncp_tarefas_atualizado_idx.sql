-- ## 0062 — Índice `(atualizado_em, id)` na fila do importador: `ritmo` sem varrer 3,2 GB
-- ## ESTADO: APLICADA em produção em 12/12/2026: índice construído com
-- ##   `create index concurrently` às 18:15 UTC (válido, 90 MB) e a migração por
-- ##   MCP apply_migration às 18:18 UTC (`m0062_precos_pncp_tarefas_atualizado_idx`,
-- ##   versão 20261212181836), conferência passou. Depois: a página de `recentes`
-- ##   (keyset) lê pelo índice em 13 ms; a consulta antiga (order id + offset), em
-- ##   60 ms — antes, Parallel Seq Scan de 3,2 GB e 57014.
-- ## ENSAIO: CI (`tests/test_migracao_0062.py`, PostgreSQL).
--
-- O ACHADO (11/12/2026, produção)
--   `sudo ./importador_pncp.sh ritmo 60` morria em `FilaSupabase.recentes` com
--   57014 (statement timeout). A consulta filtrava `atualizado_em >= agora-60min`
--   e ordenava por `id`, paginando com OFFSET. Não havia índice que começasse
--   por `atualizado_em`. EXPLAIN em produção: Parallel Seq Scan + Sort em
--   `precos_pncp_tarefas` (2,56 milhões de linhas, heap de 3,2 GB) para achar
--   ~21 mil linhas da janela — acima dos 8 s do `authenticator`.
--
-- O QUE FAZ
--   * índice `precos_pncp_tarefas_atualizado_idx (atualizado_em, id)`;
--   * o código (`FilaSupabase.recentes`) pagina por chave nessa mesma ordem —
--     cada página lê ~1.000 entradas do índice e para, sem OFFSET.
--
-- CUSTO DE ESCRITA (medido em produção, 11/12/2026)
--   Toda RPC que muda a tarefa já grava `atualizado_em` e, menos a
--   `precos_pncp_renovar`, já muda coluna indexada (estado, prioridade,
--   proxima_em) — esses UPDATEs não são HOT hoje. Só ~9% dos UPDATEs são HOT
--   (252 mil de 2,68 milhões): o heartbeat (`renovar`, só `lease_ate` e
--   `atualizado_em`) e a gravação do `checkpoint` (não toca `atualizado_em`).
--   Com o índice, o heartbeat deixa de ser HOT; o checkpoint continua.
--   Saldo: +1 entrada de índice (timestamptz + bigint, ~70 MB no total) por
--   UPDATE não-HOT, e até ~9% a mais de UPDATEs não-HOT. A fila tem 5 índices;
--   este é o menor deles.
--
-- COMO APLICAR EM PRODUÇÃO (a tabela é grande; `create index` comum bloqueia
-- escrita durante a construção e os executores estouram 8 s)
--   1. Fora de transação, num comando sozinho (SQL Editor ou psql):
--        create index concurrently if not exists precos_pncp_tarefas_atualizado_idx
--          on public.precos_pncp_tarefas (atualizado_em, id);
--      Se cair no meio, o índice fica INVÁLIDO: `drop index concurrently
--      public.precos_pncp_tarefas_atualizado_idx` e repetir.
--   2. Depois, esta migração (`apply_migration`): o `if not exists` não refaz
--      nada e a conferência confirma que o índice existe e é válido.
--   A trava abaixo recusa construir o índice de forma comum numa fila grande:
--   esquecer o passo 1 dá erro, não bloqueio da importação.
--
-- ROLLBACK
--   `drop index concurrently public.precos_pncp_tarefas_atualizado_idx`. O
--   código continua correto sem ele (só volta a ser lento).
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * `resumo`/`resumo_completo` ainda paginam a fila inteira por OFFSET — são
--     outras consultas, com outro uso (relatório da campanha);
--   * a largura da linha da fila (`checkpoint`, `totais`) — o heap segue com
--     3,2 GB; o índice só evita lê-lo inteiro.

do $$
begin
  if to_regclass('public.precos_pncp_tarefas_atualizado_idx') is null
     and (select reltuples from pg_class
           where oid = 'public.precos_pncp_tarefas'::regclass) > 200000 then
    raise exception 'A 0062 recusa construir o índice bloqueando a fila (% tarefas): '
      'rode antes `create index concurrently if not exists '
      'precos_pncp_tarefas_atualizado_idx on public.precos_pncp_tarefas '
      '(atualizado_em, id)` fora de transação',
      (select reltuples::bigint from pg_class
        where oid = 'public.precos_pncp_tarefas'::regclass);
  end if;
end
$$;

create index if not exists precos_pncp_tarefas_atualizado_idx
  on public.precos_pncp_tarefas (atualizado_em, id);

do $$
declare
  faltou text := '';
  i regclass := to_regclass('public.precos_pncp_tarefas_atualizado_idx');
begin
  if i is null then
    faltou := faltou || ' sem_indice';
  elsif not (select indisvalid and indisready from pg_index where indexrelid = i) then
    faltou := faltou || ' indice_invalido';
  elsif (select indrelid <> 'public.precos_pncp_tarefas'::regclass
                or indpred is not null
                or array_to_string(array(
                     select a.attname from unnest(x.indkey) with ordinality k(n, o)
                       join pg_attribute a on a.attrelid = x.indrelid and a.attnum = k.n
                      order by k.o), ',') <> 'atualizado_em,id'
           from pg_index x where x.indexrelid = i) then
    faltou := faltou || ' indice_errado';
  end if;
  if faltou <> '' then
    raise exception 'A 0062 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
