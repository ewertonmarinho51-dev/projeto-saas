-- ## 0068 — cotação externa: o fornecedor responde por um convite
-- ##
-- ## ESTADO: APLICADA em produção em 29/12/2026, com o nome
-- ## `m0068_cotacao_externa`. Depende da 0021 (pesquisa de preços).
--
-- O QUE FAZ
-- Três tabelas (convite, itens do convite, resposta) e a resposta por item.
-- O servidor cria o convite para UM fornecedor e uma lista de itens da
-- pesquisa; recebe o endereço UMA vez (o banco só guarda o SHA-256 do
-- segredo). O fornecedor abre o endereço, sem conta, e responde uma vez.
-- O servidor aceita ou recusa cada preço, com motivo; só o aceito entra na
-- cesta, pelo mesmo caminho da cotação direta (`precos.cotacao`).
--
-- POR QUE `anon` GANHA DUAS FUNÇÕES
-- A 0018/0019 fecharam o `anon`. O fornecedor não tem conta, então duas
-- funções `security definer` são abertas a ele, e SÓ elas:
--   cotacao_externa_abrir      lê o convite do segredo apresentado;
--   cotacao_externa_responder  grava a resposta do segredo apresentado.
-- Nenhuma tabela é aberta. Quem não tem o segredo (256 bits) não distingue
-- convite inexistente de vencido ou revogado. Nenhuma devolve preço, cesta,
-- quantidade de fornecedores convidados nem nome de servidor.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
-- * não envia mensagem: quem manda o endereço é o servidor, pelo meio do
--   órgão, e a solicitação formal (ofício/e-mail) fica registrada;
-- * não prova a identidade de quem respondeu: quem tem o endereço responde.
--   O CNPJ é conferido com o do convite, e o aceite é ato do servidor;
-- * não varre vírus do anexo: ele é baixado, nunca exibido na página;
-- * não limita tentativas por origem: isso é da API, na frente.
--
-- ROLLBACK
-- Desligar `flag_precos_cotacao_externa` para tudo (as duas funções do
-- fornecedor conferem a flag). Para remover: drop das seis funções e das
-- quatro tabelas, DEPOIS de exportar as respostas — são trilha do processo.

create table if not exists public.cotacao_convites (
  id uuid primary key default gen_random_uuid(),
  criado_em timestamptz not null default now(),
  tenant_id uuid not null references public.tenants (id),
  pesquisa_id uuid not null references public.pesquisas_preco (id),
  criado_por uuid not null,
  fornecedor text not null check (char_length(btrim(fornecedor)) between 2 and 200),
  cnpj text not null check (cnpj ~ '^[0-9]{14}$'),
  solicitacao text not null check (char_length(btrim(solicitacao)) between 5 and 300),
  justificativa text not null check (char_length(btrim(justificativa)) between 15 and 2000),
  segredo_sha256 text not null unique check (segredo_sha256 ~ '^[0-9a-f]{64}$'),
  expira_em timestamptz not null,
  revogado_em timestamptz,
  revogado_por uuid,
  motivo_revogacao text,
  check (expira_em > criado_em and expira_em <= criado_em + interval '60 days'),
  check ((revogado_em is null) = (revogado_por is null))
);
create index if not exists cotacao_convites_pesquisa_idx
  on public.cotacao_convites (pesquisa_id, criado_em desc);

-- O que foi pedido, como estava no dia do pedido: editar o item depois não
-- muda o que o fornecedor cotou.
create table if not exists public.cotacao_convite_itens (
  convite_id uuid not null references public.cotacao_convites (id),
  item_id uuid not null references public.pesquisa_preco_itens (id),
  tenant_id uuid not null references public.tenants (id),
  numero integer,
  descricao text not null,
  unidade text not null,
  quantidade numeric(18, 4),
  primary key (convite_id, item_id)
);

create table if not exists public.cotacao_respostas (
  id uuid primary key default gen_random_uuid(),
  -- um convite, uma resposta: o envio repetido esbarra aqui
  convite_id uuid not null unique references public.cotacao_convites (id),
  tenant_id uuid not null references public.tenants (id),
  recebida_em timestamptz not null default now(),
  chave uuid not null,
  respondente text not null check (char_length(btrim(respondente)) between 3 and 200),
  protocolo text not null unique,
  anexo_nome text,
  anexo_sha256 text,
  anexo_bytes integer check (anexo_bytes between 1 and 5242880),
  anexo bytea,
  check ((anexo is null) = (anexo_sha256 is null)
         and (anexo is null) = (anexo_bytes is null)
         and (anexo is null) = (anexo_nome is null))
);

create table if not exists public.cotacao_resposta_itens (
  id uuid primary key default gen_random_uuid(),
  resposta_id uuid not null references public.cotacao_respostas (id),
  convite_id uuid not null,
  item_id uuid not null,
  tenant_id uuid not null references public.tenants (id),
  valor_unitario numeric(18, 4) not null check (valor_unitario > 0 and valor_unitario < 1000000000),
  unidade text not null check (char_length(btrim(unidade)) between 1 and 40),
  valida_ate date not null,
  marca text check (char_length(marca) <= 120),
  observacao text check (char_length(observacao) <= 1000),
  decisao text not null default 'pendente' check (decisao in ('pendente', 'aceita', 'recusada')),
  motivo text,
  decidido_por uuid,
  decidido_em timestamptz,
  unique (resposta_id, item_id),
  foreign key (convite_id, item_id) references public.cotacao_convite_itens (convite_id, item_id),
  check ((decisao = 'pendente') = (decidido_em is null)
         and (decisao = 'pendente') = (decidido_por is null)
         and (decisao = 'pendente' or char_length(btrim(motivo)) >= 5))
);

alter table public.cotacao_convites enable row level security;
alter table public.cotacao_convite_itens enable row level security;
alter table public.cotacao_respostas enable row level security;
alter table public.cotacao_resposta_itens enable row level security;

revoke all on public.cotacao_convites, public.cotacao_convite_itens,
  public.cotacao_respostas, public.cotacao_resposta_itens
  from public, anon, authenticated, service_role;

-- LEITURA: quem lê a pesquisa lê os convites dela. O segredo (mesmo em
-- hash) e o conteúdo do anexo não são colunas concedidas.
create policy cotacao_convites_le on public.cotacao_convites
  for select to authenticated
  using (exists (select 1 from public.pesquisas_preco s
                  where s.id = cotacao_convites.pesquisa_id
                    and s.tenant_id = cotacao_convites.tenant_id
                    and public.pode_ler_pesquisa_preco(s.tenant_id, s.secretaria_id, s.auth_user_id)));
create policy cotacao_convite_itens_le on public.cotacao_convite_itens
  for select to authenticated
  using (exists (select 1 from public.cotacao_convites c
                  where c.id = cotacao_convite_itens.convite_id));
create policy cotacao_respostas_le on public.cotacao_respostas
  for select to authenticated
  using (exists (select 1 from public.cotacao_convites c
                  where c.id = cotacao_respostas.convite_id));
create policy cotacao_resposta_itens_le on public.cotacao_resposta_itens
  for select to authenticated
  using (exists (select 1 from public.cotacao_convites c
                  where c.id = cotacao_resposta_itens.convite_id));

grant select (id, criado_em, tenant_id, pesquisa_id, criado_por, fornecedor, cnpj, solicitacao,
              justificativa, expira_em, revogado_em, revogado_por, motivo_revogacao)
  on public.cotacao_convites to authenticated;
grant select on public.cotacao_convite_itens to authenticated;
grant select (id, convite_id, tenant_id, recebida_em, respondente, protocolo, anexo_nome,
              anexo_sha256, anexo_bytes)
  on public.cotacao_respostas to authenticated;
grant select on public.cotacao_resposta_itens to authenticated;

create or replace function public.cotacao_externa_ligada()
returns boolean language sql stable security definer set search_path = '' as $$
  select coalesce((select lower(btrim(c.valor)) in ('1', 'true', 'on', 'sim')
                     from public.config_app c
                    where c.chave = 'flag_precos_cotacao_externa'), false)
$$;

-- ---------------------------------------------------------------
-- ESCRITA do servidor: só por função, que confere quem escreve
-- ---------------------------------------------------------------
create or replace function public.cotacao_convite_criar(
  p_pesquisa uuid, p_fornecedor text, p_cnpj text, p_solicitacao text, p_justificativa text,
  p_expira_em timestamptz, p_segredo_sha256 text, p_itens uuid[])
returns uuid language plpgsql security definer set search_path = '' as $$
declare
  v_s public.pesquisas_preco%rowtype;
  v_id uuid;
  v_n integer;
begin
  select * into v_s from public.pesquisas_preco where id = p_pesquisa;
  -- `is not true`, e não `not`: sem identidade o predicado devolve NULL, e
  -- `if not NULL` deixaria passar
  if not found or public.pode_escrever_pesquisa_preco(v_s.tenant_id, v_s.auth_user_id) is not true then
    raise exception 'pesquisa inexistente ou fora do acesso' using errcode = '42501';
  end if;
  if not public.cotacao_externa_ligada() then
    raise exception 'cotação externa desligada' using errcode = '42501';
  end if;
  if v_s.estado in ('applied', 'archived') then
    raise exception 'pesquisa aplicada ou arquivada não recebe cotação' using errcode = '22023';
  end if;
  insert into public.cotacao_convites (tenant_id, pesquisa_id, criado_por, fornecedor, cnpj,
      solicitacao, justificativa, segredo_sha256, expira_em)
    values (v_s.tenant_id, v_s.id, auth.uid(), btrim(p_fornecedor), p_cnpj, btrim(p_solicitacao),
      btrim(p_justificativa), p_segredo_sha256, p_expira_em)
    returning id into v_id;
  insert into public.cotacao_convite_itens (convite_id, item_id, tenant_id, numero, descricao,
      unidade, quantidade)
    select v_id, i.id, i.tenant_id, i.numero, i.descricao, coalesce(i.unidade, ''), i.quantidade
      from public.pesquisa_preco_itens i
     where i.pesquisa_id = v_s.id and i.tenant_id = v_s.tenant_id and i.removido_em is null
       and i.id = any (p_itens);
  get diagnostics v_n = row_count;
  if v_n = 0 or v_n > 300 or v_n <> (select count(distinct x) from unnest(p_itens) x) then
    raise exception 'escolha de 1 a 300 itens desta pesquisa' using errcode = '22023';
  end if;
  return v_id;
end $$;

create or replace function public.cotacao_convite_revogar(p_convite uuid, p_motivo text)
returns boolean language plpgsql security definer set search_path = '' as $$
declare v_n integer;
begin
  update public.cotacao_convites c
     set revogado_em = now(), revogado_por = auth.uid(), motivo_revogacao = btrim(p_motivo)
    from public.pesquisas_preco s
   where c.id = p_convite and s.id = c.pesquisa_id and c.revogado_em is null
     and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id)
     and not exists (select 1 from public.cotacao_respostas r where r.convite_id = c.id);
  get diagnostics v_n = row_count;
  return v_n = 1;
end $$;

-- A decisão é gravada UMA vez. No aceite, a referência já tem de estar no
-- item: a tela nunca diz "aceita" sobre preço que não chegou à cesta.
create or replace function public.cotacao_resposta_decidir(
  p_resposta_item uuid, p_decisao text, p_motivo text, p_referencia text default null)
returns boolean language plpgsql security definer set search_path = '' as $$
declare
  v public.cotacao_resposta_itens%rowtype;
begin
  select ri.* into v from public.cotacao_resposta_itens ri
    join public.cotacao_convites c on c.id = ri.convite_id
    join public.pesquisas_preco s on s.id = c.pesquisa_id
   where ri.id = p_resposta_item
     and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id)
     for update of ri;
  if not found then
    raise exception 'resposta inexistente ou fora do acesso' using errcode = '42501';
  end if;
  if v.decisao <> 'pendente' then
    return false;
  end if;
  if p_decisao is null or p_decisao not in ('aceita', 'recusada') or char_length(btrim(coalesce(p_motivo, ''))) < 5 then
    raise exception 'decisão ou motivo inválido' using errcode = '22023';
  end if;
  if p_decisao = 'aceita' and not exists (
      select 1 from public.pesquisa_preco_referencias r
       where r.item_id = v.item_id and r.tenant_id = v.tenant_id
         and r.fonte_id = 'cotacao_direta' and r.id_externo = p_referencia) then
    raise exception 'a referência aceita não está no item' using errcode = '22023';
  end if;
  update public.cotacao_resposta_itens
     set decisao = p_decisao, motivo = btrim(p_motivo), decidido_por = auth.uid(), decidido_em = now()
   where id = v.id;
  return true;
end $$;

create or replace function public.cotacao_resposta_anexo(p_resposta uuid)
returns text language sql stable security definer set search_path = '' as $$
  select pg_catalog.encode(r.anexo, 'base64')
    from public.cotacao_respostas r
    join public.cotacao_convites c on c.id = r.convite_id
    join public.pesquisas_preco s on s.id = c.pesquisa_id
   where r.id = p_resposta
     and public.pode_ler_pesquisa_preco(s.tenant_id, s.secretaria_id, s.auth_user_id)
$$;

-- ---------------------------------------------------------------
-- O FORNECEDOR (anon), só com o segredo
-- ---------------------------------------------------------------
create or replace function public.cotacao_externa_abrir(p_segredo text)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
  c public.cotacao_convites%rowtype;
  v_protocolo text;
  v_recebida timestamptz;
begin
  if not public.cotacao_externa_ligada() then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  select * into c from public.cotacao_convites
   where segredo_sha256 = pg_catalog.encode(
     pg_catalog.sha256(pg_catalog.convert_to(coalesce(p_segredo, ''), 'UTF8')), 'hex');
  if not found or c.revogado_em is not null then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  select r.protocolo, r.recebida_em into v_protocolo, v_recebida
    from public.cotacao_respostas r where r.convite_id = c.id;
  if found then
    return pg_catalog.jsonb_build_object('estado', 'respondido', 'protocolo', v_protocolo,
                                         'recebida_em', v_recebida);
  end if;
  if c.expira_em <= now() then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  return pg_catalog.jsonb_build_object(
    'estado', 'aberto',
    'orgao', (select t.nome from public.tenants t where t.id = c.tenant_id),
    'fornecedor', c.fornecedor, 'solicitacao', c.solicitacao, 'expira_em', c.expira_em,
    'itens', (select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                 'id', i.item_id, 'numero', i.numero, 'descricao', i.descricao,
                 'unidade', i.unidade, 'quantidade', i.quantidade::text)
                 order by i.numero, i.item_id)
                from public.cotacao_convite_itens i where i.convite_id = c.id));
end $$;

create or replace function public.cotacao_externa_responder(
  p_segredo text, p_chave uuid, p_cnpj text, p_respondente text, p_itens jsonb,
  p_anexo_nome text default null, p_anexo_base64 text default null)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  c public.cotacao_convites%rowtype;
  r public.cotacao_respostas%rowtype;
  v_anexo bytea;
  v_n integer;
begin
  if not public.cotacao_externa_ligada() then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  -- a trava é o que faz dois envios simultâneos virarem um
  select * into c from public.cotacao_convites
   where segredo_sha256 = pg_catalog.encode(
     pg_catalog.sha256(pg_catalog.convert_to(coalesce(p_segredo, ''), 'UTF8')), 'hex')
   for update;
  if not found or c.revogado_em is not null then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  select * into r from public.cotacao_respostas where convite_id = c.id;
  if found then
    -- o MESMO envio repetido (rede que caiu na volta) recebe o seu recibo
    return pg_catalog.jsonb_build_object(
      'estado', case when r.chave = p_chave then 'recebido' else 'respondido' end,
      'protocolo', r.protocolo, 'recebida_em', r.recebida_em);
  end if;
  if c.expira_em <= now() then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  if p_cnpj is distinct from c.cnpj then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'cnpj');
  end if;
  if p_chave is null or pg_catalog.jsonb_typeof(p_itens) is distinct from 'array'
     or pg_catalog.jsonb_array_length(p_itens) not between 1 and 300
     or char_length(btrim(coalesce(p_respondente, ''))) not between 3 and 200
     or char_length(coalesce(p_anexo_base64, '')) > 7200000 then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'dados');
  end if;
  if exists (select 1 from pg_catalog.jsonb_to_recordset(p_itens)
                as x(item_id uuid, valida_ate date)
              where x.valida_ate is null or x.valida_ate < current_date
                 or x.valida_ate > current_date + 366) then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'validade');
  end if;
  v_anexo := pg_catalog.decode(nullif(p_anexo_base64, ''), 'base64');
  insert into public.cotacao_respostas (convite_id, tenant_id, chave, respondente, protocolo,
      anexo_nome, anexo_sha256, anexo_bytes, anexo)
    values (c.id, c.tenant_id, p_chave, btrim(p_respondente),
      'CE-' || pg_catalog.to_char(now() at time zone 'America/Belem', 'YYYYMMDD') || '-'
            || upper(pg_catalog.substr(pg_catalog.replace(gen_random_uuid()::text, '-', ''), 1, 12)),
      case when v_anexo is null then null
           else pg_catalog.left(coalesce(nullif(btrim(p_anexo_nome), ''), 'anexo'), 120) end,
      case when v_anexo is null then null
           else pg_catalog.encode(pg_catalog.sha256(v_anexo), 'hex') end,
      pg_catalog.octet_length(v_anexo), v_anexo)
    returning * into r;
  -- item de fora do convite não casa com a chave estrangeira e derruba tudo
  insert into public.cotacao_resposta_itens (resposta_id, convite_id, item_id, tenant_id,
      valor_unitario, unidade, valida_ate, marca, observacao)
    select r.id, c.id, x.item_id, c.tenant_id, x.valor_unitario, btrim(x.unidade), x.valida_ate,
           nullif(btrim(x.marca), ''), nullif(btrim(x.observacao), '')
      from pg_catalog.jsonb_to_recordset(p_itens) as x(item_id uuid, valor_unitario numeric,
             unidade text, valida_ate date, marca text, observacao text);
  get diagnostics v_n = row_count;
  return pg_catalog.jsonb_build_object('estado', 'recebido', 'protocolo', r.protocolo,
                                       'recebida_em', r.recebida_em, 'itens', v_n);
end $$;

-- ---------------------------------------------------------------
-- EXECUTE, função por função
-- ---------------------------------------------------------------
revoke all on function
  public.cotacao_externa_ligada(),
  public.cotacao_convite_criar(uuid, text, text, text, text, timestamptz, text, uuid[]),
  public.cotacao_convite_revogar(uuid, text),
  public.cotacao_resposta_decidir(uuid, text, text, text),
  public.cotacao_resposta_anexo(uuid),
  public.cotacao_externa_abrir(text),
  public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, text)
  from public, anon, authenticated, service_role;
grant execute on function
  public.cotacao_convite_criar(uuid, text, text, text, text, timestamptz, text, uuid[]),
  public.cotacao_convite_revogar(uuid, text),
  public.cotacao_resposta_decidir(uuid, text, text, text),
  public.cotacao_resposta_anexo(uuid)
  to authenticated;
grant execute on function
  public.cotacao_externa_abrir(text),
  public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, text)
  to anon;

-- ---------------------------------------------------------------
-- Conferência
-- ---------------------------------------------------------------
do $$
declare faltou text;
begin
  select string_agg(x.t || ' ' || p.papel || ' ' || g.priv, ', ') into faltou
    from (values ('cotacao_convites'), ('cotacao_convite_itens'), ('cotacao_respostas'),
                 ('cotacao_resposta_itens')) x(t)
    cross join (values ('anon'), ('authenticated'), ('service_role')) p(papel)
    cross join (values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE')) g(priv)
   where has_table_privilege(p.papel, 'public.' || x.t, g.priv)
     and not (p.papel = 'authenticated' and g.priv = 'SELECT'
              and x.t in ('cotacao_convite_itens', 'cotacao_resposta_itens'));
  if faltou is null and has_column_privilege('authenticated', 'public.cotacao_convites',
                                             'segredo_sha256', 'SELECT') then
    faltou := 'segredo legível';
  end if;
  if faltou is null and has_column_privilege('authenticated', 'public.cotacao_respostas',
                                             'anexo', 'SELECT') then
    faltou := 'anexo legível pela tabela';
  end if;
  if faltou is null then
    select string_agg(f.oid::regprocedure::text, ', ') into faltou
      from pg_proc f join pg_namespace n on n.oid = f.pronamespace
     where n.nspname = 'public' and f.proname like 'cotacao\_%'
       and has_function_privilege('anon', f.oid, 'execute')
       and f.proname not in ('cotacao_externa_abrir', 'cotacao_externa_responder');
  end if;
  if faltou is null and exists (
      select 1 from pg_class k join pg_namespace n on n.oid = k.relnamespace
       where n.nspname = 'public' and k.relkind = 'r' and k.relname like 'cotacao\_%'
         and not k.relrowsecurity) then
    faltou := 'tabela sem RLS';
  end if;
  if faltou is not null then
    raise exception 'A 0068 não cumpriu o que afirma: %', faltou;
  end if;
end
$$;
