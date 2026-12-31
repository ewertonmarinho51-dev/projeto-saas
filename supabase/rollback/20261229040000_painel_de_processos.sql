-- Desfaz 20261229040000. Voltar a imagem ANTES: a nova filtra por estas
-- funções. Não há dado a perder.
drop function if exists public.processos_painel();
drop function if exists public.processo_situacao(public.processos);
drop function if exists public.processo_etapa(public.processos);
drop function if exists public.processo_titulo(public.processos);
drop function if exists public.processo_aprovados(public.processos);
notify pgrst, 'reload schema';
