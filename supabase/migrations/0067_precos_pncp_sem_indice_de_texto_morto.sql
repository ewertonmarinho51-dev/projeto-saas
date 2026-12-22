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
-- `drop index concurrently` não bloqueia leitura nem escrita, mas não roda
-- dentro de transação: aplique este arquivo como comando avulso (SQL
-- Editor ou `execute_sql`), NÃO por `apply_migration`. O `lock_timeout`
-- impede que ele espere atrás de uma gravação longa do importador — se
-- estourar, nada mudou; rode de novo.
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
-- ESTADO: NÃO APLICADA. Escrita em 22/12/2026; aplicar só com autorização
-- do dono, medindo antes e depois (tamanho, `idx_scan`, 57014 em 24 h).

set lock_timeout = '5s';

drop index concurrently if exists public.precos_pncp_resultados_busca_idx;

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
