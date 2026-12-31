-- ## Cotação externa, segunda parte: proposta assinada, conferência e registro
-- ## manual pelo órgão.
-- ##
-- ## ESTADO: APLICADA em produção em 29/12/2026, logo depois da 0068, com
-- ## o nome `cotacao_externa_proposta_assinada`. Em outro ambiente: a 0068 e
-- ## esta JUNTAS, nesta ordem, antes da imagem que as usa.
--
-- O QUE FAZ
-- 1. O PDF da proposta passa a ser obrigatório, para resposta nova.
-- 2. O motivo do aceite e da recusa vira opcional; autor, horário e decisão
--    continuam obrigatórios e gravados uma vez só.
-- 3. Cargo, e-mail e telefone de quem responde, condições e a confirmação.
-- 4. RECEBER não é VERIFICAR. O servidor CONFERE a proposta (preços, avisos
--    e que assinatura há no PDF) num ato próprio, só de acréscimo
--    (`cotacao_conferencias`). Sem ele nenhum preço é aceito; recusar não
--    depende dele. O sistema nunca diz "assinatura verificada".
-- 5. Cotação recebida por outro meio (`origem = 'manual'`): o servidor
--    registra empresa, preços e o MESMO PDF obrigatório. Usa as tabelas da
--    0068 (e o RLS delas) em vez de um segundo conjunto; a linha não tem
--    endereço nem segredo conhecido. Nada entra na cesta sem aceite.
--
-- POR QUE A FUNÇÃO DO FORNECEDOR É TROCADA, E NÃO SOMADA
-- A assinatura antiga aceita resposta sem PDF. Deixá-la de pé, executável
-- por `anon`, seria a porta dos fundos da regra nova.
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
-- * não valida certificado nem a cadeia ICP-Brasil: não há verificador no
--   projeto. `digital_nao_validada` é o que o servidor viu no documento;
-- * não abre exceção à prova assinada. Cotação antiga só com e-mail não
--   entra por aqui: é decisão do dono do produto;
-- * não examina o conteúdo do PDF além do cabeçalho: isso é da API.
--
-- ROLLBACK
-- Desligar `flag_precos_cotacao_externa` fecha tudo, sem tocar em dado. A
-- imagem anterior com o banco novo responde "indisponível" (a função antiga
-- não existe mais): falha fechada. Desfazer o esquema só com as tabelas
-- vazias: supabase/rollback/20261229030000_cotacao_externa_proposta_assinada.sql

alter table public.cotacao_convites
  add column if not exists origem text not null default 'convite'
    check (origem in ('convite', 'manual'));

alter table public.cotacao_respostas
  add column if not exists cargo text check (char_length(cargo) <= 120),
  add column if not exists email text check (char_length(email) <= 200),
  add column if not exists telefone text check (char_length(telefone) <= 40),
  add column if not exists condicoes text check (char_length(condicoes) <= 1000),
  add column if not exists confirmado_em timestamptz,
  -- a data do documento, quando não chegou pelo portal
  add column if not exists data_proposta date;

-- `not valid`: vale para toda linha nova sem reprovar histórico, se houver.
alter table public.cotacao_respostas
  add constraint cotacao_respostas_pdf_obrigatorio
    check (anexo is not null and pg_catalog.substr(anexo, 1, 5) = '\x255044462d'::bytea)
    not valid;

-- O motivo deixa de ser exigido; autor e horário continuam.
do $$
declare v_nome text;
begin
  select conname into strict v_nome from pg_constraint
   where conrelid = 'public.cotacao_resposta_itens'::regclass and contype = 'c'
     and pg_get_constraintdef(oid) like '%motivo%';
  execute format('alter table public.cotacao_resposta_itens drop constraint %I', v_nome);
end
$$;
alter table public.cotacao_resposta_itens
  add constraint cotacao_resposta_itens_decisao_com_autor
    check ((decisao = 'pendente') = (decidido_em is null)
           and (decisao = 'pendente') = (decidido_por is null)
           and char_length(motivo) <= 1000);

create table if not exists public.cotacao_conferencias (
  id uuid primary key default gen_random_uuid(),
  resposta_id uuid not null references public.cotacao_respostas (id),
  tenant_id uuid not null references public.tenants (id),
  criado_em timestamptz not null default now(),
  autor uuid not null,
  -- o que a pessoa VIU no PDF; nenhum valor significa "verificada"
  assinatura text not null
    check (assinatura in ('manuscrita', 'digital_nao_validada', 'nao_localizada')),
  observacao text check (char_length(observacao) <= 1000),
  -- o documento conferido, para a conferência não valer por outro
  anexo_sha256 text not null check (anexo_sha256 ~ '^[0-9a-f]{64}$')
);
create index if not exists cotacao_conferencias_resposta_idx
  on public.cotacao_conferencias (resposta_id, criado_em desc);

alter table public.cotacao_conferencias enable row level security;
revoke all on public.cotacao_conferencias from public, anon, authenticated, service_role;
create policy cotacao_conferencias_le on public.cotacao_conferencias
  for select to authenticated
  using (exists (select 1 from public.cotacao_respostas r
                  where r.id = cotacao_conferencias.resposta_id));
grant select on public.cotacao_conferencias to authenticated;

grant select (origem) on public.cotacao_convites to authenticated;
grant select (cargo, email, telefone, condicoes, confirmado_em, data_proposta)
  on public.cotacao_respostas to authenticated;

-- ---------------------------------------------------------------
-- Gravação, uma só para o portal e para o registro manual
-- ---------------------------------------------------------------
create or replace function public.cotacao_resposta_gravar(
  p_convite uuid, p_tenant uuid, p_chave uuid, p_respondente text, p_contato jsonb,
  p_condicoes text, p_confirmado boolean, p_data date, p_prefixo text, p_itens jsonb,
  p_anexo_nome text, p_anexo bytea)
returns public.cotacao_respostas language plpgsql security definer set search_path = '' as $$
declare r public.cotacao_respostas%rowtype;
begin
  insert into public.cotacao_respostas (convite_id, tenant_id, chave, respondente, cargo, email, telefone,
      condicoes, confirmado_em, data_proposta, protocolo, anexo_nome, anexo_sha256, anexo_bytes, anexo)
    values (p_convite, p_tenant, p_chave, btrim(p_respondente),
      nullif(btrim(p_contato ->> 'cargo'), ''), nullif(btrim(p_contato ->> 'email'), ''),
      nullif(btrim(p_contato ->> 'telefone'), ''),
      nullif(btrim(p_condicoes), ''), case when p_confirmado then now() end, p_data,
      p_prefixo || '-' || pg_catalog.to_char(now() at time zone 'America/Belem', 'YYYYMMDD') || '-'
        || upper(pg_catalog.substr(pg_catalog.replace(gen_random_uuid()::text, '-', ''), 1, 12)),
      pg_catalog.left(coalesce(nullif(btrim(p_anexo_nome), ''), 'proposta.pdf'), 120),
      pg_catalog.encode(pg_catalog.sha256(p_anexo), 'hex'), pg_catalog.octet_length(p_anexo), p_anexo)
    returning * into r;
  -- item de fora do convite não casa com a chave estrangeira e derruba tudo
  insert into public.cotacao_resposta_itens (resposta_id, convite_id, item_id, tenant_id,
      valor_unitario, unidade, valida_ate, marca, observacao)
    select r.id, p_convite, x.item_id, p_tenant, x.valor_unitario, btrim(x.unidade), x.valida_ate,
           nullif(btrim(x.marca), ''), nullif(btrim(x.observacao), '')
      from pg_catalog.jsonb_to_recordset(p_itens) as x(item_id uuid, valor_unitario numeric,
             unidade text, valida_ate date, marca text, observacao text);
  return r;
end $$;

-- O que falta numa proposta, em uma palavra; nulo quando está completa.
create or replace function public.cotacao_proposta_defeito(
  p_chave uuid, p_respondente text, p_contato jsonb, p_condicoes text, p_itens jsonb,
  p_anexo_base64 text, p_desde date)
returns text language plpgsql stable set search_path = '' as $$
begin
  if p_chave is null or pg_catalog.jsonb_typeof(p_itens) is distinct from 'array'
     or pg_catalog.jsonb_array_length(p_itens) not between 1 and 300
     or char_length(btrim(coalesce(p_respondente, ''))) not between 3 and 200
     or char_length(coalesce(p_contato ->> 'cargo', '')) > 120
     or char_length(coalesce(p_contato ->> 'email', '')) > 200
     or char_length(coalesce(p_contato ->> 'telefone', '')) > 40
     or char_length(coalesce(p_condicoes, '')) > 1000
     or char_length(coalesce(p_anexo_base64, '')) > 7200000 then
    return 'dados';
  end if;
  if exists (select 1 from pg_catalog.jsonb_to_recordset(p_itens) as x(valida_ate date)
              where x.valida_ate is null or x.valida_ate < p_desde
                 or x.valida_ate > p_desde + 366) then
    return 'validade';
  end if;
  if pg_catalog.substr(pg_catalog.decode(coalesce(p_anexo_base64, ''), 'base64'), 1, 5)
     is distinct from '\x255044462d'::bytea then
    return 'pdf';
  end if;
  return null;
end $$;

-- ---------------------------------------------------------------
-- O FORNECEDOR (anon), só com o segredo
-- ---------------------------------------------------------------
drop function public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, text);
create function public.cotacao_externa_responder(
  p_segredo text, p_chave uuid, p_cnpj text, p_respondente text, p_contato jsonb,
  p_condicoes text, p_confirmado boolean, p_itens jsonb, p_anexo_nome text, p_anexo_base64 text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  c public.cotacao_convites%rowtype;
  r public.cotacao_respostas%rowtype;
  v_defeito text;
begin
  if not public.cotacao_externa_ligada() then
    return pg_catalog.jsonb_build_object('estado', 'indisponivel');
  end if;
  -- a trava é o que faz dois envios simultâneos virarem um
  select * into c from public.cotacao_convites
   where segredo_sha256 = pg_catalog.encode(
     pg_catalog.sha256(pg_catalog.convert_to(coalesce(p_segredo, ''), 'UTF8')), 'hex')
     and origem = 'convite'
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
  if p_confirmado is not true then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'confirmacao');
  end if;
  if char_length(btrim(coalesce(p_contato ->> 'cargo', ''))) < 2
     or coalesce(p_contato ->> 'email', '') !~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$' then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'dados');
  end if;
  v_defeito := public.cotacao_proposta_defeito(p_chave, p_respondente, p_contato, p_condicoes,
                                               p_itens, p_anexo_base64, current_date);
  if v_defeito is not null then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', v_defeito);
  end if;
  r := public.cotacao_resposta_gravar(c.id, c.tenant_id, p_chave, p_respondente, p_contato,
         p_condicoes, true, null, 'CE', p_itens, p_anexo_nome,
         pg_catalog.decode(p_anexo_base64, 'base64'));
  return pg_catalog.jsonb_build_object('estado', 'recebido', 'protocolo', r.protocolo,
                                       'recebida_em', r.recebida_em);
end $$;

-- ---------------------------------------------------------------
-- O SERVIDOR
-- ---------------------------------------------------------------
create or replace function public.cotacao_manual_registrar(
  p_pesquisa uuid, p_chave uuid, p_fornecedor text, p_cnpj text, p_origem text,
  p_justificativa text, p_data date, p_respondente text, p_contato jsonb, p_condicoes text,
  p_itens jsonb, p_anexo_nome text, p_anexo_base64 text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  v_s public.pesquisas_preco%rowtype;
  r public.cotacao_respostas%rowtype;
  v_defeito text;
  v_anexo bytea;
  v_convite uuid;
  v_n integer;
begin
  -- a trava da pesquisa serializa o clique repetido e o mesmo PDF duas vezes
  select * into v_s from public.pesquisas_preco where id = p_pesquisa for update;
  if not found or public.pode_escrever_pesquisa_preco(v_s.tenant_id, v_s.auth_user_id) is not true then
    raise exception 'pesquisa inexistente ou fora do acesso' using errcode = '42501';
  end if;
  if not public.cotacao_externa_ligada() then
    raise exception 'cotação externa desligada' using errcode = '42501';
  end if;
  if v_s.estado in ('applied', 'archived') then
    raise exception 'pesquisa aplicada ou arquivada não recebe cotação' using errcode = '22023';
  end if;
  select x.* into r from public.cotacao_respostas x
    join public.cotacao_convites c on c.id = x.convite_id
   where c.pesquisa_id = v_s.id and c.origem = 'manual' and x.chave = p_chave;
  if found then
    return pg_catalog.jsonb_build_object('estado', 'registrada', 'protocolo', r.protocolo,
                                         'convite_id', r.convite_id);
  end if;
  if p_data is null or p_data > current_date then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'data');
  end if;
  v_defeito := public.cotacao_proposta_defeito(p_chave, p_respondente, p_contato, p_condicoes,
                                               p_itens, p_anexo_base64, p_data);
  if v_defeito is not null then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', v_defeito);
  end if;
  v_anexo := pg_catalog.decode(p_anexo_base64, 'base64');
  -- o mesmo PDF, ou a mesma empresa no mesmo item sem ter sido recusada:
  -- contaria duas vezes na cesta
  select x.convite_id into v_convite from public.cotacao_respostas x
    join public.cotacao_convites c on c.id = x.convite_id
   where c.pesquisa_id = v_s.id and c.cnpj = p_cnpj
     and (x.anexo_sha256 = pg_catalog.encode(pg_catalog.sha256(v_anexo), 'hex')
          or exists (select 1 from public.cotacao_resposta_itens ri
                      where ri.resposta_id = x.id and ri.decisao <> 'recusada'
                        and ri.item_id in (select y.item_id
                              from pg_catalog.jsonb_to_recordset(p_itens) as y(item_id uuid))))
   order by x.recebida_em desc limit 1;
  if found then
    return pg_catalog.jsonb_build_object('estado', 'recusado', 'erro', 'duplicada',
                                         'convite_id', v_convite);
  end if;
  insert into public.cotacao_convites (tenant_id, pesquisa_id, criado_por, origem, fornecedor, cnpj,
      solicitacao, justificativa, segredo_sha256, expira_em)
    values (v_s.tenant_id, v_s.id, auth.uid(), 'manual', btrim(p_fornecedor), p_cnpj,
      btrim(p_origem), btrim(p_justificativa),
      -- sem endereço: um hash que ninguém conhece a origem
      pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
        gen_random_uuid()::text || gen_random_uuid()::text, 'UTF8')), 'hex'),
      now() + interval '1 minute')
    returning id into v_convite;
  insert into public.cotacao_convite_itens (convite_id, item_id, tenant_id, numero, descricao,
      unidade, quantidade)
    select v_convite, i.id, i.tenant_id, i.numero, i.descricao, coalesce(i.unidade, ''), i.quantidade
      from public.pesquisa_preco_itens i
     where i.pesquisa_id = v_s.id and i.tenant_id = v_s.tenant_id and i.removido_em is null
       and i.id in (select x.item_id from pg_catalog.jsonb_to_recordset(p_itens) as x(item_id uuid));
  get diagnostics v_n = row_count;
  if v_n <> pg_catalog.jsonb_array_length(p_itens) then
    raise exception 'há item que não é desta pesquisa ou está repetido' using errcode = '22023';
  end if;
  r := public.cotacao_resposta_gravar(v_convite, v_s.tenant_id, p_chave, p_respondente, p_contato,
         p_condicoes, false, p_data, 'CM', p_itens, p_anexo_nome, v_anexo);
  return pg_catalog.jsonb_build_object('estado', 'registrada', 'protocolo', r.protocolo,
                                       'convite_id', v_convite);
end $$;

create or replace function public.cotacao_resposta_conferir(
  p_resposta uuid, p_assinatura text, p_observacao text, p_anexo_sha256 text)
returns uuid language plpgsql security definer set search_path = '' as $$
declare
  v_id uuid;
  v_tenant uuid;
begin
  select r.tenant_id into v_tenant from public.cotacao_respostas r
    join public.cotacao_convites c on c.id = r.convite_id
    join public.pesquisas_preco s on s.id = c.pesquisa_id
   where r.id = p_resposta and r.anexo_sha256 = p_anexo_sha256
     and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id);
  if not found then
    raise exception 'proposta inexistente ou fora do acesso' using errcode = '42501';
  end if;
  insert into public.cotacao_conferencias (resposta_id, tenant_id, autor, assinatura, observacao,
      anexo_sha256)
    values (p_resposta, v_tenant, auth.uid(), p_assinatura, nullif(btrim(p_observacao), ''),
      p_anexo_sha256)
    returning id into v_id;
  return v_id;
end $$;

-- Como a da 0068, sem exigir motivo; aceitar exige a conferência deste PDF, com
-- assinatura localizada.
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
  if p_decisao is null or p_decisao not in ('aceita', 'recusada')
     or char_length(coalesce(p_motivo, '')) > 1000 then
    raise exception 'decisão inválida' using errcode = '22023';
  end if;
  if p_decisao = 'aceita' and coalesce((
      select f.assinatura from public.cotacao_conferencias f
        join public.cotacao_respostas r on r.id = f.resposta_id and r.anexo_sha256 = f.anexo_sha256
       where f.resposta_id = v.resposta_id
       order by f.criado_em desc, f.id desc limit 1), 'nao_localizada') = 'nao_localizada' then
    raise exception 'aceite sem conferência da proposta assinada' using errcode = '22023';
  end if;
  if p_decisao = 'aceita' and not exists (
      select 1 from public.pesquisa_preco_referencias r
       where r.item_id = v.item_id and r.tenant_id = v.tenant_id
         and r.fonte_id = 'cotacao_direta' and r.id_externo = p_referencia) then
    raise exception 'a referência aceita não está no item' using errcode = '22023';
  end if;
  update public.cotacao_resposta_itens
     set decisao = p_decisao, motivo = nullif(btrim(p_motivo), ''), decidido_por = auth.uid(),
         decidido_em = now()
   where id = v.id;
  return true;
end $$;

-- O PDF original só sai para quem pode ALTERAR a pesquisa (a 0068 o entregava
-- a quem a lê). Os preços e a decisão continuam visíveis a quem lê.
create or replace function public.cotacao_resposta_anexo(p_resposta uuid)
returns text language sql stable security definer set search_path = '' as $$
  select pg_catalog.encode(r.anexo, 'base64')
    from public.cotacao_respostas r
    join public.cotacao_convites c on c.id = r.convite_id
    join public.pesquisas_preco s on s.id = c.pesquisa_id
   where r.id = p_resposta
     and public.pode_escrever_pesquisa_preco(s.tenant_id, s.auth_user_id)
$$;

-- ---------------------------------------------------------------
-- EXECUTE, função por função
-- ---------------------------------------------------------------
revoke all on function
  public.cotacao_resposta_gravar(uuid, uuid, uuid, text, jsonb, text, boolean, date, text, jsonb, text, bytea),
  public.cotacao_proposta_defeito(uuid, text, jsonb, text, jsonb, text, date),
  public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, boolean, jsonb, text, text),
  public.cotacao_manual_registrar(uuid, uuid, text, text, text, text, date, text, jsonb, text, jsonb, text, text),
  public.cotacao_resposta_conferir(uuid, text, text, text),
  public.cotacao_resposta_decidir(uuid, text, text, text)
  from public, anon, authenticated, service_role;
grant execute on function
  public.cotacao_manual_registrar(uuid, uuid, text, text, text, text, date, text, jsonb, text, jsonb, text, text),
  public.cotacao_resposta_conferir(uuid, text, text, text),
  public.cotacao_resposta_decidir(uuid, text, text, text)
  to authenticated;
grant execute on function
  public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, boolean, jsonb, text, text)
  to anon;

notify pgrst, 'reload schema';

-- ---------------------------------------------------------------
-- Conferência
-- ---------------------------------------------------------------
do $$
declare faltou text;
begin
  select string_agg(p.papel || ' ' || g.priv, ', ') into faltou
    from (values ('anon'), ('authenticated'), ('service_role')) p(papel)
    cross join (values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE')) g(priv)
   where has_table_privilege(p.papel, 'public.cotacao_conferencias', g.priv)
     and not (p.papel = 'authenticated' and g.priv = 'SELECT');
  if faltou is null and has_column_privilege('authenticated', 'public.cotacao_respostas', 'anexo', 'SELECT') then
    faltou := 'anexo legível pela tabela';
  end if;
  if faltou is null then
    select string_agg(f.oid::regprocedure::text, ', ') into faltou
      from pg_proc f where f.pronamespace = 'public'::regnamespace and f.proname like 'cotacao\_%'
       and ((has_function_privilege('anon', f.oid, 'execute')
             and f.proname not in ('cotacao_externa_abrir', 'cotacao_externa_responder'))
         or (has_function_privilege('authenticated', f.oid, 'execute')
             and f.proname in ('cotacao_resposta_gravar', 'cotacao_proposta_defeito')));
  end if;
  if faltou is null and (select count(*) from pg_proc f
        where f.pronamespace = 'public'::regnamespace and f.proname = 'cotacao_externa_responder') <> 1 then
    faltou := 'a função que aceita resposta sem PDF continua de pé';
  end if;
  if faltou is null and not (select relrowsecurity from pg_class
                              where oid = 'public.cotacao_conferencias'::regclass) then
    faltou := 'conferências sem RLS';
  end if;
  if faltou is not null then
    raise exception 'A migração da proposta assinada não cumpriu o que afirma: %', faltou;
  end if;
end
$$;
