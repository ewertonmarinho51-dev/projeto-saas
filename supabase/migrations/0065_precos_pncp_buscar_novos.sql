-- ## 0065 — Busca do que ENTROU no índice do PNCP depois de um instante (função NOVA, atrás de flag)
-- ## ESTADO: NÃO APLICADA. Ensaio no CI (`tests/test_migracao_0065.py`, PostgreSQL).
--
-- POR QUÊ
--   A cotação automática decide se um item pendente volta perguntando ao
--   índice "há preço novo pertinente?" (`cotacoes.novidade_no_indice`).
--   A pergunta era feita com a busca de sempre (top 20 por relevância) e
--   comparava a data de coleta das 20 linhas: um preço importado hoje que
--   não estivesse entre os 20 mais relevantes de TODA a base nunca era
--   visto. E, mesmo visto, a busca seguinte do item volta ao top 50 global
--   e o preço novo pode ficar de fora de novo. Com o importador gravando
--   dezenas de milhares de preços por hora (15/12/2026), isso é a regra,
--   não a exceção.
--
--   A tabela enxuta (`precos_interno.busca`, 0056) não tinha nenhum marco
--   de quando a linha ficou visível. A canônica tem `coletado_em`, mas sem
--   índice, e ler 20 GB por item não é opção.
--
-- O QUE FAZ
--   1. `precos_interno.busca.visivel_em timestamptz` (NULL nas linhas que
--      já existiam; sem backfill: coluna nova sem default é só catálogo).
--   2. O gatilho `precos_interno.sincronizar_busca` (0056) passa a gravar
--      `visivel_em = clock_timestamp()` em toda inserção e em toda mudança
--      que ele já propagava (termos, data, UF, vigência). Nada mais muda
--      nele.
--   3. Índice parcial `(visivel_em) where visivel_em is not null` em cada
--      partição: só as linhas novas entram, ele nasce vazio.
--   4. `public.precos_pncp_buscar_novos(p_termos, p_visivel_desde, p_uf,
--      p_desde, p_ate, p_limite)`: as linhas visíveis DEPOIS de
--      `p_visivel_desde` que casam com pelo menos metade dos termos (o
--      mesmo mínimo da 0057/0064), mesmos filtros de janela, UF e vigência,
--      ordenadas por quantos termos casam, `ts_rank`, data e id. O filtro
--      de instante vem ANTES do ranking e do limite — a pergunta é "o que
--      entrou", não "o que é mais relevante de toda a base".
--      SECURITY INVOKER, `search_path` vazio, bruto recomposto como a 0064.
--
-- CORRIDA DE COMMIT (limite conhecido, tratado no app)
--   `clock_timestamp()` é o instante da escrita, não do commit: uma
--   transação do importador que demore pode tornar visível uma linha com
--   marco anterior ao instante da última busca. O app pergunta com uma
--   SOBREPOSIÇÃO de 1 hora (`cotacoes.SOBREPOSICAO_DA_NOVIDADE`) e a
--   gravação das referências já é idempotente por `id_externo`. Uma
--   transação do importador mais longa que a sobreposição perderia o
--   marco; as tarefas medidas levam segundos (`precos_pncp_tarefas.totais`).
--   Garantia estrita exigiria um registro de lotes confirmados do
--   importador — fora do escopo desta migração.
--
-- ROLLBACK
--   Desligar `flag_precos_busca_indice_novos` (o app volta à pergunta de
--   antes). A coluna, o índice e a função podem ficar. Para desfazer:
--     drop function public.precos_pncp_buscar_novos(text[], timestamptz, text, date, date, integer);
--     -- e reaplicar `precos_interno.sincronizar_busca` da 0056;
--     drop index precos_interno.busca_visivel_em_idx;  -- (cascata nas partições)
--     alter table precos_interno.busca drop column visivel_em;
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * linha que já estava no índice antes da migração não tem marco e não
--     é "nova" (correto: a última busca de cada item já a podia ter visto);
--   * a busca comum (top 50) continua sendo o caminho principal; esta só
--     ACRESCENTA o que entrou desde a última busca do item;
--   * descrição cujos termos casam com muitas linhas novas: o limite vale
--     (máx. 200), e o que passar disso fica para a rodada seguinte.
--
-- APLICAÇÃO EM PRODUÇÃO (importador ativo)
--   `alter table … add column` pede lock exclusivo curto na enxuta e em
--   cada partição; o importador escreve nela o tempo todo. Aplicar com
--   `set lock_timeout = '3s'` e repetir se expirar; nunca esperar o lock.
--   O índice de cada partição varre a partição inteira para avaliar o
--   predicado (busca_2026 tem 2,5 GB): criar ANTES, fora de transação,
--   um por vez, com
--     create index concurrently if not exists busca_2026_visivel_em_idx
--       on precos_interno.busca_2026 (visivel_em) where visivel_em is not null;
--   (idem para cada partição, mesmo padrão de nome `<partição>_visivel_em_idx`)
--   e conferir `indisvalid`. Esta migração então só os anexa ao índice do pai.

set lock_timeout = '3s';

alter table precos_interno.busca add column if not exists visivel_em timestamptz;

-- índice no pai SÓ (não varre nada) + um por partição, anexado. Em
-- produção os das partições são criados ANTES, com `create index
-- concurrently` e os mesmos nomes (ver APLICAÇÃO): aqui o `if not exists`
-- só os anexa.
create index if not exists busca_visivel_em_idx on only precos_interno.busca (visivel_em)
  where visivel_em is not null;

do $$
declare
  parte record;
  nome text;
begin
  for parte in
    select c.oid::regclass as tabela, c.relname
      from pg_inherits h join pg_class c on c.oid = h.inhrelid
     where h.inhparent = 'precos_interno.busca'::regclass
  loop
    nome := parte.relname || '_visivel_em_idx';
    execute format('create index if not exists %I on %s (visivel_em) where visivel_em is not null',
                   nome, parte.tabela);
    if not exists (select 1 from pg_inherits
                    where inhparent = 'precos_interno.busca_visivel_em_idx'::regclass
                      and inhrelid = ('precos_interno.' || quote_ident(nome))::regclass) then
      execute format('alter index precos_interno.busca_visivel_em_idx attach partition precos_interno.%I',
                     nome);
    end if;
  end loop;
end
$$;

create or replace function precos_interno.sincronizar_busca()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op in ('UPDATE', 'DELETE') then
    delete from precos_interno.busca
     where id_externo = old.id_externo
       and dia = coalesce(old.data_resultado, date '2000-01-01');
  end if;
  if tg_op in ('INSERT', 'UPDATE') then
    insert into precos_interno.busca (id_externo, dia, data_resultado, uf, vigente, busca, visivel_em)
    values (new.id_externo, coalesce(new.data_resultado, date '2000-01-01'),
            new.data_resultado, new.uf, new.vigente, coalesce(new.busca, ''::tsvector),
            pg_catalog.clock_timestamp())
    on conflict (id_externo, dia) do update
      set data_resultado = excluded.data_resultado, uf = excluded.uf,
          vigente = excluded.vigente, busca = excluded.busca,
          visivel_em = excluded.visivel_em;
  end if;
  return null;
end
$$;

revoke all on function precos_interno.sincronizar_busca() from public, anon, authenticated, service_role;

create or replace function public.precos_pncp_buscar_novos(
  p_termos text[],
  p_visivel_desde timestamptz,
  p_uf text default null,
  p_desde date default null,
  p_ate date default null,
  p_limite integer default 50)
returns setof public.precos_pncp_resultados
language plpgsql
stable
security invoker
set search_path = ''
as $$
declare
  v_termos tsquery[] := '{}';
  v_termo text;
  v_q tsquery;
  v_n integer;
  v_k integer;
  v_todos tsquery;
  v_lim integer := least(greatest(coalesce(p_limite, 50), 1), 200);
  v_ids text[];
begin
  if p_visivel_desde is null then
    return;
  end if;
  for v_termo in
    select distinct left(t, 60)
      from unnest(coalesce(p_termos, '{}'::text[])) with ordinality as u(t, n)
     where n <= 24
  loop
    v_q := pg_catalog.plainto_tsquery('portuguese'::regconfig, v_termo);
    continue when v_q is null or pg_catalog.numnode(v_q) = 0;
    v_termos := v_termos || v_q;
  end loop;
  v_n := coalesce(pg_catalog.array_length(v_termos, 1), 0);
  if v_n = 0 then
    return;
  end if;
  v_k := ceil(v_n / 2.0)::integer;
  select pg_catalog.string_agg('(' || x::text || ')', ' | ')::tsquery
    into v_todos from unnest(v_termos) as x;

  select coalesce(pg_catalog.array_agg(s.id_externo order by s.casados desc, s.rk desc,
                                       s.data_resultado desc nulls last, s.id_externo), '{}')
    into v_ids
    from (select n.id_externo, n.data_resultado, n.casados, pg_catalog.ts_rank(n.busca, v_todos) as rk
            from (select b.id_externo, b.data_resultado, b.busca,
                         (select count(*) from unnest(v_termos) as z(q) where b.busca @@ z.q) as casados
                    from precos_interno.busca b
                   where b.visivel_em > p_visivel_desde
                     and b.busca @@ v_todos
                     and b.vigente
                     and (p_uf is null or b.uf = upper(p_uf))
                     and (p_desde is null or b.dia >= p_desde)
                     and (p_ate is null or b.dia <= p_ate)
                     and (p_desde is null or b.data_resultado >= p_desde)
                     and (p_ate is null or b.data_resultado <= p_ate)) n
           where n.casados >= v_k
           order by n.casados desc, rk desc, n.data_resultado desc nulls last, n.id_externo
           limit v_lim) s;

  return query
    select (pg_catalog.jsonb_populate_record(r, pg_catalog.jsonb_build_object(
              'bruto', public.precos_pncp_bruto_completo(r.bruto, r.cabecalho_hash)))).*
      from unnest(v_ids) with ordinality as e(id_externo, ordem)
      join public.precos_pncp_resultados r on r.id_externo = e.id_externo
     order by e.ordem;
end
$$;

revoke all on function public.precos_pncp_buscar_novos(text[], timestamptz, text, date, date, integer)
  from public, anon;
grant execute on function public.precos_pncp_buscar_novos(text[], timestamptz, text, date, date, integer)
  to authenticated;
grant execute on function public.precos_pncp_buscar_novos(text[], timestamptz, text, date, date, integer)
  to service_role;

notify pgrst, 'reload schema';

do $$
declare
  faltou text := '';
  novos constant regprocedure :=
    'public.precos_pncp_buscar_novos(text[], timestamptz, text, date, date, integer)'::regprocedure;
  sinc constant regprocedure := 'precos_interno.sincronizar_busca()'::regprocedure;
  v_conf text[];
begin
  select proconfig into v_conf from pg_proc where oid = novos;
  if (select prosecdef from pg_proc where oid = novos) then
    faltou := faltou || ' busca_virou_definer';
  end if;
  if v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' search_path_aberto';
  end if;
  if has_function_privilege('anon', novos, 'execute') then
    faltou := faltou || ' anon_executa';
  end if;
  if not has_function_privilege('authenticated', novos, 'execute') then
    faltou := faltou || ' authenticated_sem_execute';
  end if;
  if has_function_privilege('authenticated', sinc, 'execute')
     or has_function_privilege('anon', sinc, 'execute') then
    faltou := faltou || ' gatilho_executavel_por_usuario';
  end if;
  if not exists (select 1 from information_schema.columns
                  where table_schema = 'precos_interno' and table_name = 'busca'
                    and column_name = 'visivel_em') then
    faltou := faltou || ' sem_visivel_em';
  end if;
  if (select count(*) from pg_trigger
       where tgrelid = 'public.precos_pncp_resultados'::regclass
         and tgfoid = sinc and not tgisinternal) <> 3 then
    faltou := faltou || ' gatilhos_da_0056_sumiram';
  end if;
  if faltou <> '' then
    raise exception 'A 0065 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
