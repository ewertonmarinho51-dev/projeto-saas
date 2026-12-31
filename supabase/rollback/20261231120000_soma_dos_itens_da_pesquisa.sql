-- Desfaz 20261231120000. Voltar a imagem ANTES: a nova seleciona este campo.
-- Não há dado a perder.
drop function if exists public.pesquisa_soma_dos_itens(public.pesquisas_preco);
notify pgrst, 'reload schema';
