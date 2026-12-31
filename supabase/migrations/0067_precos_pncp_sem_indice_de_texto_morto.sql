-- 0067 — tira o índice de texto que nenhuma busca lê da tabela do PNCP
--
-- ## O achado (medido em produção, 22/12/2026)
--
-- `precos_pncp_resultados_busca_idx` (GIN sobre `busca`, 594 MB, ~9,9 mi de
-- linhas) tem `idx_scan = 0`. Desde a 0061 a busca mora em
-- `precos_interno.busca` (particionada por ano, com GIN próprio em cada
-- partição), alimentada pelo gatilho `precos_interno.sincronizar_busca`.
-- As quatro funções que procuram texto no PNCP — `precos_pncp_buscar`,
-- `_camadas`, `_novos` e `_mudancas_pagina` — leem só `precos_interno.busca`
-- (conferido em `pg_get_functiondef`: nenhuma faz `busca @@` na tabela
-- principal).
--
-- Mesmo sem leitor, o índice é mantido em toda gravação do importador:
-- cada linha nova entra na lista pendente do GIN e, quando ela enche, um
-- upsert qualquer paga o despejo inteiro. Nas últimas 24 h houve 9 upserts
-- em `precos_pncp_resultados` cancelados por `statement_timeout` (57014).
-- Cada gravação paga hoje DOIS índices de texto — o vivo, na partição, e
-- este.
--
-- ## O que muda
--
-- Só o índice. A COLUNA `busca` fica, por dois motivos:
--   * o gatilho copia `new.busca` para `precos_interno.busca`;
--   * `precos_pncp_frequencias()` lê `pg_stats.most_common_elems` dela
--     (estatística de 1000 da 0054) — estatística vem do ANALYZE da
--     coluna, não do índice.
--
-- Como a 0062: em banco grande, o DROP vai ANTES, fora de transação, num
-- comando sozinho (SQL Editor ou `execute_sql`) — não bloqueia leitura nem
-- escrita:
--     drop index concurrently if exists public.precos_pncp_resultados_busca_idx;
-- Depois, este arquivo (que roda em transação, como todo o ensaio): o
-- `if exists` não refaz nada, e a guarda abaixo RECUSA o drop comum, que
-- trancaria a tabela, quando ela tem mais de 200 mil linhas.
--
-- ## O que NÃO resolve
--
--   * Os cancelamentos da FUNÇÃO de busca durante a cotação (12:53 e 14:13
--     de 22/12) acontecem nas partições de `precos_interno.busca`, que
--     ficam como estão. Este arquivo só tira peso da gravação;
--   * a fila acumulada do importador (PR #269 e o passo de dados dele);
--   * o espaço volta ao sistema operacional, mas o banco continua com a
--     mesma quota contratada.
--
-- ## Reversão
--
--   set lock_timeout = '5s';
--   create index concurrently if not exists precos_pncp_resultados_busca_idx
--     on public.precos_pncp_resultados using gin (busca);
--
-- (recriar lê a tabela inteira: dezenas de minutos, sem bloquear.)
--
-- ESTADO: APLICADA EM PRODUÇÃO em 22/12/2026 ~18:12 UTC, a pedido do dono,
-- pelo `execute_sql` (o DROP sozinho, fora de transação), e o bloco de
-- conferência abaixo passou.
--   antes:  índice 594 MB, idx_scan 0; 4 índices na tabela; 30 cancelamentos
--           por statement_timeout em 24 h; banco 35 GB; 9.947.337 linhas
--   depois: índice ausente; 3 índices, nenhum inválido; coluna `busca` e
--           `precos_interno.busca` presentes; 9.947.337 linhas; tabela 22 GB;
--           `precos_pncp_buscar_camadas('{apagador,quadro,branco}', ...)`
--           devolveu 50 em 1,3 s
-- Falta medir: os 57014 das próximas 24 h, contra os 30 de antes.

do $$
begin
  if to_regclass('public.precos_pncp_resultados_busca_idx') is not null
     and (select reltuples from pg_class
           where oid = 'public.precos_pncp_resultados'::regclass) > 200000 then
    raise exception 'A 0067 recusa apagar o índice trancando a tabela do PNCP: '
      'rode antes `drop index concurrently if exists '
      'public.precos_pncp_resultados_busca_idx` fora de transação';
  end if;
end
$$;

drop index if exists public.precos_pncp_resultados_busca_idx;

-- Conferência que falha sozinha: o índice sumiu, a coluna e as
-- estatísticas que a frequência usa continuam.
do $$
begin
  if to_regclass('public.precos_pncp_resultados_busca_idx') is not null then
    raise exception 'A 0067 não cumpriu o que afirma: o índice ainda existe';
  end if;
  if not exists (select 1 from pg_attribute
                  where attrelid = 'public.precos_pncp_resultados'::regclass
                    and attname = 'busca' and not attisdropped) then
    raise exception 'A 0067 apagou a coluna busca, que o gatilho e a frequência usam';
  end if;
  if to_regclass('precos_interno.busca') is null then
    raise exception 'A 0067 encontrou o banco sem precos_interno.busca: a busca nova não existe aqui';
  end if;
end
$$;
