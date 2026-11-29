-- ## 0056 — Índice do PNCP: tabela de BUSCA enxuta, particionada por ano, sincronizada por gatilho
-- ## ESTADO: APLICADA em produção em 29/11/2026 como
-- ##   `m0056_precos_pncp_busca_enxuta`; preenchida em 4 fatias (≤ 2025, 1º sem.,
-- ##   3º tri. e 4º tri. de 2026): 957.457 linhas = larga, 0 divergentes
-- ##   (id, dia, vigente e busca conferidos linha a linha); ~420 MB.
-- ## ENSAIO: CI (`tests/test_migracao_0056.py`, PostgreSQL).
--
-- O ACHADO (29/11/2026, produção e bancada isolada)
--   Depois da 0054 a busca como `authenticated` custa 86 ms com cache quente e
--   3,1 s frio (P95 9,6 s): o algoritmo está certo; o que pesa é ler do disco
--   cada linha candidata da tabela LARGA (2,2 KB por linha, ≈3 por página;
--   2,2 GB numa instância de 1 GB de RAM). A bancada (Postgres 17, 1 GB,
--   corpus real) mediu, a 1 milhão de linhas, P50/P95 a frio:
--     larga (= produção hoje)       536 / 1.897 ms
--     enxuta                         25 /   603 ms
--     enxuta particionada por ano    13 /   291 ms   (recall 1,0 nas três)
--   e a 5 milhões a enxuta sem partição já ia a 2,4 / 6,1 s: o custo vira CPU
--   por candidato e cresce com o HISTÓRICO. A cotação olha 12 meses; com a
--   partição por ano o custo acompanha a JANELA, não o histórico.
--
-- O QUE FAZ
--   * schema `precos_interno` (NÃO exposto pelo PostgREST) com
--     `precos_interno.busca (id_externo, dia, data_resultado, uf, vigente,
--     busca)`, particionada por `dia` = coalesce(data_resultado, 2000-01-01),
--     uma partição por ano (antes de 2023, 2023…2028, depois), GIN por
--     partição;
--   * gatilhos AFTER na tabela larga mantêm a enxuta: INSERT insere, UPDATE
--     que muda busca/data/uf/vigente apaga a linha antiga e insere a nova
--     (troca de partição incluída), DELETE apaga. AFTER porque `busca` é
--     coluna gerada e só existe depois do BEFORE;
--   * leitura: `authenticated` lê (RLS ligado, política só de SELECT — o mesmo
--     dado público de compras que a 0042 já abre na larga); NINGUÉM escreve
--     direto: só a função do gatilho, SECURITY DEFINER.
--   * a busca AINDA NÃO usa a enxuta: isso é a 0057, que só passa com a
--     enxuta completa (contagem igual à larga).
--
-- POR QUE UM SCHEMA PRÓPRIO
--   A enxuta é maquinaria da busca, não superfície de API. Fora de `public`
--   ela não vira rota `/rest/v1/…`; quem a lê é a `precos_pncp_buscar`
--   (SECURITY INVOKER) por dentro do SQL.
--
-- PREENCHIMENTO EM PRODUÇÃO (fora da migração: 957 mil linhas não cabem nos
--   2 min de `statement_timeout` da aplicação de migração), por ano, quantas
--   vezes precisar — é idempotente:
--     set statement_timeout = '10min';
--     insert into precos_interno.busca (id_externo, dia, data_resultado, uf, vigente, busca)
--     select id_externo, coalesce(data_resultado, date '2000-01-01'), data_resultado,
--            uf, vigente, coalesce(busca, ''::tsvector)
--       from public.precos_pncp_resultados
--      where coalesce(data_resultado, date '2000-01-01') >= date 'AAAA-01-01'
--        and coalesce(data_resultado, date '2000-01-01') <  date 'AAAA+1-01-01'
--     on conflict (id_externo, dia) do nothing;
--
-- ROLLBACK
--   drop trigger precos_pncp_resultados_busca_ins on public.precos_pncp_resultados;
--   drop trigger precos_pncp_resultados_busca_upd on public.precos_pncp_resultados;
--   drop trigger precos_pncp_resultados_busca_del on public.precos_pncp_resultados;
--   drop schema precos_interno cascade;   -- só a enxuta; a larga fica intacta
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a largura da tabela larga (o `bruto` repete por item os dados da
--     contratação): é o DISCO, decisão de custo, ver docs/precos-escala;
--   * partições depois de 2028 caem em `busca_depois` (funciona; só não poda
--     por ano): criar as de 2029+ antes de 2029;
--   * a frequência das palavras continua lida da larga (`pg_stats` da 0054):
--     mesma distribuição.

create schema if not exists precos_interno;
revoke all on schema precos_interno from public, anon;
grant usage on schema precos_interno to authenticated, service_role;

create table if not exists precos_interno.busca (
  id_externo text not null,
  dia date not null,
  data_resultado date,
  uf character(2),
  vigente boolean not null,
  busca tsvector not null,
  primary key (id_externo, dia)
) partition by range (dia);

create table if not exists precos_interno.busca_antes partition of precos_interno.busca
  for values from (minvalue) to ('2023-01-01');
create table if not exists precos_interno.busca_2023 partition of precos_interno.busca
  for values from ('2023-01-01') to ('2024-01-01');
create table if not exists precos_interno.busca_2024 partition of precos_interno.busca
  for values from ('2024-01-01') to ('2025-01-01');
create table if not exists precos_interno.busca_2025 partition of precos_interno.busca
  for values from ('2025-01-01') to ('2026-01-01');
create table if not exists precos_interno.busca_2026 partition of precos_interno.busca
  for values from ('2026-01-01') to ('2027-01-01');
create table if not exists precos_interno.busca_2027 partition of precos_interno.busca
  for values from ('2027-01-01') to ('2028-01-01');
create table if not exists precos_interno.busca_2028 partition of precos_interno.busca
  for values from ('2028-01-01') to ('2029-01-01');
create table if not exists precos_interno.busca_depois partition of precos_interno.busca
  for values from ('2029-01-01') to (maxvalue);

create index if not exists busca_gin on precos_interno.busca using gin (busca);

comment on table precos_interno.busca is
  'Busca enxuta do índice do PNCP (0056): só o que a busca lê; mantida por gatilho a partir '
  'de public.precos_pncp_resultados. Particionada por ano de resultado.';

-- leitura: o mesmo dado público que a 0042 abre na larga; escrita: ninguém
alter table precos_interno.busca enable row level security;
revoke all on precos_interno.busca from public, anon, authenticated, service_role;
grant select on precos_interno.busca to authenticated, service_role;
-- partição é tabela própria: o default ACL do schema pode alcançá-la; ninguém
-- a lê nem escreve direto (a leitura passa pela mãe, com RLS)
do $$
declare parte record;
begin
  for parte in select i.inhrelid::regclass::text as nome from pg_inherits i
                where i.inhparent = 'precos_interno.busca'::regclass loop
    execute format('revoke all on %s from public, anon, authenticated, service_role', parte.nome);
  end loop;
end
$$;
drop policy if exists "precos_interno_busca_leitura" on precos_interno.busca;
create policy "precos_interno_busca_leitura" on precos_interno.busca
  for select to authenticated using (true);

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
    insert into precos_interno.busca (id_externo, dia, data_resultado, uf, vigente, busca)
    values (new.id_externo, coalesce(new.data_resultado, date '2000-01-01'),
            new.data_resultado, new.uf, new.vigente, coalesce(new.busca, ''::tsvector))
    on conflict (id_externo, dia) do update
      set data_resultado = excluded.data_resultado, uf = excluded.uf,
          vigente = excluded.vigente, busca = excluded.busca;
  end if;
  return null;
end
$$;

revoke all on function precos_interno.sincronizar_busca() from public, anon, authenticated, service_role;

drop trigger if exists precos_pncp_resultados_busca_ins on public.precos_pncp_resultados;
create trigger precos_pncp_resultados_busca_ins
  after insert on public.precos_pncp_resultados
  for each row execute function precos_interno.sincronizar_busca();

drop trigger if exists precos_pncp_resultados_busca_upd on public.precos_pncp_resultados;
create trigger precos_pncp_resultados_busca_upd
  after update on public.precos_pncp_resultados
  for each row
  when (old.busca is distinct from new.busca
        or old.data_resultado is distinct from new.data_resultado
        or old.uf is distinct from new.uf
        or old.vigente is distinct from new.vigente
        or old.id_externo is distinct from new.id_externo)
  execute function precos_interno.sincronizar_busca();

drop trigger if exists precos_pncp_resultados_busca_del on public.precos_pncp_resultados;
create trigger precos_pncp_resultados_busca_del
  after delete on public.precos_pncp_resultados
  for each row execute function precos_interno.sincronizar_busca();

do $$
declare
  faltou text := '';
  sinc constant regprocedure := 'precos_interno.sincronizar_busca()'::regprocedure;
  v_conf text[];
  parte record;
begin
  -- leitura sim, escrita de ninguém (nem do servidor): só o gatilho
  if has_table_privilege('anon', 'precos_interno.busca', 'select')
     or has_schema_privilege('anon', 'precos_interno', 'usage') then
    faltou := faltou || ' anon_alcanca';
  end if;
  if not has_table_privilege('authenticated', 'precos_interno.busca', 'select') then
    faltou := faltou || ' authenticated_sem_leitura';
  end if;
  if has_table_privilege('authenticated', 'precos_interno.busca', 'insert')
     or has_table_privilege('authenticated', 'precos_interno.busca', 'update')
     or has_table_privilege('authenticated', 'precos_interno.busca', 'delete')
     or has_table_privilege('authenticated', 'precos_interno.busca', 'truncate')
     or has_table_privilege('service_role', 'precos_interno.busca', 'insert')
     or has_table_privilege('service_role', 'precos_interno.busca', 'update')
     or has_table_privilege('service_role', 'precos_interno.busca', 'delete')
     or has_table_privilege('service_role', 'precos_interno.busca', 'truncate') then
    faltou := faltou || ' alguem_escreve_direto';
  end if;
  -- cada partição: RLS herdado não existe — a leitura passa pela mãe, mas
  -- ninguém pode ler/escrever a partição direto
  for parte in select c.oid::regclass::text as nome from pg_inherits i
                 join pg_class c on c.oid = i.inhrelid
                where i.inhparent = 'precos_interno.busca'::regclass loop
    if has_table_privilege('authenticated', parte.nome, 'select')
       or has_table_privilege('anon', parte.nome, 'select')
       or has_table_privilege('authenticated', parte.nome, 'insert') then
      faltou := faltou || ' particao_aberta:' || parte.nome;
    end if;
  end loop;
  if (select count(*) from pg_inherits where inhparent = 'precos_interno.busca'::regclass) < 8 then
    faltou := faltou || ' particoes_faltando';
  end if;
  if not (select relrowsecurity from pg_class where oid = 'precos_interno.busca'::regclass) then
    faltou := faltou || ' sem_rls';
  end if;
  if exists (select 1 from pg_policies where schemaname = 'precos_interno'
              and (cmd <> 'SELECT' or roles <> '{authenticated}')) then
    faltou := faltou || ' politica_fora_do_previsto';
  end if;
  select proconfig into v_conf from pg_proc where oid = sinc;
  if not (select prosecdef from pg_proc where oid = sinc)
     or v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' gatilho_sem_definer_ou_search_path';
  end if;
  if has_function_privilege('authenticated', sinc, 'execute')
     or has_function_privilege('anon', sinc, 'execute') then
    faltou := faltou || ' gatilho_executavel_por_usuario';
  end if;
  if (select count(*) from pg_trigger
       where tgrelid = 'public.precos_pncp_resultados'::regclass
         and tgfoid = sinc and not tgisinternal) <> 3 then
    faltou := faltou || ' gatilhos_faltando';
  end if;
  if faltou <> '' then
    raise exception 'A 0056 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
