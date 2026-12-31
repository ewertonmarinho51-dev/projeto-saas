-- ## 20261224010000 — Autenticidade e verificação externa dos relatórios de preços
-- ## ESTADO: APLICADA em produção em 31/12/2026, com o nome
-- ##   `relatorios_verificacao`, a pedido do operador (missão de 31/12).
-- ##   Ensaiada antes em PostgreSQL local descartável
-- ##   (tests/test_migracao_relatorios_verificacao.py) e no CI.
-- ##   Medido antes → depois: 73 → 75 tabelas em `public`, todas com RLS;
-- ##   bucket `relatorios-emitidos` criado PRIVADO, 0 política em
-- ##   `storage.objects`; grants de papéis de rede 409 → 411 (só o SELECT de
-- ##   `authenticated` nas duas tabelas); funções que `anon` executa: 120 →
-- ##   120; emissões da 0029: 16 → 16; flag `off`.
-- ## Rollback: docs/verificacao-relatorios/rollback.sql
--
-- AUDITORIA ANTES DE ESCREVER (produção, 24/12/2026, catálogo, só leitura):
--   * `relatorios_emitidos` não existe; 20 pesquisas, 13 emissões na 0029;
--   * Storage sem nenhum bucket e sem política em `storage.*`; RLS ligado em
--     `storage.objects`;
--   * `postgres` (quem roda a migração) tem BYPASSRLS, e o default dele dá a
--     `service_role` `arwdxtm` em tabela nova: revogado aqui, e conferido.
--
-- O PROBLEMA
--   O relatório impresso não tem como ser conferido por quem está FORA do
--   sistema. A `pesquisa_preco_emissoes` (0029) guarda o hash, mas é gravada
--   com o token do usuário (`authenticated` tem INSERT): serve de trilha
--   interna, não de prova a terceiro — quem emite poderia registrar um hash
--   que o sistema nunca produziu.
--
-- O QUE FAZ
--   1. `relatorios_emitidos`: um registro por ARQUIVO entregue — código
--      público, número da emissão, versão, tipo, emissor, SHA-256 do arquivo
--      final, SHA-256 do conteúdo decisório, situação. Só entra por RPC de
--      `service_role`. O núcleo é imutável por gatilho; apagar é recusado.
--   2. `relatorio_emitido_eventos`: trilha append-only.
--   3. RPCs: registrar, consultar, arquivo público (service_role); revogar,
--      liberar acesso e baixar (authenticated, com a regra da pesquisa).
--   4. Bucket PRIVADO `relatorios-emitidos`, sem política para usuário.
--   5. `flag_relatorio_verificacao`, DESLIGADA.
--
-- SUBSTITUÍDO, em uma frase: existe emissão mais nova da mesma cotação com
-- CONTEÚDO DECISÓRIO diferente. Reemitir o mesmo resultado (outro formato,
-- segunda via) não invalida a primeira.
--
-- ACESSO PÚBLICO AO ARQUIVO: nasce FECHADO. O orçamento estimado pode ser
-- sigiloso (Lei 14.133/2021, art. 24); quem pode escrever na pesquisa libera,
-- documento por documento. A consulta pública nunca diz objeto, valor, nome
-- da pesquisa, responsável nem motivo da revogação.
--
-- O QUE NÃO RESOLVE
--   * não é assinatura digital nem ICP-Brasil: prova que o arquivo é
--     idêntico ao que o sistema emitiu, não a autoria jurídica;
--   * relatório emitido antes desta migração não tem código e não ganha um;
--   * QR copiado para outro arquivo abre um registro verdadeiro: só a
--     conferência do hash do arquivo prova o conteúdo;
--   * quem tem a credencial de servidor registra o que quiser — é a mesma
--     confiança que já sustenta o resto do sistema;
--   * cotação reaberta e ainda não reemitida continua "válida" até sair a
--     emissão nova (ou alguém revogar).
--
-- ADITIVA: nenhuma tabela, política ou função existente é alterada.

-- ---------------------------------------------------------------
-- 1. Registro
-- ---------------------------------------------------------------
create table if not exists public.relatorios_emitidos (
  id uuid primary key default gen_random_uuid(),
  -- 80 bits sorteados, base32 de Crockford (sem I, L, O, U). Não é
  -- sequencial nem derivado do conteúdo: não dá para enumerar nem adivinhar.
  codigo text not null unique check (codigo ~ '^[0-9A-HJKMNP-TV-Z]{16}$'),
  tenant_id uuid not null references public.tenants (id) on delete restrict,
  pesquisa_id uuid not null references public.pesquisas_preco (id) on delete restrict,
  raiz_id uuid not null,
  numero integer not null check (numero >= 1),
  versao_pesquisa integer not null check (versao_pesquisa >= 1),
  tipo text not null check (tipo in ('cotacao', 'analitico_integral', 'completo',
                                     'resumido', 'analitico', 'pacote')),
  formato text not null check (formato in ('pdf', 'docx', 'xlsx', 'zip')),
  emitido_por uuid not null,
  emitido_por_nome text not null check (length(emitido_por_nome) between 1 and 200),
  emitido_em timestamptz not null,
  registrado_em timestamptz not null default now(),
  hash_arquivo text not null check (hash_arquivo ~ '^[0-9a-f]{64}$'),
  hash_decisorio text not null check (hash_decisorio ~ '^[0-9a-f]{64}$'),
  tamanho_bytes integer not null check (tamanho_bytes between 1 and 52428800),
  nome_arquivo text not null check (length(nome_arquivo) between 1 and 255),
  caminho text not null,
  estado text not null default 'valido'
    check (estado in ('valido', 'substituido', 'revogado')),
  substituido_em timestamptz,
  substituido_por uuid references public.relatorios_emitidos (id) on delete restrict,
  revogado_em timestamptz,
  revogado_por uuid,
  motivo_revogacao text,
  acesso_publico boolean not null default false,
  constraint relatorios_emitidos_numero_unico unique (raiz_id, numero),
  -- O caminho é função do conteúdo e do dono: não aponta para outro município.
  constraint relatorios_emitidos_caminho_coerente check (
    caminho = tenant_id::text || '/' || pesquisa_id::text || '/' || hash_arquivo || '.' || formato),
  constraint relatorios_emitidos_estado_coerente check (
    (estado = 'revogado') = (revogado_em is not null)
    and (estado = 'revogado') = (revogado_por is not null)
    and (estado = 'revogado') = (length(coalesce(motivo_revogacao, '')) between 5 and 500)
    and (estado <> 'substituido' or substituido_em is not null)
    and (estado <> 'valido' or substituido_em is null))
);

create index if not exists relatorios_emitidos_pesquisa_idx
  on public.relatorios_emitidos (pesquisa_id, emitido_em desc);
create index if not exists relatorios_emitidos_tenant_idx
  on public.relatorios_emitidos (tenant_id, emitido_em desc);

comment on table public.relatorios_emitidos is
  'Um registro por arquivo de relatório entregue; base da verificação externa. '
  'Escrita só por RPC. Não é assinatura digital.';

create table if not exists public.relatorio_emitido_eventos (
  id bigint generated always as identity primary key,
  relatorio_id uuid not null references public.relatorios_emitidos (id) on delete restrict,
  tenant_id uuid not null references public.tenants (id) on delete restrict,
  criado_em timestamptz not null default now(),
  -- nulo: ninguém autenticado (download público). Sem IP: dado pessoal que a
  -- trilha não precisa.
  ator uuid,
  tipo text not null check (tipo in ('emitido', 'substituido', 'revogado',
                                     'acesso_liberado', 'acesso_fechado',
                                     'download_publico', 'download_interno')),
  detalhe jsonb not null default '{}'::jsonb
);
create index if not exists relatorio_emitido_eventos_relatorio_idx
  on public.relatorio_emitido_eventos (relatorio_id, id);

-- ---------------------------------------------------------------
-- 2. Imutabilidade: vale até para quem atravessa o RLS
-- ---------------------------------------------------------------
create or replace function public.trg_relatorio_emitido_nucleo()
returns trigger language plpgsql set search_path = ''
as $$
declare
  mutaveis constant text[] := array['estado', 'substituido_em', 'substituido_por',
    'revogado_em', 'revogado_por', 'motivo_revogacao', 'acesso_publico'];
begin
  if tg_op = 'DELETE' then
    raise exception 'registro de emissão não se apaga' using errcode = '42501';
  end if;
  if (to_jsonb(new) - mutaveis) is distinct from (to_jsonb(old) - mutaveis) then
    raise exception 'o núcleo do registro de emissão é imutável' using errcode = '42501';
  end if;
  -- Situação só anda para a frente; revogado é final.
  if old.estado = 'revogado' and to_jsonb(new) is distinct from to_jsonb(old) then
    raise exception 'relatório revogado não muda' using errcode = '42501';
  end if;
  if old.estado = 'substituido' and new.estado = 'valido' then
    raise exception 'relatório substituído não volta a valer' using errcode = '42501';
  end if;
  return new;
end $$;
revoke all on function public.trg_relatorio_emitido_nucleo()
  from public, anon, authenticated, service_role;
drop trigger if exists relatorio_emitido_nucleo on public.relatorios_emitidos;
create trigger relatorio_emitido_nucleo
  before update or delete on public.relatorios_emitidos
  for each row execute function public.trg_relatorio_emitido_nucleo();

create or replace function public.trg_relatorio_evento_imutavel()
returns trigger language plpgsql set search_path = ''
as $$
begin
  raise exception 'a trilha do relatório é só de acréscimo' using errcode = '42501';
end $$;
revoke all on function public.trg_relatorio_evento_imutavel()
  from public, anon, authenticated, service_role;
drop trigger if exists relatorio_evento_imutavel on public.relatorio_emitido_eventos;
create trigger relatorio_evento_imutavel
  before update or delete on public.relatorio_emitido_eventos
  for each row execute function public.trg_relatorio_evento_imutavel();

-- ---------------------------------------------------------------
-- 3. RLS e privilégios: lê quem lê a pesquisa; escrever, só pelas RPCs
-- ---------------------------------------------------------------
alter table public.relatorios_emitidos enable row level security;
alter table public.relatorios_emitidos force row level security;
alter table public.relatorio_emitido_eventos enable row level security;
alter table public.relatorio_emitido_eventos force row level security;
revoke all on public.relatorios_emitidos
  from public, anon, authenticated, service_role;
revoke all on public.relatorio_emitido_eventos
  from public, anon, authenticated, service_role;

drop policy if exists "relatorios_emitidos_le" on public.relatorios_emitidos;
create policy "relatorios_emitidos_le" on public.relatorios_emitidos
  for select to authenticated
  using (exists (select 1 from public.pesquisas_preco s
                 where s.id = relatorios_emitidos.pesquisa_id
                   and s.tenant_id = relatorios_emitidos.tenant_id
                   and public.pode_ler_pesquisa_preco(
                         s.tenant_id, s.secretaria_id, s.auth_user_id)));
drop policy if exists "relatorio_emitido_eventos_le" on public.relatorio_emitido_eventos;
create policy "relatorio_emitido_eventos_le" on public.relatorio_emitido_eventos
  for select to authenticated
  using (exists (select 1 from public.relatorios_emitidos r
                 where r.id = relatorio_emitido_eventos.relatorio_id));
grant select on public.relatorios_emitidos to authenticated;
grant select on public.relatorio_emitido_eventos to authenticated;

-- ---------------------------------------------------------------
-- 4. Registrar (service_role): a entrega inteira, ou nada
-- ---------------------------------------------------------------
-- p_arquivos: [{codigo, tipo, formato, hash_arquivo, hash_decisorio,
--               tamanho_bytes, nome_arquivo}]
-- Repetir a mesma entrega (mesmo código e mesmo hash) devolve o que já está
-- registrado; o mesmo código com OUTRO conteúdo é recusado.
create or replace function public.relatorio_registrar(
  p_tenant uuid, p_pesquisa uuid, p_emissor uuid,
  p_emitido_em timestamptz, p_arquivos jsonb)
returns table (codigo text, numero integer, estado text)
language plpgsql security definer set search_path = ''
as $$
declare
  v_pesquisa public.pesquisas_preco%rowtype;
  v_nome text;
  v_raiz uuid;
  v_arq jsonb;
  v_existente public.relatorios_emitidos%rowtype;
  v_id uuid;
  v_numero integer;
  v_nova record;
  v_decisorio text;
begin
  if p_arquivos is null or jsonb_typeof(p_arquivos) <> 'array'
     or jsonb_array_length(p_arquivos) not between 1 and 10 then
    raise exception 'entrega sem arquivos ou com arquivos demais' using errcode = '22023';
  end if;
  -- O instante é o de quem gerou (vai impresso no documento), numa janela
  -- curta: não se registra emissão retroativa nem futura.
  if p_emitido_em is null or p_emitido_em > now() + interval '5 minutes'
     or p_emitido_em < now() - interval '2 hours' then
    raise exception 'data de emissão fora da janela' using errcode = '22023';
  end if;
  select * into v_pesquisa from public.pesquisas_preco s
   where s.id = p_pesquisa and s.tenant_id = p_tenant;
  if not found then
    raise exception 'pesquisa não encontrada neste município' using errcode = '42501';
  end if;
  select left(btrim(u.nome), 200) into v_nome from public.usuarios u
   where u.auth_user_id = p_emissor and u.tenant_id = p_tenant and u.ativo;
  if not found then
    raise exception 'emissor inativo ou de outro município' using errcode = '42501';
  end if;
  v_raiz := coalesce(v_pesquisa.raiz_id, v_pesquisa.id);
  -- Uma entrega por cotação de cada vez: número sem repetição e
  -- substituição sem corrida.
  perform pg_advisory_xact_lock(hashtextextended('relatorio:' || v_raiz::text, 0));

  for v_arq in select e.value from jsonb_array_elements(p_arquivos) e loop
    if v_decisorio is not null and v_decisorio is distinct from v_arq ->> 'hash_decisorio' then
      raise exception 'entrega com resultados diferentes' using errcode = '22023';
    end if;
    v_decisorio := v_arq ->> 'hash_decisorio';

    select * into v_existente from public.relatorios_emitidos r
     where r.codigo = v_arq ->> 'codigo';
    if found then
      if v_existente.hash_arquivo is distinct from v_arq ->> 'hash_arquivo'
         or v_existente.pesquisa_id <> p_pesquisa or v_existente.tenant_id <> p_tenant
         or v_existente.emitido_por <> p_emissor then
        raise exception 'código já registrado para outro conteúdo' using errcode = '23505';
      end if;
      codigo := v_existente.codigo; numero := v_existente.numero; estado := v_existente.estado;
      return next;
      continue;
    end if;

    select coalesce(max(r.numero), 0) + 1 into v_numero
      from public.relatorios_emitidos r where r.raiz_id = v_raiz;
    -- Nasce substituído quando já saiu, DEPOIS deste instante, emissão com
    -- outro resultado: arquivo antigo baixado tarde não derruba o novo.
    select r.id, r.emitido_em into v_nova from public.relatorios_emitidos r
     where r.raiz_id = v_raiz and r.hash_decisorio <> v_decisorio
       and r.emitido_em > p_emitido_em and r.estado <> 'revogado'
     order by r.emitido_em desc limit 1;
    insert into public.relatorios_emitidos (
      codigo, tenant_id, pesquisa_id, raiz_id, numero, versao_pesquisa, tipo, formato,
      emitido_por, emitido_por_nome, emitido_em, hash_arquivo, hash_decisorio,
      tamanho_bytes, nome_arquivo, caminho, estado, substituido_em, substituido_por)
    values (
      v_arq ->> 'codigo', p_tenant, p_pesquisa, v_raiz, v_numero, v_pesquisa.versao,
      v_arq ->> 'tipo', v_arq ->> 'formato', p_emissor, coalesce(nullif(v_nome, ''), 'Servidor'),
      p_emitido_em, v_arq ->> 'hash_arquivo', v_decisorio,
      (v_arq ->> 'tamanho_bytes')::integer, v_arq ->> 'nome_arquivo',
      p_tenant::text || '/' || p_pesquisa::text || '/' || (v_arq ->> 'hash_arquivo')
        || '.' || (v_arq ->> 'formato'),
      case when v_nova.id is null then 'valido' else 'substituido' end,
      case when v_nova.id is null then null else now() end, v_nova.id)
    returning relatorios_emitidos.id into v_id;
    insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo, detalhe)
    values (v_id, p_tenant, p_emissor, 'emitido',
            jsonb_build_object('numero', v_numero, 'versao', v_pesquisa.versao));
    if v_nova.id is not null then
      insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo, detalhe)
      values (v_id, p_tenant, p_emissor, 'substituido',
              jsonb_build_object('por', v_nova.id));
    end if;

    -- E o contrário: as válidas mais antigas com outro resultado saem de vigor.
    with saem as (
      update public.relatorios_emitidos r
         set estado = 'substituido', substituido_em = now(), substituido_por = v_id
       where r.raiz_id = v_raiz and r.estado = 'valido'
         and r.hash_decisorio <> v_decisorio and r.emitido_em <= p_emitido_em
      returning r.id)
    insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo, detalhe)
    select saem.id, p_tenant, p_emissor, 'substituido', jsonb_build_object('por', v_id)
      from saem;

    codigo := v_arq ->> 'codigo'; numero := v_numero;
    estado := case when v_nova.id is null then 'valido' else 'substituido' end;
    return next;
  end loop;
end $$;

-- ---------------------------------------------------------------
-- 5. Consulta e arquivo públicos (service_role, chamadas pela API)
-- ---------------------------------------------------------------
create or replace function public.relatorio_consultar(p_codigo text)
returns table (codigo text, estado text, tipo text, formato text, numero integer,
               versao integer, emitido_em timestamptz, orgao text, hash_arquivo text,
               hash_decisorio text, tamanho_bytes integer, substituido_em timestamptz,
               revogado_em timestamptz, download boolean)
language sql stable security definer set search_path = ''
as $$
  select r.codigo, r.estado, r.tipo, r.formato, r.numero, r.versao_pesquisa, r.emitido_em,
         t.nome, r.hash_arquivo, r.hash_decisorio, r.tamanho_bytes, r.substituido_em,
         r.revogado_em, (r.acesso_publico and r.estado <> 'revogado')
    from public.relatorios_emitidos r
    join public.tenants t on t.id = r.tenant_id
   where r.codigo = p_codigo
$$;

create or replace function public.relatorio_arquivo_publico(p_codigo text)
returns table (caminho text, hash_arquivo text, nome_arquivo text, formato text)
language plpgsql security definer set search_path = ''
as $$
declare
  v public.relatorios_emitidos%rowtype;
begin
  select * into v from public.relatorios_emitidos r
   where r.codigo = p_codigo and r.acesso_publico and r.estado <> 'revogado';
  if not found then return; end if;
  insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, tipo)
  values (v.id, v.tenant_id, 'download_publico');
  caminho := v.caminho; hash_arquivo := v.hash_arquivo;
  nome_arquivo := v.nome_arquivo; formato := v.formato;
  return next;
end $$;

-- ---------------------------------------------------------------
-- 6. Ações de quem está autenticado
-- ---------------------------------------------------------------
create or replace function public.relatorio_revogar(p_id uuid, p_motivo text)
returns void language plpgsql security definer set search_path = ''
as $$
declare
  v public.relatorios_emitidos%rowtype;
  v_motivo text := btrim(coalesce(p_motivo, ''));
begin
  select r.* into v from public.relatorios_emitidos r
    join public.pesquisas_preco s on s.id = r.pesquisa_id
   where r.id = p_id and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id)
     for update of r;
  if not found then
    raise exception 'relatório não encontrado ou fora do escopo' using errcode = '42501';
  end if;
  if v.estado = 'revogado' then
    -- PT409: o PostgREST responde 409; 55000 sairia como 500.
    raise exception 'relatório já revogado' using errcode = 'PT409';
  end if;
  if length(v_motivo) not between 5 and 500 then
    raise exception 'motivo entre 5 e 500 caracteres' using errcode = '22023';
  end if;
  update public.relatorios_emitidos
     set estado = 'revogado', revogado_em = now(), revogado_por = auth.uid(),
         motivo_revogacao = v_motivo, acesso_publico = false
   where id = v.id;
  insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo, detalhe)
  values (v.id, v.tenant_id, auth.uid(), 'revogado', jsonb_build_object('motivo', v_motivo));
end $$;

create or replace function public.relatorio_definir_acesso(p_id uuid, p_publico boolean)
returns void language plpgsql security definer set search_path = ''
as $$
declare
  v public.relatorios_emitidos%rowtype;
begin
  select r.* into v from public.relatorios_emitidos r
    join public.pesquisas_preco s on s.id = r.pesquisa_id
   where r.id = p_id and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id)
     for update of r;
  if not found then
    raise exception 'relatório não encontrado ou fora do escopo' using errcode = '42501';
  end if;
  if p_publico is null then
    raise exception 'acesso não informado' using errcode = '22023';
  end if;
  if v.estado = 'revogado' then
    raise exception 'relatório revogado não tem acesso público' using errcode = 'PT409';
  end if;
  if v.acesso_publico = p_publico then return; end if;
  update public.relatorios_emitidos set acesso_publico = p_publico where id = v.id;
  insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo)
  values (v.id, v.tenant_id, auth.uid(),
          case when p_publico then 'acesso_liberado' else 'acesso_fechado' end);
end $$;

-- Quem lê a pesquisa baixa o original, revogado inclusive: é histórico.
create or replace function public.relatorio_download_interno(p_id uuid)
returns table (caminho text, hash_arquivo text, nome_arquivo text, formato text)
language plpgsql security definer set search_path = ''
as $$
declare
  v public.relatorios_emitidos%rowtype;
begin
  select r.* into v from public.relatorios_emitidos r
    join public.pesquisas_preco s on s.id = r.pesquisa_id
   where r.id = p_id
     and public.pode_ler_pesquisa_preco(s.tenant_id, s.secretaria_id, s.auth_user_id);
  if not found then
    raise exception 'relatório não encontrado ou fora do escopo' using errcode = '42501';
  end if;
  insert into public.relatorio_emitido_eventos (relatorio_id, tenant_id, ator, tipo)
  values (v.id, v.tenant_id, auth.uid(), 'download_interno');
  caminho := v.caminho; hash_arquivo := v.hash_arquivo;
  nome_arquivo := v.nome_arquivo; formato := v.formato;
  return next;
end $$;

revoke all on function public.relatorio_registrar(uuid, uuid, uuid, timestamptz, jsonb)
  from public, anon, authenticated;
revoke all on function public.relatorio_consultar(text) from public, anon, authenticated;
revoke all on function public.relatorio_arquivo_publico(text) from public, anon, authenticated;
revoke all on function public.relatorio_revogar(uuid, text) from public, anon, service_role;
revoke all on function public.relatorio_definir_acesso(uuid, boolean)
  from public, anon, service_role;
revoke all on function public.relatorio_download_interno(uuid) from public, anon, service_role;
grant execute on function public.relatorio_registrar(uuid, uuid, uuid, timestamptz, jsonb)
  to service_role;
grant execute on function public.relatorio_consultar(text) to service_role;
grant execute on function public.relatorio_arquivo_publico(text) to service_role;
grant execute on function public.relatorio_revogar(uuid, text) to authenticated;
grant execute on function public.relatorio_definir_acesso(uuid, boolean) to authenticated;
grant execute on function public.relatorio_download_interno(uuid) to authenticated;

-- ---------------------------------------------------------------
-- 7. Armazenamento privado e flag
-- ---------------------------------------------------------------
-- O PostgreSQL de ensaio não tem o schema `storage`: só cria onde ele existe.
do $$
begin
  if to_regclass('storage.buckets') is not null then
    execute $b$
      insert into storage.buckets (id, name, public, file_size_limit)
      values ('relatorios-emitidos', 'relatorios-emitidos', false, 52428800)
      on conflict (id) do nothing $b$;
  end if;
end $$;

insert into public.config_app (chave, valor)
values ('flag_relatorio_verificacao', 'off')
on conflict (chave) do nothing;

notify pgrst, 'reload schema';

-- ---------------------------------------------------------------
-- 8. Conferência que falha sozinha
-- ---------------------------------------------------------------
do $$
declare
  faltou text := '';
  n integer;
  f text;
  definers constant text[] := array[
    'relatorio_registrar(uuid,uuid,uuid,timestamptz,jsonb)', 'relatorio_consultar(text)',
    'relatorio_arquivo_publico(text)', 'relatorio_revogar(uuid,text)',
    'relatorio_definir_acesso(uuid,boolean)', 'relatorio_download_interno(uuid)'];
begin
  select count(*) into n from pg_class
   where oid in ('public.relatorios_emitidos'::regclass,
                 'public.relatorio_emitido_eventos'::regclass)
     and relrowsecurity and relforcerowsecurity;
  if n <> 2 then faltou := faltou || ' rls_desligado;'; end if;

  select count(*) into n from (values ('relatorios_emitidos'), ('relatorio_emitido_eventos')) t(nome),
         (values ('anon'), ('authenticated'), ('service_role')) p(papel),
         (values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'),
                 ('REFERENCES'), ('TRIGGER')) g(priv)
   where has_table_privilege(p.papel, 'public.' || t.nome, g.priv)
     and not (p.papel = 'authenticated' and g.priv = 'SELECT');
  if n > 0 then faltou := faltou || ' privilegio_a_mais=' || n || ';'; end if;

  select count(*) into n from pg_policies
   where schemaname = 'public' and tablename in ('relatorios_emitidos', 'relatorio_emitido_eventos');
  if n <> 2 then faltou := faltou || ' politicas=' || n || ';'; end if;
  if not exists (select 1 from pg_policies where schemaname = 'public'
                  and tablename = 'relatorios_emitidos' and cmd = 'SELECT'
                  and roles = '{authenticated}' and qual like '%pode_ler_pesquisa_preco%') then
    faltou := faltou || ' leitura_sem_regra;';
  end if;

  select count(*) into n from pg_trigger
   where not tgisinternal and tgenabled = 'O' and tgtype = 27   -- before, row, update+delete
     and (tgrelid, tgname) in (
       ('public.relatorios_emitidos'::regclass, 'relatorio_emitido_nucleo'),
       ('public.relatorio_emitido_eventos'::regclass, 'relatorio_evento_imutavel'));
  if n <> 2 then faltou := faltou || ' sem_imutabilidade;'; end if;

  foreach f in array definers loop
    if not exists (select 1 from pg_proc p where p.oid = ('public.' || f)::regprocedure
                    and p.prosecdef
                    and coalesce(array_to_string(p.proconfig, ','), '') like 'search_path=%') then
      faltou := faltou || ' definer_sem_search_path=' || f || ';';
    end if;
    if has_function_privilege('anon', ('public.' || f)::regprocedure, 'execute') then
      faltou := faltou || ' anon_executa=' || f || ';';
    end if;
  end loop;
  foreach f in array definers[1:3] loop
    if has_function_privilege('authenticated', ('public.' || f)::regprocedure, 'execute')
       or not has_function_privilege('service_role', ('public.' || f)::regprocedure, 'execute') then
      faltou := faltou || ' so_do_servidor=' || f || ';';
    end if;
  end loop;
  foreach f in array definers[4:6] loop
    if not has_function_privilege('authenticated', ('public.' || f)::regprocedure, 'execute')
       or has_function_privilege('service_role', ('public.' || f)::regprocedure, 'execute') then
      faltou := faltou || ' so_do_usuario=' || f || ';';
    end if;
  end loop;

  if to_regclass('storage.buckets') is not null then
    execute 'select count(*) from storage.buckets
              where id = ''relatorios-emitidos'' and not public' into n;
    if n <> 1 then faltou := faltou || ' bucket_nao_privado;'; end if;
    -- Política de storage que não nomeia bucket alcançaria também este.
    select count(*) into n from pg_policies
     where schemaname = 'storage' and tablename = 'objects'
       and (roles && '{public,anon,authenticated}'::name[])
       and (coalesce(qual, '') || coalesce(with_check, '') not like '%bucket_id%'
            or coalesce(qual, '') || coalesce(with_check, '') like '%relatorios-emitidos%');
    if n > 0 then faltou := faltou || ' politica_alcanca_o_bucket=' || n || ';'; end if;
  end if;

  if not exists (select 1 from public.config_app where chave = 'flag_relatorio_verificacao') then
    faltou := faltou || ' flag_ausente;';
  end if;
  if faltou <> '' then
    raise exception 'A migração de verificação não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
