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

## Ensaio da correção (14/12, só leitura, função temporária `pg_temp`)

Busca em camadas: primeiro as linhas com **todos** os termos; só desce
para "todos menos um", "menos dois"… até o mínimo atual (metade dos
termos) se faltarem linhas para o limite. Cada camada é um OU de
conjunções que o GIN resolve sem visitar as linhas que não servem. Quando
a camada teria mais de 64 combinações, vale a regra antiga para o resto.

Grupos curtos (limite 50, 12 meses, cache quente):

| Grupo | atual | camadas |
|---|---:|---:|
| papel a4 75g branco | 27,9 s | 0,08 s |
| luva procedimento látex descartável | 15,1 s | 0,12 s |
| detergente líquido neutro 500ml | 8,3 s | 0,09 s |
| caneta esferográfica azul escrita | 4,5 s | 0,47 s |

Amostra de 12 itens reais do lote `e7193085` (ordem por md5 do id; termos
= palavras da descrição, até 12, mais longas primeiro, como
`grupos_da_consulta`). Descrições não saem do banco.

| item | termos | atual (ms) | camadas (ms) | linhas atual/nova | em comum |
|---:|---:|---:|---:|---:|---:|
| 1 | 12 | 8.220 | 1.776 | 50/50 | 50 |
| 2 | 11 | 9.228 | 1.219 | 22/22 | 22 |
| 3 | 9 | 4.096 | 398 | 50/50 | 46 |
| 4 | 12 | 2.434 | 545 | 29/29 | 29 |
| 5 | 12 | 9.517 | 1.000 | 50/50 | 45 |
| 6 | 12 | 8.639 | 1.450 | 50/50 | 36 |
| 7 | 8 | 4.953 | 673 | 50/50 | 50 |
| 8 | 10 | 940 | 867 | 50/50 | 50 |
| 9 | 12 | 80 | 885 | 5/5 | 5 |
| 10 | 12 | 8.746 | 946 | 50/50 | 45 |
| 11 | 11 | 6.946 | 1.176 | 50/50 | 50 |
| 12 | 3 | 284 | 42 | 50/50 | 50 |

- Atual: **5/12 acima de 8 s** (teriam falhado em produção), mediana ~7 s.
  Camadas: máximo 1,8 s, mediana ~0,9 s.
- Mesma quantidade de linhas em todos os itens; **95,4%** das linhas em
  comum (478/501). As diferenças são linhas que casam com MAIS termos
  entrando no lugar de linhas que casavam com menos e tinham `ts_rank`
  maior. É mudança de ordenação, não de regra da cesta. Ainda falta provar
  o efeito na cesta (ablação com o motor) antes de ligar.
- O item 9 ficou mais lento (80 → 885 ms), ainda abaixo de 2 s.

## Ablação antes de ligar a flag (14/12/2026)

Outros 12 itens do mesmo lote (posições 13–24 na ordem por md5 do id), janela de 12 meses,
limite 50, as duas funções já em produção, SEM o limite de 8 s (para a atual responder).
Medido nos 10 primeiros resultados, antes da equivalência do app: mediana do valor, CV bruto,
quantos têm a mesma unidade do item e quantos casam com todos os termos.

| Resultado | Itens |
|---|---|
| idênticos nas quatro medidas | 8 de 12 |
| melhor com camadas (unidade igual 4 → 9, todos os termos 0 → 9, CV 71 → 34) | 1 |
| diferença pequena, sem direção (mediana ±, unidade igual ±1–2) | 3 |
| pior em todas as medidas | 0 |

Todos os 24 itens devolveram 50 linhas nas duas funções. Conclusão: a ordem por camada não
piora a matéria-prima da cesta na amostra; o ganho real é a busca responder (5/12 itens da
primeira amostra passavam de 8 s e ficavam sem a fonte). A cesta continua montada pelas
regras de sempre (≥3 preços, CV < 25%, teto 5, revisão humana).
