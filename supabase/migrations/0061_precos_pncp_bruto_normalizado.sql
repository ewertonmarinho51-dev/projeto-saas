-- ## 0061 — Cabeçalho da contratação uma vez só: `bruto` normalizado, sem perda
-- ## ESTADO: APLICADA em produção em 03/12/2026 23:25 UTC (MCP apply_migration), conferência passou; chave bruto_normalizado DESLIGADA; importação seguiu gravando.
-- ## ENSAIO: CI (`tests/test_migracao_0061.py`, PostgreSQL).
--
-- O ACHADO (03/12/2026, produção)
--   `precos_pncp_resultados`: 1,76 milhão de linhas, 4,84 GB — 2,13 GB são o
--   TOAST do `bruto`. Numa amostra de 3.000 linhas, o `bruto` armazenado tem
--   1.462 bytes e a parte `contratacao` (o cabeçalho da compra, ~760 bytes)
--   se repete em CADA item da mesma contratação.
--
-- O QUE FAZ (aditiva; nenhuma linha muda enquanto a flag estiver desligada)
--   * `precos_cabecalhos_pncp` (fora do padrão `precos_pncp_%` de propósito: a
--     conferência da 0042 exige UMA política nas tabelas desse padrão): o cabeçalho, endereçado pelo sha-256 do seu
--     texto jsonb — imutável (sem UPDATE nem DELETE para ninguém). Se a fonte
--     mudar o cabeçalho, nasce outra linha; a antiga continua lá.
--   * `precos_pncp_resultados.cabecalho_hash` (nula, sem reescrever a
--     tabela) com FK `not valid` para os cabeçalhos — sem varredura.
--   * `precos_pncp_controle.bruto_normalizado` (falso): a chave.
--   * gatilho BEFORE INSERT/UPDATE: com a chave ligada e `bruto` trazendo
--     `contratacao`, guarda o cabeçalho, grava `bruto` SEM ele e o hash na
--     coluna — e CONFERE na mesma hora que `cabeçalho ‖ resto` é idêntico
--     (jsonb) ao `bruto` recebido; se não for, aborta a gravação. O
--     `hash_linha` não muda (é calculado pelo importador sobre o `bruto`
--     inteiro, antes de chegar aqui).
--   * `precos_pncp_bruto_completo(bruto, hash)`: o `bruto` de sempre,
--     recomposto. `precos_pncp_buscar` devolve as linhas com ele — o contrato
--     da busca (e da cotação, que lê por ela) não muda.
--   * `precos_pncp_normalizar_lote(depois_de, limite)`: as linhas antigas, em
--     lotes pela chave primária (≤ 2.000), sem varrer a tabela; compara cada
--     linha recomposta com a original antes de confirmar e devolve o último
--     id, quantas leu, normalizou e quantas divergiram (se alguma divergir, o
--     lote inteiro é desfeito com erro).
--
-- ROLLBACK
--   Ligar a chave nunca perde dado: o original é recomponível. Para voltar ao
--   formato largo: `update precos_pncp_controle set bruto_normalizado = false`;
--   `update precos_pncp_resultados set bruto = precos_pncp_bruto_completo(bruto,
--   cabecalho_hash), cabecalho_hash = null where cabecalho_hash is not null`
--   (em lotes); depois `drop trigger`, `drop function` e reaplicar o corpo da
--   0057 em `precos_pncp_buscar`.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * o disco não encolhe: o espaço liberado do TOAST é reaproveitado pelas
--     linhas novas; devolver ao sistema exigiria VACUUM FULL (bloqueia);
--   * cada lote reescreve a versão da linha (MVCC): o autovacuum precisa
--     acompanhar — o script de lotes mede o banco e para se ele crescer.

-- nenhum DDL espera mais de 10 s por lock: a tabela do controle é lida a
-- cada reserva e a de resultados recebe o importador sem parar
set lock_timeout = '10s';

alter table public.precos_pncp_controle
  add column if not exists bruto_normalizado boolean not null default false;
comment on column public.precos_pncp_controle.bruto_normalizado is
  'Liga a normalização do bruto (cabeçalho da contratação uma vez só) (0061).';

create table if not exists public.precos_cabecalhos_pncp (
  hash text primary key check (hash ~ '^[0-9a-f]{64}$'),
  numero_controle text not null default '' check (length(numero_controle) <= 80),
  cabecalho jsonb not null check (jsonb_typeof(cabecalho) = 'object'),
  primeira_em timestamptz not null default now()
);
create index if not exists precos_cabecalhos_pncp_contratacao
  on public.precos_cabecalhos_pncp (numero_controle);
comment on table public.precos_cabecalhos_pncp is
  'Cabeçalho de contratação do bruto, endereçado pelo sha-256; imutável (0061).';

alter table public.precos_cabecalhos_pncp enable row level security;
revoke all on public.precos_cabecalhos_pncp from anon, authenticated, public;
grant select, insert on public.precos_cabecalhos_pncp to service_role;
revoke update, delete, truncate, references, trigger on public.precos_cabecalhos_pncp
  from service_role;
-- dado público, como a linha de resultado: quem busca precisa recompor
grant select on public.precos_cabecalhos_pncp to authenticated;
drop policy if exists "precos_cabecalhos_pncp_leitura" on public.precos_cabecalhos_pncp;
create policy "precos_cabecalhos_pncp_leitura" on public.precos_cabecalhos_pncp
  for select to authenticated using (true);
drop policy if exists "precos_cabecalhos_pncp_servidor" on public.precos_cabecalhos_pncp;
create policy "precos_cabecalhos_pncp_servidor" on public.precos_cabecalhos_pncp
  for all to service_role using (true) with check (true);
do $$
begin
  if current_setting('server_version_num')::int >= 170000 then
    execute 'revoke maintain on public.precos_cabecalhos_pncp from service_role';
  end if;
end
$$;

-- coluna nula: sem reescrever a tabela; FK sem varredura (`not valid`)
alter table public.precos_pncp_resultados
  add column if not exists cabecalho_hash text;
do $$
begin
  if not exists (select 1 from pg_constraint
                  where conname = 'precos_pncp_resultados_cabecalho_fk') then
    alter table public.precos_pncp_resultados
      add constraint precos_pncp_resultados_cabecalho_fk
      foreign key (cabecalho_hash) references public.precos_cabecalhos_pncp (hash)
      not valid;
  end if;
end
$$;

create or replace function public.precos_pncp_bruto_completo(p_bruto jsonb, p_hash text)
returns jsonb
language sql
stable
security invoker
set search_path = ''
as $$
  select case
    when p_hash is null or p_bruto is null or p_bruto ? 'contratacao' then p_bruto
    else pg_catalog.jsonb_build_object(
           'contratacao',
           (select c.cabecalho from public.precos_cabecalhos_pncp c where c.hash = p_hash))
         operator(pg_catalog.||) p_bruto
  end
$$;
revoke all on function public.precos_pncp_bruto_completo(jsonb, text) from public, anon;
grant execute on function public.precos_pncp_bruto_completo(jsonb, text)
  to authenticated, service_role;

create or replace function public.precos_pncp_hash_do_cabecalho(p_cabecalho jsonb)
returns text
language sql
immutable
security invoker
set search_path = ''
as $$
  select pg_catalog.encode(
    pg_catalog.sha256(pg_catalog.convert_to(p_cabecalho::text, 'UTF8')), 'hex')
$$;
revoke all on function public.precos_pncp_hash_do_cabecalho(jsonb) from public, anon, authenticated;
grant execute on function public.precos_pncp_hash_do_cabecalho(jsonb) to service_role;

create or replace function public.precos_pncp_normalizar_bruto()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_cab jsonb;
  v_hash text;
  v_resto jsonb;
begin
  if new.bruto is null or not coalesce((select p.bruto_normalizado
                                          from public.precos_pncp_controle p
                                         where p.id = 1), false) then
    return new;
  end if;
  -- trava: uma linha ainda larga não pode virar `bruto` sem cabeçalho e sem
  -- hash — seria o cabeçalho perdido. Só acontece se o `excluded` de um
  -- upsert chegar já despido (corrida entre dois INSERT da mesma chave).
  if tg_op = 'UPDATE' and old.bruto ? 'contratacao' and not (new.bruto ? 'contratacao')
     and new.cabecalho_hash is null then
    raise exception 'normalização do bruto perderia o cabeçalho de %', new.id_externo;
  end if;
  if not (new.bruto ? 'contratacao')
     or pg_catalog.jsonb_typeof(new.bruto -> 'contratacao') <> 'object' then
    return new;
  end if;
  -- upsert (PostgREST: `on conflict do update set bruto = excluded.bruto`):
  -- `excluded` é a linha DEPOIS deste gatilho, e o SET não leva o hash. Se a
  -- chave já existe, o INSERT deixa o `bruto` inteiro e o gatilho de UPDATE
  -- separa — com o hash novo.
  if tg_op = 'INSERT' and exists (select 1 from public.precos_pncp_resultados x
                                   where x.id_externo = new.id_externo) then
    return new;
  end if;
  v_cab := new.bruto -> 'contratacao';
  v_hash := public.precos_pncp_hash_do_cabecalho(v_cab);
  v_resto := new.bruto operator(pg_catalog.-) 'contratacao';
  -- prova na hora: recompor dá exatamente o que chegou, ou nada é gravado
  if (pg_catalog.jsonb_build_object('contratacao', v_cab) operator(pg_catalog.||) v_resto)
       operator(pg_catalog.<>) new.bruto then
    raise exception 'normalização do bruto divergiu em %', new.id_externo;
  end if;
  insert into public.precos_cabecalhos_pncp (hash, numero_controle, cabecalho)
  values (v_hash, coalesce(new.numero_controle, ''), v_cab)
  on conflict (hash) do nothing;
  new.bruto := v_resto;
  new.cabecalho_hash := v_hash;
  return new;
end
$$;
revoke all on function public.precos_pncp_normalizar_bruto() from public, anon, authenticated;

do $$
begin
  if not exists (select 1 from pg_trigger where tgname = 'precos_pncp_resultados_normalizar'
                  and tgrelid = 'public.precos_pncp_resultados'::regclass) then
    create trigger precos_pncp_resultados_normalizar
      before insert or update of bruto on public.precos_pncp_resultados
      for each row execute function public.precos_pncp_normalizar_bruto();
  end if;
end
$$;
reset lock_timeout;

create or replace function public.precos_pncp_normalizar_lote(p_depois_de text, p_limite integer)
returns table (ultimo text, lidas integer, normalizadas integer, divergentes integer)
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  v_ultimo text;
  v_lidas integer;
  v_normalizadas integer;
  v_divergentes integer;
  v_originais jsonb;
begin
  if not coalesce((select p.bruto_normalizado from public.precos_pncp_controle p
                    where p.id = 1), false) then
    raise exception 'bruto_normalizado desligado no controle';
  end if;
  -- o lote e os originais, pela chave primária (sem varrer a tabela)
  select pg_catalog.max(x.id_externo), pg_catalog.count(*)::integer,
         coalesce(pg_catalog.jsonb_object_agg(x.id_externo, x.bruto), '{}'::jsonb)
    into v_ultimo, v_lidas, v_originais
    from (select r.id_externo, r.bruto
            from public.precos_pncp_resultados r
           where r.id_externo > coalesce(p_depois_de, '')
           order by r.id_externo
           limit greatest(1, least(coalesce(p_limite, 1000), 2000))) x;

  -- o gatilho faz a separação (e a primeira conferência) linha a linha
  update public.precos_pncp_resultados r
     set bruto = r.bruto
   where r.id_externo in (select pg_catalog.jsonb_object_keys(v_originais))
     and r.cabecalho_hash is null
     and r.bruto ? 'contratacao';
  get diagnostics v_normalizadas = row_count;

  -- segunda conferência, sobre o que ficou gravado (comando seguinte: vê o
  -- que o anterior gravou, inclusive os cabeçalhos)
  select pg_catalog.count(*)::integer into v_divergentes
    from public.precos_pncp_resultados r
   where r.id_externo in (select pg_catalog.jsonb_object_keys(v_originais))
     and (v_originais -> r.id_externo) ? 'contratacao'   -- já normalizada antes: fora
     and public.precos_pncp_bruto_completo(r.bruto, r.cabecalho_hash)
         operator(pg_catalog.<>) (v_originais -> r.id_externo);
  if v_divergentes > 0 then
    raise exception 'lote desfeito: % linha(s) não recompõem o original', v_divergentes;
  end if;
  return query select v_ultimo, v_lidas, v_normalizadas, v_divergentes;
end
$$;
revoke all on function public.precos_pncp_normalizar_lote(text, integer) from public, anon, authenticated;
grant execute on function public.precos_pncp_normalizar_lote(text, integer) to service_role;

-- a busca devolve o bruto recomposto: o contrato não muda para quem lê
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
     select (pg_catalog.jsonb_populate_record(r, pg_catalog.jsonb_build_object(
               ''bruto'', public.precos_pncp_bruto_completo(r.bruto, r.cabecalho_hash)))).*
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
declare faltou text := '';
begin
  if not exists (select 1 from information_schema.columns where table_schema = 'public'
                  and table_name = 'precos_pncp_resultados' and column_name = 'cabecalho_hash') then
    faltou := faltou || ' sem_cabecalho_hash';
  end if;
  if not exists (select 1 from information_schema.columns where table_schema = 'public'
                  and table_name = 'precos_pncp_controle' and column_name = 'bruto_normalizado') then
    faltou := faltou || ' sem_chave';
  end if;
  if (select p.bruto_normalizado from public.precos_pncp_controle p where p.id = 1) then
    faltou := faltou || ' chave_ligada_na_aplicacao';
  end if;
  if not (select relrowsecurity from pg_class where oid = 'public.precos_cabecalhos_pncp'::regclass) then
    faltou := faltou || ' cabecalhos_sem_rls';
  end if;
  if has_table_privilege('anon', 'public.precos_cabecalhos_pncp',
                         'select,insert,update,delete,truncate,references,trigger')
     or has_table_privilege('authenticated', 'public.precos_cabecalhos_pncp',
                            'insert,update,delete,truncate,references,trigger')
     or has_table_privilege('service_role', 'public.precos_cabecalhos_pncp',
                            'update,delete,truncate,references,trigger')
     or not has_table_privilege('authenticated', 'public.precos_cabecalhos_pncp', 'select')
     or not has_table_privilege('service_role', 'public.precos_cabecalhos_pncp', 'select,insert')
     or has_function_privilege('anon', 'public.precos_pncp_buscar(text[], text, date, date, integer)',
          'execute')
     or not has_function_privilege('authenticated',
          'public.precos_pncp_buscar(text[], text, date, date, integer)', 'execute')
     or has_function_privilege('authenticated',
          'public.precos_pncp_normalizar_lote(text, integer)', 'execute')
     or has_function_privilege('anon',
          'public.precos_pncp_bruto_completo(jsonb, text)', 'execute') then
    faltou := faltou || ' privilegio_alem_do_previsto';
  end if;
  if not exists (select 1 from pg_trigger where tgname = 'precos_pncp_resultados_normalizar'
                  and tgrelid = 'public.precos_pncp_resultados'::regclass
                  and tgenabled = 'O') then
    faltou := faltou || ' sem_gatilho';
  end if;
  if not exists (select 1 from pg_constraint
                  where conname = 'precos_pncp_resultados_cabecalho_fk') then
    faltou := faltou || ' sem_fk';
  end if;
  -- ida e volta: um bruto qualquer, separado e recomposto, é o mesmo
  if public.precos_pncp_bruto_completo(
       '{"item": {"n": 1}, "resultado": {"v": 1.50}}'::jsonb, null)
     <> '{"item": {"n": 1}, "resultado": {"v": 1.50}}'::jsonb then
    faltou := faltou || ' recomposicao_sem_hash_mudou';
  end if;
  if faltou <> '' then
    raise exception 'A 0061 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
