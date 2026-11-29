-- ## 0057 — A busca do índice do PNCP filtra e ranqueia na tabela enxuta (0056)
-- ## ESTADO: APLICADA em produção em 29/11/2026 como
-- ##   `m0057_precos_pncp_buscar_na_enxuta`, depois de provar EM PRODUÇÃO que a
-- ##   versão nova devolve a mesma lista, na mesma ordem, que a 0054 (22 de 22
-- ##   consultas, 1.093 linhas, com e sem janela e UF, como `authenticated`).
-- ##   20 itens reais, como `authenticated`, janela de 12 meses, a frio: média
-- ##   2.106 → 435 ms, P95 3.912 → 1.156, máx 4.899 → 1.502; quente: média 46,
-- ##   P95 82. Antes da 0054 (mesmo dia): média 5.511, P95 11.594.
-- ## ENSAIO: CI (`tests/test_migracao_0057.py`, PostgreSQL).
--
-- O QUE FAZ
--   `precos_pncp_buscar` mantém o CONTRATO (assinatura, devolve linhas
--   inteiras de `precos_pncp_resultados`, SECURITY INVOKER, mesma regra da
--   0052: metade dos termos, candidatos pelos raros, mesma ordem —
--   `ts_rank` sobre todos os termos, data desc, id) e muda ONDE trabalha:
--     1. candidatos, contagem de termos, ordem e LIMITE na enxuta
--        (`precos_interno.busca`), com poda por ano (`dia`);
--     2. só as ≤ 200 linhas escolhidas são lidas na larga, pela chave.
--   O resultado é o mesmo da 0054 (prova: `tests/test_migracao_0057.py`
--   compara as duas sobre o mesmo cenário).
--
-- A CONFERÊNCIA RECUSA ENXUTA INCOMPLETA
--   A troca só passa se a enxuta tiver exatamente o mesmo número de linhas
--   da larga: buscar numa enxuta pela metade perderia referências caladas.
--
-- ROLLBACK
--   Reaplicar o corpo da 0054 (`supabase/migrations/0054_…`, só o
--   `create or replace function public.precos_pncp_buscar`).
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * o disco: a larga continua do mesmo tamanho (ver 0056);
--   * busca SEM janela de data (`p_desde` nulo) continua lendo todos os anos.

create or replace function public.precos_pncp_buscar(
  p_termos text[],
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
  v_comuns text[];
  v_frequencias real[];
  v_termos tsquery[] := '{}';
  v_freq real[] := '{}';
  v_todos tsquery;
  v_raros tsquery;
  v_n integer;
  v_k integer;
  v_termo text;
  v_q tsquery;
  v_f real;
  v_lexema text;
  v_pos integer;
begin
  select pg_catalog.array_agg(f.lexema), pg_catalog.array_agg(f.frequencia)
    into v_comuns, v_frequencias
    from public.precos_pncp_frequencias() f;

  for v_termo in
    select distinct left(t, 60)
      from unnest(coalesce(p_termos, '{}'::text[])) with ordinality as u(t, n)
     where n <= 24
  loop
    v_q := pg_catalog.plainto_tsquery('portuguese'::regconfig, v_termo);
    continue when v_q is null or pg_catalog.numnode(v_q) = 0;
    v_f := 1;
    foreach v_lexema in array
        pg_catalog.tsvector_to_array(pg_catalog.to_tsvector('portuguese'::regconfig, v_termo))
    loop
      v_pos := pg_catalog.array_position(v_comuns, v_lexema);
      v_f := least(v_f, coalesce(v_frequencias[v_pos], 0));
    end loop;
    v_termos := v_termos || v_q;
    v_freq := v_freq || v_f;
  end loop;

  v_n := coalesce(pg_catalog.array_length(v_termos, 1), 0);
  if v_n = 0 then
    return;
  end if;
  v_k := ceil(v_n / 2.0)::integer;

  select pg_catalog.string_agg('(' || x::text || ')', ' | ')::tsquery
    into v_todos from unnest(v_termos) as x;
  select pg_catalog.string_agg('(' || x::text || ')', ' | ' order by fr, x::text)::tsquery
    into v_raros
    from (select x, fr from unnest(v_termos, v_freq) as u(x, fr)
           order by fr, x::text limit v_n - v_k + 1) s;

  -- `dia` = coalesce(data_resultado, 2000-01-01): com janela, a linha sem data
  -- já não passava em `data_resultado >= p_desde`; a condição em `dia` só poda
  return query execute
    'with escolhidas as (
       select b.id_externo, b.data_resultado, pg_catalog.ts_rank(b.busca, $2) as rk
         from precos_interno.busca b
        where b.busca @@ $1
          and b.vigente
          and ($3::text is null or b.uf = upper($3))
          and ($4::date is null or b.dia >= $4)
          and ($5::date is null or b.dia <= $5)
          and ($4::date is null or b.data_resultado >= $4)
          and ($5::date is null or b.data_resultado <= $5)
          and (select count(*) from unnest($6::tsquery[]) as z(q) where b.busca @@ z.q) >= $7
        order by rk desc, b.data_resultado desc nulls last, b.id_externo
        limit least(greatest(coalesce($8, 50), 1), 200))
     select r.*
       from escolhidas e
       join public.precos_pncp_resultados r on r.id_externo = e.id_externo
      order by e.rk desc, e.data_resultado desc nulls last, e.id_externo'
    using v_raros, v_todos, p_uf, p_desde, p_ate, v_termos, v_k, p_limite;
end
$$;

revoke all on function public.precos_pncp_buscar(text[], text, date, date, integer)
  from public, anon;
grant execute on function public.precos_pncp_buscar(text[], text, date, date, integer)
  to authenticated;
grant execute on function public.precos_pncp_buscar(text[], text, date, date, integer)
  to service_role;

notify pgrst, 'reload schema';

do $$
declare
  faltou text := '';
  busca constant regprocedure :=
    'public.precos_pncp_buscar(text[], text, date, date, integer)'::regprocedure;
  v_conf text[];
  n_larga bigint;
  n_enxuta bigint;
begin
  select count(*) into n_larga from public.precos_pncp_resultados;
  select count(*) into n_enxuta from precos_interno.busca;
  if n_larga <> n_enxuta then
    faltou := faltou || format(' enxuta_incompleta:%s_de_%s', n_enxuta, n_larga);
  end if;
  select proconfig into v_conf from pg_proc where oid = busca;
  if (select prosecdef from pg_proc where oid = busca) then
    faltou := faltou || ' busca_virou_definer';
  end if;
  if v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' search_path_aberto';
  end if;
  if has_function_privilege('anon', busca, 'execute') then
    faltou := faltou || ' anon_executa';
  end if;
  if not has_function_privilege('authenticated', busca, 'execute') then
    faltou := faltou || ' authenticated_sem_execute';
  end if;
  if faltou <> '' then
    raise exception 'A 0057 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
