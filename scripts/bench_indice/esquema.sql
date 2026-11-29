-- Bancada de carga do índice do PNCP (isolada; NUNCA aplicar em produção).
-- Mesmas colunas da tabela de produção que pesam na busca; `bruto` com o
-- tamanho médio medido em produção (1,36 KB) para a largura da linha ser real.

create extension if not exists rum;

-- (A) a tabela de hoje: larga
create table if not exists largo (
  id_externo text primary key,
  descricao_busca text not null,
  data_resultado date,
  uf char(2),
  vigente boolean not null default true,
  bruto text,
  busca tsvector generated always as (to_tsvector('portuguese'::regconfig, descricao_busca)) stored
);

-- (B) tabela de busca enxuta: só o que a busca lê
create table if not exists enxuto (
  id_externo text primary key,
  data_resultado date,
  uf char(2),
  vigente boolean not null default true,
  busca tsvector not null
);

-- (D) enxuta particionada por ano de resultado
create table if not exists enxuto_ano (
  id_externo text not null,
  data_resultado date not null,
  uf char(2),
  vigente boolean not null default true,
  busca tsvector not null
) partition by range (data_resultado);
create table if not exists enxuto_ano_antes partition of enxuto_ano for values from (minvalue) to ('2024-01-01');
create table if not exists enxuto_ano_2024 partition of enxuto_ano for values from ('2024-01-01') to ('2025-01-01');
create table if not exists enxuto_ano_2025 partition of enxuto_ano for values from ('2025-01-01') to ('2026-01-01');
create table if not exists enxuto_ano_2026 partition of enxuto_ano for values from ('2026-01-01') to ('2027-01-01');
create table if not exists enxuto_ano_depois partition of enxuto_ano for values from ('2027-01-01') to (maxvalue);

-- Busca genérica: modo 'antiga' (OU de qualquer termo, como a 0042),
-- 'raros' (a 0052) e 'rum' (a regra da 0052, ordem pelo índice RUM).
create or replace function bench_buscar(p_tabela text, p_termos text[], p_desde date,
                                        p_limite int, p_modo text)
returns table (id_externo text, rk real, data_resultado date)
language plpgsql stable as $f$
declare
  v_comuns text[]; v_freq_c real[]; v_q tsquery[] := '{}'; v_f real[] := '{}';
  v_todos tsquery; v_raros tsquery; v_n int; v_k int; t text; q tsquery; f real; lex text; i int;
begin
  if p_modo = 'antiga' then
    return query execute format(
      'with c as (select websearch_to_tsquery(''portuguese'', coalesce((select string_agg(left(t,60), '' or '')
          from unnest($1::text[]) with ordinality u(t,n) where n<=24), '''')) q)
       select r.id_externo, ts_rank(r.busca, c.q), r.data_resultado from %I r, c
        where r.busca @@ c.q and r.vigente and ($2::date is null or r.data_resultado >= $2)
        order by 2 desc, 3 desc nulls last, 1 limit $3', p_tabela)
      using p_termos, p_desde, p_limite;
    return;
  end if;
  select s.most_common_elems::text::text[], s.most_common_elem_freqs into v_comuns, v_freq_c
    from pg_stats s where s.schemaname='public' and s.tablename=p_tabela and s.attname='busca'
    order by s.inherited desc limit 1;
  for t in select distinct left(u,60) from unnest(coalesce(p_termos,'{}')) with ordinality x(u,n) where n<=24 loop
    q := plainto_tsquery('portuguese', t);
    continue when q is null or numnode(q)=0;
    f := 1;
    foreach lex in array tsvector_to_array(to_tsvector('portuguese', t)) loop
      i := array_position(v_comuns, lex); f := least(f, coalesce(v_freq_c[i], 0));
    end loop;
    v_q := v_q || q; v_f := v_f || f;
  end loop;
  v_n := coalesce(array_length(v_q,1),0);
  if v_n = 0 then return; end if;
  v_k := ceil(v_n/2.0);
  select string_agg('('||x::text||')',' | ')::tsquery into v_todos from unnest(v_q) x;
  select string_agg('('||x::text||')',' | ' order by fr, x::text)::tsquery into v_raros
    from (select x, fr from unnest(v_q, v_f) u(x, fr) order by fr, x::text limit v_n - v_k + 1) s;
  if p_modo = 'rum' then
    return query execute format(
      'select r.id_externo, ts_rank(r.busca, $2), r.data_resultado from %I r
        where r.busca @@ $1 and r.vigente and ($3::date is null or r.data_resultado >= $3)
          and (select count(*) from unnest($4::tsquery[]) z(x) where r.busca @@ z.x) >= $5
        order by r.busca <=> $2 limit $6', p_tabela)
      using v_raros, v_todos, p_desde, v_q, v_k, p_limite;
    return;
  end if;
  return query execute format(
    'select r.id_externo, ts_rank(r.busca, $2), r.data_resultado from %I r
      where r.busca @@ $1 and r.vigente and ($3::date is null or r.data_resultado >= $3)
        and (select count(*) from unnest($4::tsquery[]) z(x) where r.busca @@ z.x) >= $5
      order by 2 desc, 3 desc nulls last, 1 limit $6', p_tabela)
    using v_raros, v_todos, p_desde, v_q, v_k, p_limite;
end $f$;
