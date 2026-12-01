-- ## 0059 — Reserva da fila do importador pelo índice, por fonte (sem varrer a fila inteira)
-- ## ESTADO: aplicável. NÃO aplicada em produção (registrar aqui data e nome
-- ##   `m0059_precos_pncp_reservar_por_fonte` quando for).
-- ## ENSAIO: CI (`tests/test_migracao_0059.py`, PostgreSQL).
--
-- O ACHADO (01/12/2026, produção, depois da queda do banco)
--   `pg_stat_statements`: a `precos_pncp_reservar` era o maior consumidor de
--   disco da instância (1 GB de RAM) — 164 chamadas, 447 ms cada, ~18 mil
--   blocos (~147 MB) lidos por chamada. EXPLAIN: Parallel Seq Scan na fila
--   inteira (150 mil tarefas, 236 MB) + ordenação, para escolher 3. O índice
--   da 0045 começa pela prioridade, sem a fonte: a pista do Compras.gov
--   atravessava as ~105 mil do PNCP antes das suas, e a do PNCP (duas fontes
--   com `= any`) ordenava todas as pendentes. Com 8 executores pedindo
--   trabalho, era isso que saturava o disco.
--
-- O QUE FAZ
--   * índice `(fonte, prioridade, proxima_em, id)` só das tarefas vivas
--     (pendente/parcial/em_execução);
--   * a reserva escolhe as primeiras de CADA fonte pelo índice (LATERAL, com
--     `for update skip locked`) e intercala na mesma ordem da 0045
--     (prioridade, próxima, id). Mesmo contrato, mesma pausa, mesmo lease,
--     mesmos grants (`create or replace` mantém).
--
-- ROLLBACK
--   Reaplicar a função da 0045 e `drop index precos_pncp_tarefas_fila_fonte_idx`.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a largura da linha da fila (o `checkpoint` guarda o cabeçalho da
--     contratação): só deixa de ser lida em cada reserva.

create index if not exists precos_pncp_tarefas_fila_fonte_idx
  on public.precos_pncp_tarefas (fonte, prioridade, proxima_em, id)
  where estado in ('pendente', 'parcial', 'em_execucao');

create or replace function public.precos_pncp_reservar(
  p_dono text, p_fontes text[], p_limite integer, p_lease_s integer)
returns setof public.precos_pncp_tarefas
language sql volatile security invoker set search_path = public
as $$
  with escolhidas as materialized (
    select c.id
      from unnest(coalesce(p_fontes, '{}'::text[])) as u(fonte)
      cross join lateral (
        select f.id, f.prioridade, f.proxima_em
          from public.precos_pncp_tarefas f
         where f.fonte = u.fonte
           and f.estado in ('pendente', 'parcial', 'em_execucao')
           and f.proxima_em <= now()
           and (f.estado in ('pendente', 'parcial') or f.lease_ate < now())
           and not coalesce((select p.pausado from public.precos_pncp_controle p where p.id = 1), false)
         order by f.prioridade, f.proxima_em, f.id
         limit greatest(1, least(coalesce(p_limite, 1), 100))
         for update of f skip locked) c
     order by c.prioridade, c.proxima_em, c.id
     limit greatest(1, least(coalesce(p_limite, 1), 100)))
  update public.precos_pncp_tarefas t
     set estado = 'em_execucao', dono = p_dono, token = gen_random_uuid(),
         lease_ate = now() + make_interval(secs => greatest(30, least(coalesce(p_lease_s, 600), 3600))),
         tentativas = t.tentativas + 1, atualizado_em = now()
    from escolhidas e
   where t.id = e.id
  returning t.*;
$$;

do $$
declare
  faltou text := '';
  f constant regprocedure := 'public.precos_pncp_reservar(text, text[], integer, integer)'::regprocedure;
begin
  if to_regclass('public.precos_pncp_tarefas_fila_fonte_idx') is null then
    faltou := faltou || ' sem_indice';
  end if;
  if (select prosecdef from pg_proc where oid = f) then
    faltou := faltou || ' virou_definer';
  end if;
  if has_function_privilege('anon', f, 'execute')
     or has_function_privilege('authenticated', f, 'execute') then
    faltou := faltou || ' usuario_executa';
  end if;
  if not has_function_privilege('service_role', f, 'execute') then
    faltou := faltou || ' service_role_sem_execute';
  end if;
  if faltou <> '' then
    raise exception 'A 0059 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
