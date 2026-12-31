-- ## 0063 — Fatia fixa da faixa `atualizacao` na pista de contratações do PNCP
-- ## ESTADO: APLICADA em produção em 12/12/2026 17:37 UTC (MCP apply_migration,
-- ##   `m0063_precos_pncp_fatia_da_atualizacao`, versão 20261212173729),
-- ##   conferência passou. Antes: função ausente, 69.362 contratações de
-- ##   atualização vivas fora da banda. Depois: função só de service_role (sem
-- ##   definer), 69.357 vivas na banda, 0 da descoberta/Compras.gov na banda;
-- ##   3 que estavam em execução ficaram fora e foram postas na banda por id às
-- ##   17:45. O MCP cortou aos 60 s, mas a transação confirmou (o UPDATE lê a
-- ##   tabela inteira: ~33 s só a leitura) — conferir antes de repetir.
-- ## ENSAIO: CI (`tests/test_migracao_0063.py`, PostgreSQL).
--
-- O ACHADO (12/12/2026, produção)
--   O PNCP passou a aceitar ~1–2 req/s do nosso IP (log: `rajada_429` a cada
--   ciclo, fator do ritmo oscilando 0,15–0,32 sobre 6 req/s; até 10/12 19h
--   eram ~11 req/s sem 429). Com o orçamento curto, a pista de contratações só
--   executava a faixa `atualizacao` (prioridade 0–58, relida enquanto houver
--   item sem homologação): nas últimas 3 h, 1.797 tarefas, 7.278 chamadas,
--   342 inserções (0,05 por chamada). `recente` (391 mil prontas) e
--   `historico` (1,6 milhão prontas), que rendiam 0,73 inserção por chamada
--   em 10/12, tiveram ZERO execuções: a releitura volta com a mesma
--   prioridade baixa e passa sempre na frente.
--
-- O QUE FAZ
--   * a contratação da faixa `atualizacao` vai para uma BANDA de prioridade
--     (+1.000.000, `BANDA_ATUALIZACAO` em `pncp_integral.py`): a reserva comum
--     (0059, inalterada) entrega antes `urgente`, `recente` e `historico`;
--   * `precos_pncp_reservar_banda(…, p_prioridade_minima)`: a mesma reserva da
--     0059, só a partir de uma prioridade — faixa de índice em
--     `precos_pncp_tarefas_fila_fonte_idx`, sem varrer as outras faixas. O
--     executor usa esta em 1 de cada `FATIA_ATUALIZACAO` (4) reservas: a
--     atualização tem a sua fatia fixa e não come o orçamento inteiro; sem
--     nada na banda, cai na reserva comum (e vice-versa).
--   * move as contratações `atualizacao` que já estão na fila para a banda
--     (~123 mil linhas em 12/12/2026), menos as em execução (13): ficam com a
--     prioridade antiga até a próxima releitura — irrelevante. As concluídas
--     também mudam: a descoberta de alterações (`reagendar`) pode reabri-las.
--     Custo: o UPDATE lê a tabela inteira uma vez (as concluídas não estão
--     em índice com `fonte` na frente) e trava só as linhas que muda; a
--     reserva usa `skip locked` e não espera.
--
-- ORDEM DE IMPLANTAÇÃO (qualquer uma)
--   * migração antes do código: a função nova fica sem uso; a banda faz a
--     atualização esperar as outras faixas até o código novo chegar (sem a
--     fatia) — releitura de resultado tardio atrasa, nada se perde;
--   * código antes da migração: sem a função, o executor usa a reserva comum
--     (registra uma vez no log) e as contratações novas já nascem na banda.
--   * depois de os dois estarem no ar, rodar de novo o UPDATE abaixo pega as
--     contratações criadas pelo código antigo no intervalo (idempotente).
--
-- ROLLBACK
--   `drop function public.precos_pncp_reservar_banda(text, text[], integer,
--   integer, integer)` e `update public.precos_pncp_tarefas set prioridade =
--   prioridade - 1000000 where fonte = 'pncp_contratacao' and prioridade >=
--   1000000`. O código volta ao anterior pela imagem.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * o teto do PNCP (~1–2 req/s): só gasta melhor o que ele aceita;
--   * a faixa `atualizacao` da DESCOBERTA (`pncp_descoberta`) fica como está:
--     é outra pista, com orçamento próprio, e barata.

create or replace function public.precos_pncp_reservar_banda(
  p_dono text, p_fontes text[], p_limite integer, p_lease_s integer,
  p_prioridade_minima integer)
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
           and f.prioridade >= coalesce(p_prioridade_minima, -2147483648)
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

revoke all on function public.precos_pncp_reservar_banda(text, text[], integer, integer, integer)
  from public, anon, authenticated;
grant execute on function public.precos_pncp_reservar_banda(text, text[], integer, integer, integer)
  to service_role;

set local lock_timeout = '5s';
update public.precos_pncp_tarefas
   set prioridade = prioridade + 1000000
 where fonte = 'pncp_contratacao' and faixa = 'atualizacao'
   and prioridade < 1000000 and estado <> 'em_execucao';

do $$
declare
  faltou text := '';
  f constant regprocedure :=
    'public.precos_pncp_reservar_banda(text, text[], integer, integer, integer)'::regprocedure;
begin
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
  -- só as vivas (pelo índice parcial da 0059); a concluída fora da banda
  -- já foi coberta pelo UPDATE acima, na mesma transação. Só as criadas
  -- ANTES desta migração: o código antigo segue criando tarefa fora da banda
  -- enquanto o UPDATE lê a tabela (dezenas de segundos), e essas o UPDATE
  -- não vê — elas entram na banda pela repetição do UPDATE depois da
  -- implantação (ver ORDEM DE IMPLANTAÇÃO), não derrubam esta migração.
  if exists (select 1 from public.precos_pncp_tarefas
              where fonte = 'pncp_contratacao' and faixa = 'atualizacao'
                and prioridade < 1000000 and estado in ('pendente', 'parcial')
                and criado_em < now() - interval '5 minutes') then
    faltou := faltou || ' atualizacao_fora_da_banda';
  end if;
  if faltou <> '' then
    raise exception 'A 0063 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
