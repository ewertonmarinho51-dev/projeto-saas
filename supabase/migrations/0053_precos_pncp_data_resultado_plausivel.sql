-- ## 0053 — Índice do PNCP: data de resultado impossível corrigida, com o original preservado
-- ## ESTADO: APLICADA em produção em 29/11/2026 como
-- ##   `m0053_precos_pncp_data_resultado_plausivel`. Medido: 245 linhas corrigidas
-- ##   (135 de 1858, 62 de 1900, 46 de 04/12/2026 — futura —, 1 de 2027, 1 de 8202),
-- ##   todas com `dataInclusao`; 0 impossíveis depois; total (957.457) e vigentes
-- ##   (957.142) inalterados.
--
-- O ACHADO (29/11/2026, produção)
--   199 resultados com `data_resultado` impossível: 135 em 1858-11-17 (uma
--   plataforma), 62 em 1900-01-01 (a data "vazia" de outra), 1 em 8202-01-18 e
--   1 no futuro (2027). O PNCP publica o que as plataformas mandam, e o
--   importador copiava o campo. A data impossível tira o preço da janela de 12
--   meses da cotação (ou o põe nela sem ser) e aparece no relatório.
--
-- O QUE FAZ
--   * coluna `data_resultado_corrigida` (jsonb, nula quando a data publicada é
--     plausível): {"informada": <o que o PNCP publicou>, "usada": <campo>};
--   * nas linhas com data fora de [2015-01-01, hoje + 1 dia]: a data passa a ser
--     a de inclusão do resultado no PNCP (`resultado.dataInclusao`, que não é
--     anterior ao resultado); sem data plausível, fica nula. O `bruto` NÃO muda
--     (ele entra no hash de evidência): o original continua lá;
--   * a regra é a mesma do código (`modelo.data_do_resultado`), que passa a
--     aplicá-la NA ORIGEM — na importação e na leitura pela cotação.
--
-- ROLLBACK
--   update public.precos_pncp_resultados
--      set data_resultado = (data_resultado_corrigida->>'informada')::date,
--          data_resultado_corrigida = null
--    where data_resultado_corrigida is not null;
--   (a coluna pode ficar: nula não muda nada)
--
-- O QUE ESTA MIGRAÇÃO NÃO RESOLVE
--   * a origem continua publicando datas assim: o código corrige na entrada;
--   * resultado com data plausível porém errada (ex.: um ano trocado dentro da
--     faixa) não é detectável por esta regra.

alter table public.precos_pncp_resultados
  add column if not exists data_resultado_corrigida jsonb;

comment on column public.precos_pncp_resultados.data_resultado_corrigida is
  'Data publicada impossível: {"informada", "usada"} (0053). Nula quando a publicada vale.';

with impossiveis as (
  select id_externo,
         bruto->'resultado'->>'dataResultado' as informada,
         case
           when left(bruto->'resultado'->>'dataInclusao', 10) ~ '^\d{4}-\d{2}-\d{2}$'
            and left(bruto->'resultado'->>'dataInclusao', 10)::date
                between date '2015-01-01' and current_date + 1
             then left(bruto->'resultado'->>'dataInclusao', 10)::date
         end as inclusao
    from public.precos_pncp_resultados
   where data_resultado_corrigida is null
     and data_resultado is not null
     and data_resultado not between date '2015-01-01' and current_date + 1
)
update public.precos_pncp_resultados r
   set data_resultado = i.inclusao,
       data_resultado_corrigida = jsonb_build_object(
         'informada', coalesce(i.informada, r.data_resultado::text),
         'usada', case when i.inclusao is null then '' else 'dataInclusao' end)
  from impossiveis i
 where r.id_externo = i.id_externo;

do $$
declare
  faltou text := '';
begin
  if (select count(*) from public.precos_pncp_resultados
       where data_resultado is not null
         and data_resultado not between date '2015-01-01' and current_date + 1) > 0 then
    faltou := faltou || ' sobrou_data_impossivel';
  end if;
  if (select count(*) from public.precos_pncp_resultados
       where data_resultado_corrigida is not null
         and coalesce(data_resultado_corrigida->>'informada', '') = '') > 0 then
    faltou := faltou || ' correcao_sem_original';
  end if;
  if has_column_privilege('authenticated', 'public.precos_pncp_resultados',
                          'data_resultado_corrigida', 'insert, update, references') then
    faltou := faltou || ' authenticated_escreve_a_coluna';
  end if;
  if has_column_privilege('anon', 'public.precos_pncp_resultados',
                          'data_resultado_corrigida', 'select') then
    faltou := faltou || ' anon_le_a_coluna';
  end if;
  if faltou <> '' then
    raise exception 'A 0053 não cumpriu o que afirma:%', faltou;
  end if;
end
$$;
