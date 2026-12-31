-- ## Soma dos itens da pesquisa calculada no banco, para a LISTA (QA-08).
-- ##
-- ## ESTADO: APLICADA em produção em 31/12/2026 ~15:40 UTC, com o nome
-- ## `soma_dos_itens_da_pesquisa`, ANTES da imagem que a seleciona (o
-- ## PostgREST recusa campo que não conhece). Conferido depois: invoker e
-- ## stable, anon sem EXECUTE, authenticated com; na cotação de 383 itens a
-- ## soma do banco é a da regra da API; 29 pesquisas antes e depois.
--
-- O ACHADO (QA-08 do #304, P-05 da matriz)
-- A página da pesquisa mostra a soma dos itens (`soma_dos_itens`, calculada
-- na API sobre os itens lidos). A lista mostrava `valor_global`, que só é
-- gravado ao APLICAR a pesquisa ao processo: pesquisa concluída e não aplicada
-- aparecia como "Valor global não calculado" na lista e com R$ 12.089,69 na
-- página. A tela foi mitigada (omite o valor); o fundo é a lista não ter a
-- soma. Ler os itens de 20 pesquisas na lista esbarraria no teto de linhas do
-- PostgREST (1.000) e não há agregação ligada nele.
--
-- O QUE FAZ
-- `pesquisa_soma_dos_itens(pesquisas_preco)`: campo calculado do PostgREST
-- (`select=...,pesquisa_soma_dos_itens`). Soma `preco_total` dos itens NÃO
-- retirados (`removido_em is null`), a mesma regra de `_soma_dos_itens` da
-- API e de `cotacoes.py`. Sem item com total, devolve NULL, como a API.
-- Uma soma por linha da lista (≤ 100), pelo índice (pesquisa_id, numero).
--
-- `security invoker`: quem decide que itens a pessoa soma é o RLS de
-- `pesquisa_preco_itens`. A função não enxerga nada que a pessoa não leria.
-- EXECUTE só para `authenticated`: o default do PostgreSQL dá a PUBLIC, e o
-- `pg_default_acl` de `supabase_admin` daria a `anon`.
--
-- O QUE NÃO RESOLVE: `valor_global` continua sendo o valor APLICADO ao
-- processo; a soma é a do momento. A tela decide qual mostrar.
--
-- ROLLBACK: voltar a imagem e, depois,
-- supabase/rollback/20261231120000_soma_dos_itens_da_pesquisa.sql. Não há dado.

create or replace function public.pesquisa_soma_dos_itens(pesquisa public.pesquisas_preco)
returns numeric language sql stable security invoker set search_path = '' as $$
  select sum(i.preco_total) from public.pesquisa_preco_itens i
   where i.pesquisa_id = pesquisa.id and i.tenant_id = pesquisa.tenant_id
     and i.removido_em is null
$$;

revoke all on function public.pesquisa_soma_dos_itens(public.pesquisas_preco)
  from public, anon, authenticated, service_role;
grant execute on function public.pesquisa_soma_dos_itens(public.pesquisas_preco) to authenticated;

notify pgrst, 'reload schema';

do $$
declare faltou text;
begin
  select string_agg(f.proname, ', ') into faltou from pg_proc f
   where f.pronamespace = 'public'::regnamespace
     and f.proname = 'pesquisa_soma_dos_itens'
     and (f.prosecdef or f.provolatile = 'v'
          or not coalesce(f.proconfig @> array['search_path=""'], false)
          or has_function_privilege('anon', f.oid, 'execute')
          or not has_function_privilege('authenticated', f.oid, 'execute'));
  if faltou is null and not exists (select 1 from pg_proc f
       where f.pronamespace = 'public'::regnamespace and f.proname = 'pesquisa_soma_dos_itens') then
    faltou := 'função ausente';
  end if;
  if faltou is null and has_table_privilege('anon', 'public.pesquisa_preco_itens', 'select') then
    faltou := 'anon lê itens';
  end if;
  if faltou is not null then
    raise exception 'A soma dos itens da pesquisa não cumpriu o que afirma: %', faltou;
  end if;
end
$$;
