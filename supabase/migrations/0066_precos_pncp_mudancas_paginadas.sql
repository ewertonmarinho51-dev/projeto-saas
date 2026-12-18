-- 0066 — mudanças do índice do PNCP em páginas por cursor estável
--
-- Pacote de engenharia 2.0 (sonda de disponibilidade, PN01–PN16). A 0065
-- respondeu "o que entrou desde a última busca do item", mas em UMA
-- página de até 200 linhas ordenada por relevância: a 21ª mudança
-- pertinente depois de 20 acessórios continuava invisível, e lista cheia
-- não dizia se havia mais. A sonda (`src/precos/sonda.py`) precisa:
--
--   * ordem ESTÁVEL e independente da relevância: (visivel_em, id_externo);
--   * cursor de continuação (keyset) e indicador explícito `continua`;
--   * só o necessário para decidir pertinência e versão processada
--     (id_externo, descricao, vigente, visivel_em, hash_linha) — sem `bruto`.
--
-- O que muda: UMA função nova, `public.precos_pncp_mudancas_pagina`.
-- Nada é alterado na 0065, na tabela, no gatilho ou no importador.
--
-- Segurança: SECURITY INVOKER, search_path vazio, execute só para
-- authenticated e service_role (como a 0065). A tabela pública já tem
-- RLS de leitura para authenticated; `precos_interno.busca` é lida pela
-- função no contexto de quem chama, igual à 0065.
--
-- Custo: varre o índice parcial `(visivel_em)` da 0065 a partir do cursor,
-- com o filtro textual e o limite (máx. 200) por página.
--
-- Reversão:
--   drop function if exists public.precos_pncp_mudancas_pagina(
--     text[], timestamptz, timestamptz, text, text, date, date, integer);
--
-- Ensaio: schema real na pilha do CI (job api-rls, verde no 699e9c9). Sem
-- projeto Supabase descartável: criar branch tem custo e não foi autorizado.
--
-- ESTADO: APLICADA EM PRODUÇÃO em 18/12/2026, ~23:29 UTC, como
-- `m0066_precos_pncp_mudancas_paginadas`, a pedido do dono ("Aplicar e
-- ligar"). A conferência do bloco final passou. Antes/depois: funções em
-- public 193 → 194; grants de tabela em public 882 → 882 (inalterados).
-- Comportamento conferido como `authenticated` (statement_timeout 8 s):
-- página de 20 com `continua` e cursor; a 2ª página pelo cursor não repete
-- nenhuma linha; `anon` recebe insufficient_privilege.
-- Custo medido antes de aplicar (mesma consulta, janela inteira desde
-- 15/12, ~1,06 mi de linhas com visivel_em): termo comum 105 ms; termo raro
-- (varre a janela toda) 1,5 s. Escala com o tamanho da janela; a sonda usa a
-- janela desde a última busca do item.
-- Flags ligadas na sequência: precos_busca_indice_novos e
-- precos_sonda_paginada (23:30 UTC).

create or replace function public.precos_pncp_mudancas_pagina(
  p_termos text[],
  p_visivel_desde timestamptz,
  p_apos_visivel timestamptz default null,
  p_apos_id text default null,
  p_uf text default null,
  p_desde date default null,
  p_ate date default null,
  p_limite integer default 50)
returns jsonb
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
  v_linhas jsonb;
  v_qtd integer;
  v_ult jsonb;
begin
  if p_visivel_desde is null then
    return pg_catalog.jsonb_build_object('linhas', '[]'::jsonb, 'continua', false,
                                         'cursor', null, 'motivo', 'sem_instante');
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
    return pg_catalog.jsonb_build_object('linhas', '[]'::jsonb, 'continua', false,
                                         'cursor', null, 'motivo', 'sem_termos');
  end if;
  v_k := ceil(v_n / 2.0)::integer;
  select pg_catalog.string_agg('(' || x::text || ')', ' | ')::tsquery
    into v_todos from unnest(v_termos) as x;

  -- uma linha a mais que o limite: é ela que prova a continuação
  with pagina as (
    select b.id_externo, b.visivel_em, b.vigente
      from precos_interno.busca b
     where b.visivel_em > p_visivel_desde
       and (p_apos_visivel is null
            or (b.visivel_em, b.id_externo) > (p_apos_visivel, coalesce(p_apos_id, '')))
       and b.busca @@ v_todos
       and (select count(*) from unnest(v_termos) as z(q) where b.busca @@ z.q) >= v_k
       and (p_uf is null or b.uf = upper(p_uf))
       and (p_desde is null or b.dia >= p_desde)
       and (p_ate is null or b.dia <= p_ate)
     order by b.visivel_em, b.id_externo
     limit v_lim + 1)
  select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
           'id_externo', p.id_externo,
           'visivel_em', p.visivel_em,
           'vigente', p.vigente,
           'descricao', r.descricao,
           'hash', r.hash_linha) order by p.visivel_em, p.id_externo),
         count(*)
    into v_linhas, v_qtd
    from pagina p
    left join public.precos_pncp_resultados r on r.id_externo = p.id_externo;

  v_linhas := coalesce(v_linhas, '[]'::jsonb);
  v_qtd := coalesce(v_qtd, 0);
  if v_qtd > v_lim then
    v_linhas := v_linhas - v_lim;            -- tira a sentinela
  end if;
  v_ult := v_linhas -> (pg_catalog.jsonb_array_length(v_linhas) - 1);
  return pg_catalog.jsonb_build_object(
    'linhas', v_linhas,
    'continua', v_qtd > v_lim,
    'cursor', case when v_ult is null then null
                   else pg_catalog.jsonb_build_array(v_ult -> 'visivel_em', v_ult -> 'id_externo') end);
end
$$;

revoke all on function public.precos_pncp_mudancas_pagina(
  text[], timestamptz, timestamptz, text, text, date, date, integer) from public, anon;
grant execute on function public.precos_pncp_mudancas_pagina(
  text[], timestamptz, timestamptz, text, text, date, date, integer) to authenticated;
grant execute on function public.precos_pncp_mudancas_pagina(
  text[], timestamptz, timestamptz, text, text, date, date, integer) to service_role;

notify pgrst, 'reload schema';

do $$
declare
  faltou text := '';
  f constant regprocedure :=
    'public.precos_pncp_mudancas_pagina(text[], timestamptz, timestamptz, text, text, date, date, integer)'::regprocedure;
  v_conf text[];
begin
  select proconfig into v_conf from pg_proc where oid = f;
  if (select prosecdef from pg_proc where oid = f) then
    faltou := faltou || ' virou_definer';
  end if;
  if v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' search_path_aberto';
  end if;
  if has_function_privilege('anon', f, 'execute') then
    faltou := faltou || ' anon_executa';
  end if;
  if not has_function_privilege('authenticated', f, 'execute') then
    faltou := faltou || ' authenticated_sem_execute';
  end if;
  if faltou <> '' then
    raise exception 'A 0066 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
