-- ## 0055 — Saúde do banco para o regulador do importador do PNCP
-- ## ESTADO: APLICADA em produção em 29/11/2026 como
-- ##   `m0055_precos_pncp_saude_do_banco`. Medido como `service_role`: 6 conexões
-- ##   de 60, 3,28 GB, 0 consultas longas, 0 bloqueios.
-- ## ENSAIO: CI (`tests/test_migracao_0055.py`, PostgreSQL).
--
-- O ACHADO (29/11/2026)
--   O importador nacional e a busca da cotação dividem o MESMO banco (1 GB de
--   RAM, 60 conexões, plano Pro com 8 GB de disco incluídos). A pausa de 24/11
--   foi essa disputa, e o disco é a próxima: no Pro o disco cresce sozinho
--   além dos 8 GB e é COBRADO. Em 29/11 o banco tinha 3,1 GB; na largura
--   atual da linha (~2 KB com índice) uns 2 milhões de linhas a mais estouram
--   o incluído. O regulador precisa ver isso antes de gravar, não depois da
--   fatura.
--
-- O QUE FAZ
--   `precos_pncp_saude()` devolve um JSON com: conexões em uso e o máximo,
--   tamanho do banco em bytes, consultas ativas há mais de 30 s e sessões
--   esperando bloqueio. SECURITY DEFINER porque `pg_stat_activity` só mostra
--   o estado das sessões dos outros papéis a quem é `pg_read_all_stats`.
--
-- POR QUE O DEFINER NÃO ABRE NADA
--   * devolve só CONTAGENS e um tamanho: nenhum texto de consulta, usuário,
--     endereço ou nome de aplicação;
--   * sem argumento; `search_path = ''`;
--   * EXECUTE só para `service_role` (o importador). Nem `authenticated`, nem
--     `anon`, nem `public`.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * CPU e memória da instância do banco não são visíveis por SQL; o
--     regulador usa a LATÊNCIA medida de uma ida ao banco como sinal delas;
--   * o tamanho do banco não inclui WAL nem o que o Supabase reserva; por
--     isso o regulador pausa com folga (85% do limite configurado).

create or replace function public.precos_pncp_saude()
returns jsonb
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.jsonb_build_object(
    'conexoes', (select count(*) from pg_catalog.pg_stat_activity
                  where backend_type = 'client backend'),
    'max_conexoes', pg_catalog.current_setting('max_connections')::integer,
    'banco_bytes', pg_catalog.pg_database_size(pg_catalog.current_database()),
    'consultas_longas', (select count(*) from pg_catalog.pg_stat_activity
                          where backend_type = 'client backend' and state = 'active'
                            and pid <> pg_catalog.pg_backend_pid()
                            and pg_catalog.now() - query_start > interval '30 seconds'),
    'esperando_bloqueio', (select count(*) from pg_catalog.pg_stat_activity
                            where wait_event_type = 'Lock'))
$$;

comment on function public.precos_pncp_saude() is
  'Contagens de conexões/consultas longas/bloqueios e tamanho do banco, para o regulador '
  'do importador do PNCP (0055). Só service_role.';

revoke all on function public.precos_pncp_saude() from public, anon, authenticated;
grant execute on function public.precos_pncp_saude() to service_role;

notify pgrst, 'reload schema';

do $$
declare
  faltou text := '';
  f constant regprocedure := 'public.precos_pncp_saude()'::regprocedure;
  v_conf text[];
begin
  select proconfig into v_conf from pg_proc where oid = f;
  if not (select prosecdef from pg_proc where oid = f) then
    faltou := faltou || ' nao_definer';
  end if;
  if v_conf is null or not ('search_path=""' = any (v_conf)) then
    faltou := faltou || ' search_path_aberto';
  end if;
  if (select pronargs from pg_proc where oid = f) <> 0 then
    faltou := faltou || ' com_argumento';
  end if;
  if has_function_privilege('anon', f, 'execute')
     or has_function_privilege('authenticated', f, 'execute') then
    faltou := faltou || ' usuario_executa';
  end if;
  if not has_function_privilege('service_role', f, 'execute') then
    faltou := faltou || ' service_role_sem_execute';
  end if;
  if faltou <> '' then
    raise exception 'A 0055 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
