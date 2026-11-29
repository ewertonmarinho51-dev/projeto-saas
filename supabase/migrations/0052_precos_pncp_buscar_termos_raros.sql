-- ## 0052 — Busca do índice do PNCP: a regra "metade dos termos" dentro do banco
-- ## ESTADO: APLICADA em produção em 29/11/2026, como
-- ##   `m0052_precos_pncp_buscar_termos_raros` (conferência passou).
-- ##   Medida depois, como `authenticated`: 6.263 ms (antes: >8 s, cortada) —
-- ##   e não os 899 ms medidos como `postgres`: `pg_stats` é oculto a quem tem
-- ##   RLS e a escolha dos raros virava alfabética. Corrigido na 0054.
--
-- O ACHADO (29/11/2026, produção, EXPLAIN ANALYZE)
--   A aplicação manda à `precos_pncp_buscar` as PALAVRAS de cada variante
--   (`pncp_indice.grupos_da_consulta`: "condutores", "flexivel", "cabo", "pvc",
--   "750", "mm2") e a função as juntava com OU. O banco ranqueava TODA linha com
--   QUALQUER uma das palavras — 39.477 blocos lidos, 12.083 ms para um item —, e
--   só depois a aplicação descartava o que não tinha metade das palavras
--   (`compras_gov._casa`). A RPC custava 1.579 ms em média, até 8 s; no lote real
--   de 28/11 o `statement_timeout` de 8 s cortou 62 buscas, que viraram "índice
--   não respondeu" e tiraram referência da cotação.
--
-- O QUE FAZ
--   A mesma regra, dentro do banco: só volta linha com pelo menos k = ⌈n/2⌉ dos
--   n termos. Para achar essas linhas sem varrer as comuns, o princípio da casa
--   dos pombos: quem tem k dos n termos tem, obrigatoriamente, pelo menos um de
--   QUAISQUER n − k + 1 deles. A função escolhe os n − k + 1 mais RAROS (pela
--   estatística da própria coluna, `pg_stats.most_common_elems`, que o ANALYZE
--   mantém; termo fora da lista é raro) e usa o GIN só com eles; depois confere
--   a contagem e ranqueia com o MESMO `ts_rank` sobre o OU de todos os termos.
--
--   Resultado: o conjunto devolvido CONTÉM o que a aplicação aproveitava (prova
--   no cabeçalho de `tests/test_migracao_0052.py`): a linha da lista antiga que
--   tinha metade dos termos está entre as k-casadas de maior rank, então está na
--   lista nova. A estatística só decide a VELOCIDADE: qualquer escolha de
--   n − k + 1 termos dá o mesmo resultado (sem estatística, ainda correto).
--
--   Medido em produção (função temporária, mesmo cache): 10.002 → 899 ms; blocos
--   do disco 32.935 → 5.459; 0 linha aproveitável perdida em 50.
--
-- DECISÕES
--   * mesma assinatura, mesmo retorno, `security invoker`, `search_path = ''`,
--     mesmos grants da 0042 (authenticated e service_role; nada a anon/public);
--   * mesmos tetos da 0042: 24 termos, 60 caracteres cada, 1–200 linhas;
--   * `return query execute` com parâmetros: o plano é feito com o tsquery de
--     verdade (o plano genérico de uma função SQL estimava errado o GIN).
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a largura da linha (2,2 KB, 1,4 KB dela é o `bruto`): cada candidato ainda
--     custa ~1 página. É o próximo passo, medido em bancada isolada;
--   * o crescimento a dezenas de milhões de linhas (tabela de busca enxuta,
--     recorte por data, RUM) — ver docs/precos-escala/PROGRESSO.md;
--   * o filtro da aplicação continua lá (defesa em profundidade): ele vira
--     redundante, não errado.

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
  -- frequência de cada lexema entre os mais comuns da coluna (ANALYZE);
  -- quem não está na lista é mais raro que todos os da lista
  select s.most_common_elems::text::text[], s.most_common_elem_freqs
    into v_comuns, v_frequencias
    from pg_catalog.pg_stats s
   where s.schemaname = 'public' and s.tablename = 'precos_pncp_resultados'
     and s.attname = 'busca';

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

comment on function public.precos_pncp_buscar(text[], text, date, date, integer) is
  'Resultados homologados do PNCP no índice: linhas com ao menos metade dos termos, '
  'achadas pelos termos raros (0052); ranking ts_rank sobre todos os termos.';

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
  funcao constant regprocedure :=
    'public.precos_pncp_buscar(text[], text, date, date, integer)'::regprocedure;
  p record;
begin
  select p2.prosecdef, p2.proconfig, l.lanname, p2.provolatile
    into p
    from pg_proc p2 join pg_language l on l.oid = p2.prolang
   where p2.oid = funcao;
  if p.prosecdef then
    faltou := faltou || ' virou_security_definer';
  end if;
  if p.proconfig is null or not ('search_path=""' = any (p.proconfig)) then
    faltou := faltou || ' search_path_aberto';
  end if;
  if p.lanname <> 'plpgsql' then
    faltou := faltou || ' corpo_antigo';
  end if;
  if p.provolatile <> 's' then
    faltou := faltou || ' nao_stable';
  end if;
  if has_function_privilege('anon', funcao, 'execute') then
    faltou := faltou || ' anon_executa';
  end if;
  if not has_function_privilege('authenticated', funcao, 'execute') then
    faltou := faltou || ' authenticated_sem_execute';
  end if;
  if not has_function_privilege('service_role', funcao, 'execute') then
    faltou := faltou || ' service_role_sem_execute';
  end if;
  if (select count(*) from public.precos_pncp_buscar('{}'::text[])) <> 0 then
    faltou := faltou || ' sem_termo_devolve_linha';
  end if;
  if faltou <> '' then
    raise exception 'A 0052 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
