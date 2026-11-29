-- ## 0054 — Frequência das palavras do índice do PNCP visível à busca de quem chama
-- ## ESTADO: APLICADA em produção em 29/11/2026 como
-- ##   `m0054_precos_pncp_frequencia_dos_termos`; ANALYZE rodado à parte (8.209
-- ##   palavras ranqueadas). 20 buscas reais como `authenticated`, desde 2025-11-29:
-- ##   antes média 5.511 ms, P95 11.594; depois, frio, média 3.064, P95 9.597;
-- ##   quente, média 86, P95 210. O que sobra é leitura de disco (linha larga).
--
-- O ACHADO (29/11/2026, produção, logo depois da 0052)
--   A 0052 escolhe os termos RAROS pela estatística da coluna
--   (`pg_stats.most_common_elems`). Medida como `postgres`: 899 ms. Medida como
--   `authenticated` — quem chama de verdade —: 6.263 ms. O PostgreSQL esconde
--   `pg_stats` de tabela com RLS ativo para quem está sujeito ao RLS
--   (`row_security_active`): `authenticated` vê 0 linhas, toda frequência vira
--   0 e a escolha dos "raros" vira alfabética (às vezes "cabo"). O RESULTADO
--   continua o mesmo (qualquer escolha de n − k + 1 termos é correta); a
--   velocidade, não.
--
-- O QUE FAZ
--   * `precos_pncp_frequencias()`: SECURITY DEFINER, sem argumento, devolve
--     (lexema, frequência) SÓ da coluna `busca` de `precos_pncp_resultados`;
--   * a 0052 passa a ler daí;
--   * a estatística da coluna sobe para 1000 (≈10 mil palavras ranqueadas em vez
--     de ≈1 mil).
--
-- O ANALYZE FICA FORA DESTA MIGRAÇÃO (29/11/2026, medido em produção)
--   Com alvo 1000 ele amostra 300 mil linhas de uma tabela de 2,2 GB e passou
--   dos 2 minutos de `statement_timeout` da aplicação de migração: a
--   transação inteira voltou atrás. Ele não muda nada do que esta migração
--   afirma (a busca funciona com a estatística que houver; só escolhe melhor
--   com mais palavras), então roda depois, à parte:
--     set statement_timeout = '15min';
--     analyze public.precos_pncp_resultados (busca);
--   Se não rodar, o autovacuum faz o mesmo na próxima análise automática,
--   já com o alvo novo.
--
-- POR QUE O DEFINER NÃO ABRE NADA
--   * a tabela já é legível por inteiro por `authenticated` (política
--     `using (true)` da 0042, dado público de compras); a frequência é um
--     agregado dela;
--   * sem argumento: não dá para apontar para outra tabela/coluna;
--   * `search_path = ''`, nada a anon/public.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a largura da linha e a escala (ver docs/precos-escala/PROGRESSO.md).

alter table public.precos_pncp_resultados alter column busca set statistics 1000;

create or replace function public.precos_pncp_frequencias()
returns table (lexema text, frequencia real)
language sql
stable
security definer
set search_path = ''
as $$
  select e.lexema, e.frequencia
    from pg_catalog.pg_stats s,
         unnest(s.most_common_elems::text::text[], s.most_common_elem_freqs)
           as e(lexema, frequencia)
   where s.schemaname = 'public' and s.tablename = 'precos_pncp_resultados'
     and s.attname = 'busca' and e.lexema is not null
$$;

comment on function public.precos_pncp_frequencias() is
  'Frequência (ANALYZE) das palavras da busca do índice do PNCP; agregado de tabela já '
  'legível por authenticated (0054). Usada pela precos_pncp_buscar.';

revoke all on function public.precos_pncp_frequencias() from public, anon;
grant execute on function public.precos_pncp_frequencias() to authenticated;
grant execute on function public.precos_pncp_frequencias() to service_role;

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
  -- frequência pela função da 0054: `pg_stats` fica oculto a quem está
  -- sujeito ao RLS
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

  return query execute
    'select r.*
       from public.precos_pncp_resultados r
      where r.busca @@ $1
        and r.vigente
        and ($3::text is null or r.uf = upper($3))
        and ($4::date is null or r.data_resultado >= $4)
        and ($5::date is null or r.data_resultado <= $5)
        and (select count(*) from unnest($6::tsquery[]) as z(q) where r.busca @@ z.q) >= $7
      order by pg_catalog.ts_rank(r.busca, $2) desc, r.data_resultado desc nulls last,
               r.id_externo
      limit least(greatest(coalesce($8, 50), 1), 200)'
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
  freq constant regprocedure := 'public.precos_pncp_frequencias()'::regprocedure;
  busca constant regprocedure :=
    'public.precos_pncp_buscar(text[], text, date, date, integer)'::regprocedure;
  v_conf text[];
begin
  select proconfig into v_conf from pg_proc where oid = freq;
  if not (select prosecdef from pg_proc where oid = freq) then
    faltou := faltou || ' frequencias_nao_definer';
  end if;
  if (select prosecdef from pg_proc where oid = busca) then
    faltou := faltou || ' busca_virou_definer';
  end if;
  if v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' frequencias_search_path_aberto';
  end if;
  if (select pronargs from pg_proc where oid = freq) <> 0 then
    faltou := faltou || ' frequencias_com_argumento';
  end if;
  if has_function_privilege('anon', freq, 'execute')
     or has_function_privilege('anon', busca, 'execute') then
    faltou := faltou || ' anon_executa';
  end if;
  if not has_function_privilege('authenticated', freq, 'execute')
     or not has_function_privilege('authenticated', busca, 'execute') then
    faltou := faltou || ' authenticated_sem_execute';
  end if;
  if (select attstattarget from pg_attribute
       where attrelid = 'public.precos_pncp_resultados'::regclass and attname = 'busca') < 1000 then
    faltou := faltou || ' estatistica_baixa';
  end if;
  if faltou <> '' then
    raise exception 'A 0054 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
