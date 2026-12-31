-- Desfaz 20261229030000 e devolve as funções da 0068. Voltar a imagem ANTES.
--
-- RECUSA se houver qualquer proposta, conferência ou registro manual: é
-- trilha do processo e não se apaga por rollback. Nesse caso, desligue
-- `flag_precos_cotacao_externa`, que fecha tudo sem tocar em dado.
begin;
do $$
begin
  if exists (select 1 from public.cotacao_respostas)
     or exists (select 1 from public.cotacao_conferencias)
     or exists (select 1 from public.cotacao_convites where origem = 'manual') then
    raise exception 'há propostas gravadas: desligue a flag em vez de desfazer o esquema';
  end if;
end $$;

drop function if exists public.cotacao_resposta_conferir(uuid, text, text, text);
drop function if exists public.cotacao_manual_registrar(uuid, uuid, text, text, text, text, date, text, jsonb, text, jsonb, text, text);
drop function if exists public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, boolean, jsonb, text, text);
drop function if exists public.cotacao_resposta_gravar(uuid, uuid, uuid, text, jsonb, text, boolean, date, text, jsonb, text, bytea);
drop function if exists public.cotacao_proposta_defeito(uuid, text, jsonb, text, jsonb, text, date);
drop table if exists public.cotacao_conferencias;
alter table public.cotacao_respostas
  drop constraint if exists cotacao_respostas_pdf_obrigatorio,
  drop column if exists cargo, drop column if exists email, drop column if exists telefone,
  drop column if exists condicoes, drop column if exists confirmado_em, drop column if exists data_proposta;
alter table public.cotacao_convites drop column if exists origem;
alter table public.cotacao_resposta_itens
  drop constraint if exists cotacao_resposta_itens_decisao_com_autor;
alter table public.cotacao_resposta_itens add constraint cotacao_resposta_itens_check
  check ((decisao = 'pendente') = (decidido_em is null)
         and (decisao = 'pendente') = (decidido_por is null)
         and (decisao = 'pendente' or char_length(btrim(motivo)) >= 5));

-- As três funções abaixo são as da 0068, sem mudança.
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

revoke all on function public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, text)
  from public, anon, authenticated, service_role;
grant execute on function public.cotacao_externa_responder(text, uuid, text, text, jsonb, text, text) to anon;
notify pgrst, 'reload schema';
commit;
