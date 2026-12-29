-- ## Painel de processos: situação e etapa calculadas no banco.
-- ##
-- ## ESTADO: APLICADA em produção em 29/12/2026, com o nome
-- ## `painel_de_processos`. Em outro ambiente, ANTES da imagem que filtra por
-- ## elas: o PostgREST recusa coluna que não conhece.
--
-- O QUE FAZ
-- Quatro campos calculados de `processos` e uma contagem, para a tela filtrar
-- e contar sobre TODOS os processos visíveis, não sobre uma página:
--   processo_etapa      primeiro documento exigido ainda não aprovado
--                       ('concluido' quando não falta nenhum);
--   processo_situacao   em_elaboracao | aguardando_precos | em_revisao | concluido;
--   processo_titulo     o nome que a lista mostra, para ordenar por ele;
--   processos_painel()  quantos em cada situação e etapa.
--
-- DUAS CONTAS, UMA REGRA
-- A regra é de `src/processos.py`. Aqui ela é repetida porque filtrar e
-- paginar exige que o banco a conheça; a tela continua mostrando o texto
-- que o domínio calcula. `tests/test_painel_de_processos.py` compara as duas,
-- caso a caso, e reprova se divergirem.
--
-- TUDO `security invoker`: quem decide o que a pessoa conta é o RLS da 0020.
-- Nenhuma lê tabela de preços.
--
-- O QUE NÃO RESOLVE: não há índice por situação. A conta lê as chaves de
-- `documentos` de cada processo do órgão, o que serve a milhares, não a
-- milhões.
--
-- ROLLBACK: voltar a imagem e, depois, derrubar as cinco funções
-- (supabase/rollback/20261229040000_painel_de_processos.sql). Não há dado.

create or replace function public.processo_aprovados(processo public.processos)
returns text[] language sql stable security invoker set search_path = '' as $$
  select coalesce(processo.aprovados, '{}'::text[]) || coalesce(
    (select array_agg(d.tipo) from public.documentos_editor d
      where d.processo_id = processo.id and d.status in ('aprovado', 'emitido')), '{}'::text[])
$$;

create or replace function public.processo_etapa(processo public.processos)
returns text language sql stable security invoker set search_path = '' as $$
  select coalesce((
    select e.tipo
      from unnest(array['dfd', 'etp', 'mapa_riscos', 'tr', 'edital', 'arp']) with ordinality e(tipo, ordem)
     where (e.tipo <> 'mapa_riscos'
            or processo.dados -> '_fluxo_mapa_riscos' = 'true'::jsonb
            or coalesce(processo.documentos ? 'mapa_riscos', false))
       and (e.tipo <> 'arp' or translate(lower(coalesce(processo.dados ->> 'modelo_execucao', '')), 'Ç', 'ç')
                               like '%registro de preços%')
       and e.tipo <> all (public.processo_aprovados(processo))
     order by e.ordem limit 1), 'concluido')
$$;

create or replace function public.processo_situacao(processo public.processos)
returns text language sql stable security invoker set search_path = '' as $$
  select case
    when public.processo_etapa(processo) = 'concluido' then 'concluido'
    when coalesce(processo.dados ->> 'pesquisa_preco_id', '') = ''
         and coalesce(jsonb_typeof(processo.dados -> 'itens' -> 0), 'null') <> 'null'
         and 'dfd' = any (public.processo_aprovados(processo))
         and 'etp' <> all (public.processo_aprovados(processo)) then 'aguardando_precos'
    when exists (
      select 1 from unnest(array['dfd', 'etp', 'mapa_riscos', 'tr', 'edital', 'arp']) t(tipo)
       where coalesce(processo.documentos ? t.tipo, false)
         and (t.tipo <> 'arp' or translate(lower(coalesce(processo.dados ->> 'modelo_execucao', '')), 'Ç', 'ç')
                                 like '%registro de preços%')
         and t.tipo <> all (public.processo_aprovados(processo))) then 'em_revisao'
    else 'em_elaboracao' end
$$;

create or replace function public.processo_titulo(processo public.processos)
returns text language sql immutable security invoker set search_path = '' as $$
  select coalesce(nullif(btrim(processo.nome), ''),
                  nullif(concat_ws(' — ', nullif(btrim(processo.orgao), ''),
                                          nullif(btrim(processo.objeto), '')), ''),
                  'Processo sem nome')
$$;

create or replace function public.processos_painel()
returns jsonb language sql stable security invoker set search_path = '' as $$
  with p as materialized (
    select public.processo_situacao(x) as situacao, public.processo_etapa(x) as etapa
      from public.processos x)
  select jsonb_build_object(
    'total', (select count(*) from p),
    'situacoes', coalesce((select jsonb_object_agg(s.situacao, s.n)
                             from (select situacao, count(*) n from p group by 1) s), '{}'::jsonb),
    'etapas', coalesce((select jsonb_object_agg(e.etapa, e.n)
                          from (select etapa, count(*) n from p group by 1) e), '{}'::jsonb))
$$;

revoke all on function public.processo_aprovados(public.processos),
  public.processo_etapa(public.processos), public.processo_situacao(public.processos),
  public.processo_titulo(public.processos), public.processos_painel() from public, anon, authenticated, service_role;
grant execute on function public.processo_aprovados(public.processos),
  public.processo_etapa(public.processos), public.processo_situacao(public.processos),
  public.processo_titulo(public.processos), public.processos_painel() to authenticated;

notify pgrst, 'reload schema';

do $$
declare faltou text;
begin
  select string_agg(f.proname, ', ') into faltou from pg_proc f
   where f.pronamespace = 'public'::regnamespace
     and f.proname in ('processo_aprovados', 'processo_etapa', 'processo_situacao', 'processo_titulo',
                       'processos_painel')
     and (f.prosecdef or f.provolatile = 'v'
          or not coalesce(f.proconfig @> array['search_path=""'], false)
          or has_function_privilege('anon', f.oid, 'execute')
          or not has_function_privilege('authenticated', f.oid, 'execute'));
  if faltou is null and has_any_column_privilege('anon', 'public.processos', 'select') then
    faltou := 'anon lê processos';
  end if;
  if faltou is not null then
    raise exception 'O painel de processos não cumpriu o que afirma: %', faltou;
  end if;
end
$$;
