-- ## 0058 — Concorrência do importador do PNCP ajustável pelo controle, sem reiniciar
-- ## ESTADO: aplicável. NÃO aplicada em produção (registrar aqui data e nome
-- ##   `m0058_precos_pncp_controle_concorrencia` quando for).
-- ## ENSAIO: CI (`tests/test_migracao_0058.py`, PostgreSQL).
--
-- O ACHADO (29/11/2026, produção, importador religado)
--   O limite de requisições não era o freio: com `req_por_s` = 2 a descoberta
--   fez 0,35 req/s — cada listagem do PNCP é lenta e só metade dos
--   executores trabalhava. A alavanca é o PARALELISMO, e ele só mudava
--   recriando o contêiner. A rampa pedida (degrau a degrau, medindo o
--   gargalo de cada um) não pode custar uma interrupção por degrau.
--
-- O QUE FAZ
--   * `precos_pncp_controle.concorrencia` (1–8, nulo = o do processo): quantos
--     executores por pista podem trabalhar. O processo sobe com o máximo de
--     threads; o regulador lê este teto a cada minuto.
--   * `req_por_s` passa a aceitar até 50 (era 20): o teto da rampa é medido,
--     não presumido; o limitador por host continua respeitando 429/Retry-After.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * nada de privilégio muda: `service_role` continua só com SELECT/UPDATE
--     no controle; ninguém mais o alcança.

alter table public.precos_pncp_controle
  add column if not exists concorrencia smallint
    check (concorrencia is null or concorrencia between 1 and 8);

alter table public.precos_pncp_controle
  drop constraint if exists precos_pncp_controle_req_por_s_check;
alter table public.precos_pncp_controle
  add constraint precos_pncp_controle_req_por_s_check check (req_por_s > 0 and req_por_s <= 50);

comment on column public.precos_pncp_controle.concorrencia is
  'Executores por pista que podem trabalhar (1–8); nulo = o do processo (0058).';

do $$
declare faltou text := '';
begin
  if not exists (select 1 from information_schema.columns where table_schema = 'public'
                  and table_name = 'precos_pncp_controle' and column_name = 'concorrencia') then
    faltou := faltou || ' sem_coluna';
  end if;
  if has_table_privilege('anon', 'public.precos_pncp_controle', 'select')
     or has_table_privilege('authenticated', 'public.precos_pncp_controle', 'select')
     or has_any_column_privilege('authenticated', 'public.precos_pncp_controle', 'update') then
    faltou := faltou || ' usuario_alcanca';
  end if;
  if has_table_privilege('service_role', 'public.precos_pncp_controle', 'insert')
     or has_table_privilege('service_role', 'public.precos_pncp_controle', 'delete')
     or has_table_privilege('service_role', 'public.precos_pncp_controle', 'truncate') then
    faltou := faltou || ' service_role_alem_do_previsto';
  end if;
  if faltou <> '' then
    raise exception 'A 0058 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
