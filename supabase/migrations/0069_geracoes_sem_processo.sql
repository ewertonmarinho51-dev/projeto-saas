-- ##  0069 — registro de consumo de IA também sem processo
-- ##
-- ##  O que faz: acrescenta DUAS políticas a `geracoes` (uma de INSERT,
-- ##  uma de SELECT) para linhas SEM processo. Não muda as que existem,
-- ##  não mexe em grant, coluna, índice ou dado.
-- ##
-- ##  ESTADO: APLICADA EM PRODUÇÃO em 27/12/2026 como
-- ##    `m0069_geracoes_sem_processo`, por `apply_migration`, com autorização
-- ##    ampla do dono; o bloco de conferência passou.
-- ##    antes:  2 políticas, 1.349 linhas, última de 09/11/2026
-- ##    depois: 4 políticas; uma pergunta real ao GovBot gravou a 1.350ª linha
--
-- ## O achado (medido em produção, 27/12/2026)
--
-- 1.399 INSERTs recusados (42501) em 24 h e NENHUMA linha nova em `geracoes`
-- desde 09/11/2026. A `geracoes_escreve` da 0020 exige um processo do próprio
-- usuário; a cotação de preços e a pergunta avulsa ao Gov Bot chamam a IA sem
-- processo. O registro é best-effort (`db.registrar_geracao_bd`), então a
-- recusa era silenciosa: ninguém sabia quanto de IA se gastava.
--
-- ## Quem pode o quê, na linha sem processo
--
--   * gravar: só a conta autenticada, em NOME DELA — `usuario_id` é o vínculo
--     dela neste município, e a secretaria é a desse vínculo;
--   * ler: a própria conta e o admin do município;
--   * alterar ou apagar: ninguém (segue sem grant).
--
-- A linha COM processo continua inteira sob as políticas da 0020.
--
-- ## O que NÃO resolve
--
--   * o consumo de 09/11 até a aplicação não volta: não foi gravado;
--   * quem grava é a própria conta, então tokens e custo valem como registro
--     operacional, não como prova contra quem fala direto com o banco;
--   * o custo segue nulo enquanto o preço do modelo não for configurado.
--
-- ## Reversão
--
--   drop policy "geracoes_escreve_sem_processo" on public.geracoes;
--   drop policy "geracoes_le_sem_processo" on public.geracoes;

drop policy if exists "geracoes_escreve_sem_processo" on public.geracoes;
create policy "geracoes_escreve_sem_processo" on public.geracoes
  for insert to authenticated
  with check (
    processo_id is null
    and tenant_id = (select public.tenant_do_jwt())
    and exists (
      select 1 from public.usuarios u
       where u.id = geracoes.usuario_id
         and u.auth_user_id = (select auth.uid())
         and u.tenant_id = geracoes.tenant_id
         and u.secretaria_id is not distinct from geracoes.secretaria_id
    )
  );

drop policy if exists "geracoes_le_sem_processo" on public.geracoes;
create policy "geracoes_le_sem_processo" on public.geracoes
  for select to authenticated
  using (
    processo_id is null
    and tenant_id = (select public.tenant_do_jwt())
    and (
      (select public.e_admin())
      or exists (
        select 1 from public.usuarios u
         where u.id = geracoes.usuario_id
           and u.auth_user_id = (select auth.uid())
      )
    )
  );

do $$
declare
  novas integer;
begin
  if not (select relrowsecurity from pg_class
           where oid = 'public.geracoes'::regclass) then
    raise exception 'A 0069 não cumpriu o que afirma: geracoes sem RLS';
  end if;
  select count(*) into novas from pg_policies
   where schemaname = 'public' and tablename = 'geracoes'
     and policyname in ('geracoes_escreve_sem_processo', 'geracoes_le_sem_processo')
     and roles = '{authenticated}';
  if novas <> 2 then
    raise exception 'A 0069 não cumpriu o que afirma: % de 2 políticas', novas;
  end if;
  if has_table_privilege('anon', 'public.geracoes', 'insert')
     or has_table_privilege('anon', 'public.geracoes', 'select')
     or has_table_privilege('authenticated', 'public.geracoes', 'update')
     or has_table_privilege('authenticated', 'public.geracoes', 'delete') then
    raise exception 'A 0069 não cumpriu o que afirma: grant a mais em geracoes';
  end if;
end
$$;
