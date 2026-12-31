-- ##  0070 — evento `cabecalho_editado` na trilha da pesquisa de preços
-- ##
-- ##  O que faz: recria o CHECK de `pesquisa_preco_eventos.tipo` com os 20
-- ##  tipos da 0029 INTACTOS mais `cabecalho_editado`. Não muda política,
-- ##  grant, gatilho, coluna nem dado.
-- ##
-- ##  ESTADO: APLICADA em produção em 31/12/2026 ~15:35 UTC, com o nome
-- ##  `m0070_evento_cabecalho_editado`, ANTES da imagem que edita data-base e
-- ##  responsável. Medido: o CHECK de produção tinha exatamente os 20 tipos da
-- ##  0029 (nenhuma migração posterior o mexeu); depois, 21 e validado;
-- ##  14.928 eventos antes e depois; 2 políticas intactas.
--
-- ## Por quê
--
-- A tela passa a corrigir a data-base e o responsável de uma cotação já
-- criada, e quem audita precisa ver quem mudou, de quê para quê. Nenhum tipo
-- existente descreve isso: `item_editado` é de item.
--
-- ## O que NÃO resolve
--
--   * edição feita direto no banco continua sem evento — foi o caso da
--     data-base preenchida em 27/12/2026 na cotação de 383 itens;
--   * sem esta migração a API recusa a edição (503) e desfaz a mudança: nada
--     é gravado sem trilha.
--
-- ## Reversão
--
--   Recriar o CHECK da 0029, e só enquanto não houver evento deste tipo.

alter table public.pesquisa_preco_eventos
  drop constraint if exists pesquisa_preco_eventos_tipo_check;
alter table public.pesquisa_preco_eventos
  add constraint pesquisa_preco_eventos_tipo_check
  check (tipo in ('pesquisa_criada', 'pesquisa_revisada',
                  'busca_iniciada', 'busca_concluida', 'busca_falhou',
                  'referencia_incluida', 'referencia_excluida',
                  'metodo_alterado', 'preco_arbitrado',
                  'item_concluido', 'item_incompleto',
                  'pesquisa_concluida', 'pesquisa_aplicada',
                  'pesquisa_arquivada',
                  'excecao_registrada', 'relatorio_emitido',
                  'busca_registrada', 'item_editado', 'item_removido',
                  'selecao_sugerida',
                  -- 0070
                  'cabecalho_editado'));

do $$
declare
  definicao text;
  tipos integer;
begin
  select pg_get_constraintdef(oid) into definicao from pg_constraint
   where conrelid = 'public.pesquisa_preco_eventos'::regclass
     and conname = 'pesquisa_preco_eventos_tipo_check' and convalidated;
  if definicao is null or position('''cabecalho_editado''' in definicao) = 0 then
    raise exception 'A 0070 não cumpriu o que afirma: CHECK sem cabecalho_editado';
  end if;
  select count(*) into tipos from regexp_matches(definicao, '''[a-z_]+''', 'g');
  if tipos <> 21 then
    raise exception 'A 0070 não cumpriu o que afirma: % de 21 tipos', tipos;
  end if;
end
$$;
