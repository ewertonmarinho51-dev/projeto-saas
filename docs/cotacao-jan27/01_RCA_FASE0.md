# Fase 0 — RCA do lote lento e dos itens sem preço (14/12/2026)

Estado: **diagnóstico com evidência**, nenhuma mudança em produção.
Baseline de código: `main` em `b0f1355` (#254). Banco: 0062 e 0063 aplicadas.
Medições feitas por leitura no banco de produção, 14/12/2026 ~13h UTC.

## O que aconteceu

Último lote de cotação: job `e7193085…`, `coleta_precos`, modo automático,
sessão própria, **274 itens**, 12/12 22:24 → 23:05 UTC (**41 min**, ~6,7
itens/min). Terminou `succeeded`, 1 tentativa por item, resultado compacto
de 882 bytes. Não houve job órfão nem perda de item: o "travamento" relatado
foi **lentidão**, não parada.

Desfechos do lote (N = 274):

| Desfecho | n | dos quais o índice PNCP falhou |
|---|---:|---:|
| revisar CV | 111 | 36 |
| revisar similaridade | 53 | 37 |
| sem referência compatível | 39 | **35 (90%)** |
| pronto para revisão | 32 | 7 |
| revisar atípico | 30 | 6 |
| amostra insuficiente | 9 | 4 |
| **total** | **274** | **125 (46%)** |

"Índice falhou" = o item registra *"o índice do PNCP não respondeu agora
(APIError)"* (`PNCPIndice.pesquisar`, `src/precos/pncp_indice.py`): a
chamada à RPC estourou e a fonte principal saiu inteira daquele item.

## Causa primária (H2 confirmada)

`public.precos_pncp_buscar` não cabe mais no tempo limite de **8 s**
(`authenticator.statement_timeout`, vale também para o worker, que entra
pelo PostgREST).

- O índice enxuto `precos_interno.busca` tem **~7,6 milhões** de linhas
  (2025: 2,25 M; 2026: 5,34 M). O banco de 29/11, medido em 0057, tinha
  ~957 mil.
- A RPC filtra pelo OU dos termos raros (GIN), e **para cada linha que
  casa** calcula `ts_rank`, faz uma subconsulta que conta os termos casados
  e ordena tudo. O custo cresce com o número de linhas que casam, não com
  o limite pedido.
- Medido em produção, grupos de termos no formato do produto, janela de
  12 meses, limite 50, cache quente:

| Grupo | tempo |
|---|---:|
| papel a4 75g branco | 27,9 s |
| luva procedimento látex descartável | 15,1 s |
| detergente líquido neutro 500ml | 8,3 s |
| caneta esferográfica azul escrita | 4,5 s |

  Com UF=PA o "papel" levou 27,4 s: a UF não reduz o trabalho, porque o
  filtro vem depois da leitura do GIN.
- `pg_stat_statements` mostra média de 2,9 s e máximo de 7,97 s, mas só
  conta as chamadas que **terminaram**. As canceladas no limite não
  aparecem, e é por isso que o problema ficou escondido.

## Fatores que amplificam

- **Importador concorrente:** ele cedeu, mas devagar. Preços gravados por
  10 min: 22:20 = 2.375; 22:30 = 959; 22:40 = 203; 22:50 = 33. A redução
  levou ~10 a 15 min (a meta do plano é 10 s). Ele volta em 23:10. Fator
  secundário: as buscas de 28 s são lentas mesmo com o importador quieto.
- **Volume do banco:** 29,8 GB (14/12). O teto do importador foi para
  40 GB no #253. A autorização anterior do dono era de 24 GB, então isso
  precisa ser confirmado.
- **Cada falha custa até 8 s de CPU no banco** e devolve zero. Com 4 itens
  em paralelo, o lote paga o tempo limite e ainda perde a referência.

## Hipóteses descartadas ou não confirmadas

- H3 (job órfão, sessão, constraint): **descartada** para este lote
  (`succeeded`, 1 tentativa, resultado de 882 B).
- H4 (tela desatualizada): não verificada; não é necessária para explicar
  os 41 min.
- H5 (cobertura baixa por filtros): existe (111 CV, 53 similaridade), mas
  o maior bloco de "sem referência" (35/39) é falha de fonte, não ausência
  de preço.

## Correção mínima proposta (P0, ainda não feita)

1. Reescrever `precos_pncp_buscar` para limitar o trabalho por chamada
   antes do ranqueamento, com prova de recall contra a versão atual. Exemplos:
   candidatos pelo E dos termos mais raros primeiro, recurso ao OU só se
   faltarem linhas, contagem de termos sem subconsulta por linha, corte de
   candidatos antes do `ts_rank`. Meta: P95 ≤ 2 s com cache quente.
2. Em `PNCPIndice`, distinguir **tempo esgotado** (`57014`) de ausência
   e registrar o item como **consulta parcial**, nunca como "sem
   referência". Retentativa com variante mais restrita.
3. Telemetria: contar as falhas da RPC por lote (hoje só aparecem no
   texto do item).

## Limitações

Sem acesso a logs do worker/API nem à VPS nesta etapa. Tempos medidos como
`postgres` no SQL Editor (sem JWT); o caminho real passa pelo PostgREST,
com o limite de 8 s. Uma rodada por grupo, sem percentis. A distribuição
"antes/depois" exige rodar de novo o mesmo recorte depois da correção.
