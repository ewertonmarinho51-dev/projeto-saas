-- ## 0064 — Busca do índice do PNCP em camadas (função NOVA, atrás de flag)
-- ## ESTADO: APLICADA em produção em 14/12/2026 (m0064_precos_pncp_buscar_em_camadas),
-- ##   conferida como `authenticated`: 50 linhas com bruto recomposto. Flag OFF.
-- ## ENSAIO: CI (`tests/test_migracao_0064.py`, PostgreSQL) e, em produção,
-- ##   função temporária equivalente (`pg_temp`, só leitura) em 14/12/2026:
-- ##   12 itens reais do lote de 12/12 → atual 5/12 acima de 8 s (mediana
-- ##   ~7 s), camadas máximo 1,8 s; 95,4% das linhas em comum (478/501).
-- ##   Grupos curtos: "papel a4 75g branco" 27,9 s → 0,08 s.
-- ##   Relatório: `docs/cotacao-jan27/01_RCA_FASE0.md`.
--
-- POR QUÊ
--   No lote de 12/12 (274 itens), 125 itens perderam a fonte principal
--   porque `precos_pncp_buscar` passou do tempo limite de 8 s do
--   PostgREST, e 35 dos 39 "sem referência compatível" eram isso. Com
--   ~7,6 M linhas na enxuta, o OU dos termos raros casa com centenas de
--   milhares de linhas; cada uma é visitada, ranqueada e ordenada antes do
--   LIMIT.
--
-- O QUE FAZ
--   Cria `public.precos_pncp_buscar_camadas`, com o MESMO contrato de
--   `precos_pncp_buscar` (assinatura, linhas inteiras de
--   `precos_pncp_resultados` com o bruto recomposto, SECURITY INVOKER,
--   `search_path` vazio, mínimo de metade dos termos). Muda a ordem de
--   escolha:
--     1. camada m = n (todos os termos), depois n-1, … até k = ⌈n/2⌉;
--        cada camada é o OU das conjunções de m termos, que o GIN resolve
--        sem visitar as linhas que não servem;
--     2. dentro da camada, a ordem é a de sempre (`ts_rank`, data desc, id);
--     3. para quando juntar o limite; linha de camada mais alta vem antes;
--     4. se a camada teria mais de 64 conjunções, o resto (até k) vem pela
--        regra da 0057 (OU dos raros + contagem), sem repetir linha.
--   A função antiga NÃO muda. Quem escolhe é o app, pela flag
--   `flag_precos_busca_indice_camadas` (default OFF; flag ilegível = antiga).
--
-- DIFERENÇA DE RESULTADO (é proposital e está medida)
--   Linha que casa com mais termos passa à frente de linha que casa com
--   menos e tinha `ts_rank` maior. O mínimo (metade dos termos), a janela,
--   a UF, `vigente` e o limite são os mesmos. Nenhuma regra da cesta muda.
--
-- ROLLBACK
--   Desligar a flag (o app volta a chamar `precos_pncp_buscar`). A função
--   nova pode ficar; para removê-la:
--   `drop function public.precos_pncp_buscar_camadas(text[], text, date, date, integer);`
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * descrição longa cujas camadas altas estouram 64 conjunções e caem na
--     regra antiga com termos comuns ainda pode ser lenta (medido: ≤ 1,8 s
--     na amostra, sem garantia);
--   * busca SEM janela de data continua lendo todos os anos;
--   * o tempo esgotado ainda vira "índice não respondeu" no item; a
--     classificação como consulta parcial é mudança do app, não daqui.

create or replace function public.precos_pncp_buscar_camadas(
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
  v_n integer;
  v_k integer;
  v_m integer;
  v_termo text;
  v_q tsquery;
  v_f real;
  v_lexema text;
  v_pos integer;
  v_lim integer := least(greatest(coalesce(p_limite, 50), 1), 200);
  v_combinacoes numeric;
  v_disjuncao text;
  v_estourou boolean := false;
  v_todos tsquery;
  v_raros tsquery;
  v_ids text[] := '{}';
  v_novos text[];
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

  for v_m in reverse v_n .. v_k loop
    v_combinacoes := pg_catalog.factorial(v_n)
                     / (pg_catalog.factorial(v_m) * pg_catalog.factorial(v_n - v_m));
    if v_combinacoes > 64 then
      v_estourou := true;
      exit;
    end if;

    -- OU das conjunções de m termos (combinações de índices 1..n)
    with recursive c(ultimo, itens, tamanho) as (
      select i, array[i], 1 from generate_series(1, v_n) as i
      union all
      select j, c.itens || j, c.tamanho + 1
        from c, generate_series(1, v_n) as j
       where j > c.ultimo and c.tamanho < v_m)
    select pg_catalog.string_agg(
             '(' || (select pg_catalog.string_agg('(' || v_termos[x]::text || ')', ' & ')
                       from unnest(c.itens) as x) || ')', ' | ')
      into v_disjuncao
      from c where c.tamanho = v_m;
    v_q := v_disjuncao::tsquery;

    select coalesce(pg_catalog.array_agg(s.id_externo order by s.rk desc, s.data_resultado desc nulls last, s.id_externo), '{}')
      into v_novos
      from (select b.id_externo, b.data_resultado, pg_catalog.ts_rank(b.busca, v_q) as rk
              from precos_interno.busca b
             where b.busca @@ v_q
               and b.vigente
               and (p_uf is null or b.uf = upper(p_uf))
               and (p_desde is null or b.dia >= p_desde)
               and (p_ate is null or b.dia <= p_ate)
               and (p_desde is null or b.data_resultado >= p_desde)
               and (p_ate is null or b.data_resultado <= p_ate)
               and not (b.id_externo = any (v_ids))
             order by rk desc, b.data_resultado desc nulls last, b.id_externo
             limit v_lim - coalesce(pg_catalog.array_length(v_ids, 1), 0)) s;
    v_ids := v_ids || v_novos;
    exit when coalesce(pg_catalog.array_length(v_ids, 1), 0) >= v_lim;
  end loop;

  -- camadas largas demais: o resto vem pela regra da 0057
  if v_estourou and coalesce(pg_catalog.array_length(v_ids, 1), 0) < v_lim then
    select pg_catalog.string_agg('(' || x::text || ')', ' | ')::tsquery
      into v_todos from unnest(v_termos) as x;
    select pg_catalog.string_agg('(' || x::text || ')', ' | ' order by fr, x::text)::tsquery
      into v_raros
      from (select x, fr from unnest(v_termos, v_freq) as u(x, fr)
             order by fr, x::text limit v_n - v_k + 1) s;
    select coalesce(pg_catalog.array_agg(s.id_externo order by s.rk desc, s.data_resultado desc nulls last, s.id_externo), '{}')
      into v_novos
      from (select b.id_externo, b.data_resultado, pg_catalog.ts_rank(b.busca, v_todos) as rk
              from precos_interno.busca b
             where b.busca @@ v_raros
               and b.vigente
               and (p_uf is null or b.uf = upper(p_uf))
               and (p_desde is null or b.dia >= p_desde)
               and (p_ate is null or b.dia <= p_ate)
               and (p_desde is null or b.data_resultado >= p_desde)
               and (p_ate is null or b.data_resultado <= p_ate)
               and (select count(*) from unnest(v_termos) as z(q) where b.busca @@ z.q) >= v_k
               and not (b.id_externo = any (v_ids))
             order by rk desc, b.data_resultado desc nulls last, b.id_externo
             limit v_lim - coalesce(pg_catalog.array_length(v_ids, 1), 0)) s;
    v_ids := v_ids || v_novos;
  end if;

  return query
    select (pg_catalog.jsonb_populate_record(r, pg_catalog.jsonb_build_object(
              'bruto', public.precos_pncp_bruto_completo(r.bruto, r.cabecalho_hash)))).*
      from unnest(v_ids) with ordinality as e(id_externo, ordem)
      join public.precos_pncp_resultados r on r.id_externo = e.id_externo
     order by e.ordem;
end
$$;

revoke all on function public.precos_pncp_buscar_camadas(text[], text, date, date, integer)
  from public, anon;
grant execute on function public.precos_pncp_buscar_camadas(text[], text, date, date, integer)
  to authenticated;
grant execute on function public.precos_pncp_buscar_camadas(text[], text, date, date, integer)
  to service_role;

notify pgrst, 'reload schema';

do $$
declare
  faltou text := '';
  busca constant regprocedure :=
    'public.precos_pncp_buscar_camadas(text[], text, date, date, integer)'::regprocedure;
  v_conf text[];
begin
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
    raise exception 'A 0064 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
