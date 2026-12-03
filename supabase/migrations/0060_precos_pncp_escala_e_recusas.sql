-- ## 0060 — Importador: até 32 executores, ritmo do Compras.gov no controle e recusas rastreáveis
-- ## ESTADO: APLICADA em produção em 03/12/2026 18:01 UTC como
-- ##   `m0060_precos_pncp_escala_e_recusas` (conferência passou; a v5 no ar não
-- ##   usa a coluna nem a tabela novas, a rampa a 12 começou na mesma hora).
-- ## ENSAIO: CI (`tests/test_migracao_0060.py`, PostgreSQL).
--
-- O ACHADO (03/12/2026, produção, v5 no ar)
--   * A v5 abre até 32 executores, mas `precos_pncp_controle.concorrencia`
--     recusava acima de 8 (0058): a rampa 12 → 16 → 24 → 32 parava no banco.
--   * O ritmo do Compras.gov (`--req-por-s-lote`) só mudava recriando o
--     contêiner; o do PNCP já mudava pelo controle. A divisão de orçamento
--     entre as duas fontes precisa ser ajustada em produção, medindo.
--   * A recusa da validação existia só como CONTAGEM por motivo nos totais
--     da tarefa (~860 por dia do Compras.gov, 93% item ainda não
--     homologado): ninguém conseguia dizer QUAL registro foi recusado e por
--     quê.
--
-- O QUE FAZ
--   * `concorrencia` aceita 1–32 (nulo = o do processo). As proteções do
--     regulador (disco, conexões, latência, cotação viva, 429, CPU do VPS)
--     continuam cortando para 1 ou 0, acima de qualquer teto daqui.
--   * `req_por_s_lote` (0,1–10; nulo = o do processo): o ritmo do
--     Compras.gov, lido a cada passo, sem reiniciar.
--   * `precos_pncp_recusas`: uma linha por registro recusado, por motivo —
--     a chave do registro na fonte, a contratação, o item, o motivo estável,
--     um detalhe curto, a tarefa e a versão que recusou, a primeira e a
--     última vez. A chave única (fonte, registro, motivo) deduplica a
--     releitura do mesmo dia. Sem `bruto`: ~250 bytes por linha com índices.
--     Só `service_role` escreve e lê; usuário não alcança.
--
-- ROLLBACK
--   `update precos_pncp_controle set concorrencia = least(concorrencia, 8)`,
--   recriar a restrição 1–8 da 0058, `alter table precos_pncp_controle drop
--   column req_por_s_lote` e `drop table precos_pncp_recusas` (só diagnóstico:
--   nenhum preço mora nela).
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a recusa que depois se resolve (item homologado mais tarde) continua
--     registrada com a sua última data; o preço gravado está no índice.
--   * nada de privilégio do controle muda: `service_role` continua só com
--     SELECT/UPDATE nele.

alter table public.precos_pncp_controle
  drop constraint if exists precos_pncp_controle_concorrencia_check;
alter table public.precos_pncp_controle
  add constraint precos_pncp_controle_concorrencia_check
    check (concorrencia is null or concorrencia between 1 and 32);

alter table public.precos_pncp_controle
  add column if not exists req_por_s_lote numeric(5, 2)
    check (req_por_s_lote is null or (req_por_s_lote >= 0.1 and req_por_s_lote <= 10));

comment on column public.precos_pncp_controle.concorrencia is
  'Executores por pista que podem trabalhar (1–32); nulo = o do processo (0058, 0060).';
comment on column public.precos_pncp_controle.req_por_s_lote is
  'Requisições por segundo do Compras.gov (0,1–10); nulo = o do processo (0060).';

create table if not exists public.precos_pncp_recusas (
  id bigint generated always as identity primary key,
  fonte text not null check (fonte in ('comprasgov_lote', 'pncp_contratacao')),
  registro text not null check (length(registro) between 1 and 120),
  numero_controle text not null default '' check (length(numero_controle) <= 80),
  numero_item integer,
  motivo text not null check (length(motivo) between 1 and 80),
  detalhe text not null default '' check (length(detalhe) <= 300),
  tarefa_id bigint,
  versao_coletor text not null default '' check (length(versao_coletor) <= 60),
  primeira_em timestamptz not null default now(),
  ultima_em timestamptz not null default now(),
  constraint precos_pncp_recusas_unica unique (fonte, registro, motivo)
);

create index if not exists precos_pncp_recusas_motivo
  on public.precos_pncp_recusas (fonte, motivo, ultima_em desc);
create index if not exists precos_pncp_recusas_contratacao
  on public.precos_pncp_recusas (numero_controle);

comment on table public.precos_pncp_recusas is
  'Cada registro recusado pela validação do importador, com motivo e origem (0060).';

alter table public.precos_pncp_recusas enable row level security;
revoke all on public.precos_pncp_recusas from anon, authenticated, public;
grant select, insert, update on public.precos_pncp_recusas to service_role;
revoke delete, truncate, references, trigger on public.precos_pncp_recusas from service_role;
do $$
begin
  if current_setting('server_version_num')::int >= 170000 then
    execute 'revoke maintain on public.precos_pncp_recusas from service_role';
  end if;
end
$$;

do $$
declare faltou text := '';
begin
  if not exists (select 1 from information_schema.columns where table_schema = 'public'
                  and table_name = 'precos_pncp_controle' and column_name = 'req_por_s_lote') then
    faltou := faltou || ' sem_req_por_s_lote';
  end if;
  if not exists (select 1 from pg_constraint
                  where conname = 'precos_pncp_controle_concorrencia_check'
                    and pg_get_constraintdef(oid) like '%32%') then
    faltou := faltou || ' concorrencia_sem_32';
  end if;
  if not (select relrowsecurity from pg_class where oid = 'public.precos_pncp_recusas'::regclass) then
    faltou := faltou || ' recusas_sem_rls';
  end if;
  if has_table_privilege('anon', 'public.precos_pncp_recusas', 'select')
     or has_table_privilege('authenticated', 'public.precos_pncp_recusas', 'select')
     or has_table_privilege('authenticated', 'public.precos_pncp_recusas', 'insert')
     or has_table_privilege('anon', 'public.precos_pncp_controle', 'select')
     or has_table_privilege('authenticated', 'public.precos_pncp_controle', 'select')
     or has_any_column_privilege('authenticated', 'public.precos_pncp_controle', 'update') then
    faltou := faltou || ' usuario_alcanca';
  end if;
  if has_table_privilege('service_role', 'public.precos_pncp_controle', 'insert')
     or has_table_privilege('service_role', 'public.precos_pncp_controle', 'delete')
     or has_table_privilege('service_role', 'public.precos_pncp_recusas', 'delete')
     or has_table_privilege('service_role', 'public.precos_pncp_recusas', 'truncate') then
    faltou := faltou || ' service_role_alem_do_previsto';
  end if;
  if not has_table_privilege('service_role', 'public.precos_pncp_recusas', 'insert') then
    faltou := faltou || ' service_role_sem_insert';
  end if;
  if faltou <> '' then
    raise exception 'A 0060 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
