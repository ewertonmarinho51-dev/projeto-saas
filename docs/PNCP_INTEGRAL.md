# PNCP integral — importação nacional contínua

Serviço que alimenta o índice de preços do PNCP (0042) com todo o país,
por uma fila durável (0045), com o ano da cotação primeiro e o histórico
atrás. Código: `src/precos/pncp_integral.py`. Operação no VPS:
`implantacao/importador_pncp.sh`.

## Estados — não confunda

| Estado | O que significa | Como se prova |
|---|---|---|
| implementado | código e migração no `main` | PR mesclado |
| testado | provas verdes (sem rede e PostgreSQL no CI) | `tests/test_pncp_integral.py`, `tests/test_migracao_0045.py` |
| implantado | 0045 aplicada e `importador-pncp` rodando no SHA de produção | `importador_pncp.sh status` |
| carga em andamento | partições lidas crescendo entre duas medições | `status` duas vezes, com intervalo |
| ano da cotação concluído | todas as partições `recente` lidas **e** reconciliadas | `status` + `reconciliar` |
| histórico concluído | idem para `historico`, com falhas e quarentena listadas | idem |

Fila vazia não é "tudo importado"; contagem bruta não é cobertura.

## Duas fontes, uma conferência

| Fonte | Cobre | Custo medido (13/11/2026) |
|---|---|---|
| `comprasgov_lote` — API de Dados Abertos do Compras.gov | quem conduz a licitação no Compras.gov (27 UFs) | ~11 mil resultados/dia útil; ~25 páginas + 2 chamadas por contratação; dia útil ≈ 25 min a 2 req/s; o ano ≈ 4 dias |
| `pncp_descoberta` → `pncp_contratacao` — API do PNCP | todos os demais publicadores (BLL, Licitanet, Portal de Compras Públicas…) | ~1 chamada por resultado; out/2026: ~118 mil contratações publicadas no PNCP |

A base em lote **não** tem Careaçu/MG, Dom Pedro/MA nem Santa Helena de
Goiás/GO — vêm pelo PNCP item a item. Validado na fonte real: Careaçu,
39 itens, 38 gravados, item 2 a R$ 12.300,00, 40 chamadas.

As duas passam pela mesma `pncp_indice.linha_do_resultado` (item
homologado, sem julgamento por desconto, pessoa física sem nome nem
documento, total coerente) e pela mesma chave `controle#item#sequencial`:
a mesma compra vista pelos dois caminhos conta uma vez.

## ETA honesto

Medido: ~1 chamada útil por resultado no PNCP. Fora a fatia do
Compras.gov, um mês de publicações custa da ordem de 0,75 a 1 milhão de
chamadas. A 1 req/s, o ano da cotação leva ~4 meses; a 2 req/s, ~2 meses.
O Compras.gov em lote fecha o ano em ~4 dias. O histórico mais antigo
vem depois (prioridade 10.000+). Velocidade é limitada pela fonte, não
por nós: subir o orçamento sem medir 429 só piora.

## Fila (0045)

- Partição: um dia (`comprasgov_lote`), uma modalidade num dia
  (`pncp_descoberta`, ex.: `6:2026-10-29`), uma contratação
  (`pncp_contratacao`, cabeçalho no checkpoint).
- Reserva com `FOR UPDATE SKIP LOCKED`, lease de 10 min com heartbeat, só
  o token confirma; lease vencido volta à fila com outro token.
- `concluida` é final. O que precisa ser relido volta `pendente` com data
  futura e `checkpoint.lido_em`. Releitura SOBREPOSTA: os últimos 3 dias
  todo dia (mesmo com resultado), semanal no mês, 60 dias no ano; o
  histórico não volta; contratação só volta com item sem homologação.
- O dia lido com falta (menos únicas que o declarado depois de 3
  passadas) **grava o que veio** e vira `parcial` com `faltantes` nos
  totais — nunca `concluida`, nunca descartado. Medido em 14/11/2026: a
  regra antiga jogava fora 9.599 de 9.695 e nada entrava.
- Rede caindo no meio grava o lido e guarda a retomada no checkpoint
  (`compra_feita_ate`, `item_feito_ate`); a tentativa seguinte continua
  dali. O cliente tenta 3 vezes o 429/5xx respeitando `Retry-After`.
- Gravação recusada pelo banco vira erro da tarefa (`gravação: ...`) e
  `falhas_gravacao` nos totais; exceção inesperada volta a tarefa com
  `inesperado: ...` — a pista não morre calada.

## Dia parcial do Compras.gov e recuperação dirigida (v5, 03/12/2026)

Autorizado pelo dono em 03/12/2026. Medido antes: 34 dias em `falha` por
1 a 50 resultados ausentes em 6 a 11 mil; a falta vinha de COMPRAS (cabeçalho
ou itens ausentes na fonte, ou 400 numa compra), não da paginação; cada nova
tentativa relia o dia inteiro (~500–1.000 chamadas) e voltava em minutos, na
frente dos 1.235 dias ainda não lidos.

- O dia grava todo resultado válido e registra `esperados`, `recebidos`,
  `validados`, `faltantes`, `cobertura` e `compras_faltantes` (id → motivo).
- Com falta, fica `parcial` — nunca `concluida`, nunca `falha` por isso — com
  `erro` "parcial: faltaram X de Y (cobertura …; recuperação n/6)".
- Recuperação dirigida: as linhas das compras que faltaram (sem dado de pessoa
  física) vão para o checkpoint (`recuperar`, até 2.000 linhas) e a tentativa
  seguinte lê SÓ essas compras (2 chamadas cada), sem reler o dia. Falta da
  paginação, ou maior que o teto, relê o dia. Espera: 6 h, 12 h, 1 d, 2 d,
  4 d, 7 d; esgotada, 30 d — continua `parcial`. A chave do índice deduplica.
- 400 numa compra é recusa do pedido: a compra vira falta com o corpo da
  resposta e o dia segue; 400 na página do dia espera 6 h. 429 nunca vira
  `falha`: respeita o `Retry-After` e espera crescente.
- O limitador volta 20% por sucesso (antes, à metade: o Compras.gov oscilava
  entre 429 e o ritmo cheio) e a madrugada não dobra o ritmo do Compras.gov.

## Três grupos de executores (v5)

| Grupo | Executores | Orçamento |
|---|---|---|
| `comprasgov_lote` | 3 | 2 req/s do host (fixo, sem dobro noturno) |
| `pncp_contratacao` | `--concorrencia` (até 12), teto vivo em `precos_pncp_controle.concorrencia` | `req_por_s` do controle × regulador |
| `pncp_descoberta` | 1 | teto próprio de 0,5 req/s, dentro do mesmo orçamento do host |

Por que a descoberta crescia mais que a leitura: uma página de descoberta
traz 50 contratações; cada contratação custa ~6,6 chamadas (itens, contagem e
um pedido por item homologado). Na mesma pista e pela mesma prioridade, a
descoberta enchia a fila (78 mil → 182 mil pendentes entre 30/11 e 03/12).
Agora ela tem um executor e um teto, e as contratações têm os demais. Sem item
homologado, a contratação não pede a contagem (38% das lidas, ~6% das chamadas).

## Escala, recusas rastreáveis e coberturas (v6, 0060)

- **Até 32 executores** nas contratações. O processo abre as threads
  (`CONCORRENCIA`, padrão 32, `--memory 1g`); quantas TRABALHAM decide
  `precos_pncp_controle.concorrencia` (1–32), lido a cada minuto. As
  proteções do regulador continuam acima disso: disco do banco (pausa a
  85% de `LIMITE_DISCO_GB`), conexões, consultas longas, bloqueios,
  latência do banco, cotação viva, timeouts de gravação, CPU e memória do
  VPS (1 executor) e rajada de 429 por host.
- Medido em 03/12/2026 (v5, 8 executores, 8 req/s): 6,8 req/s efetivos no
  PNCP, 420 s de espera no limitador contra 3.330 s de requisição — os
  executores estavam saturados pela latência (~1,16 s/chamada). Ritmo do
  PNCP ≈ executores ÷ latência, até o `req_por_s` do controle.
- **Ritmo do Compras.gov pelo controle**: `req_por_s_lote` (0,1–10; nulo =
  `--req-por-s-lote`), sem reiniciar. Nunca dobra de madrugada.
- **Recusa rastreável** (`precos_pncp_recusas`): cada registro do
  Compras.gov recusado pela validação ou que faltou na fonte ganha uma
  linha — `registro` (`idCompraItem:sequencial`), contratação, item,
  motivo estável, detalhe com o dado da fonte que causou a recusa
  (`situacao do item na fonte: '1'`, critério de julgamento, erro da
  fonte), tarefa e versão. Chave única `(fonte, registro, motivo)`: reler
  o dia só atualiza `ultima_em`. Sem dado de fornecedor. Falha ao
  registrar nunca derruba o preço: conta em `falhas_registro_recusa`.
- **Três coberturas** nos totais do dia: `cobertura_compras` (compras
  lidas ÷ compras do dia), `cobertura_itens` (resultados lidos ÷
  declarados pela fonte) e `precos_validos` / `taxa_validos` (o que virou
  preço, e a fração do lido). `cobertura` continua = `cobertura_itens`.

Rampa em produção: `update precos_pncp_controle set concorrencia = N` (12 →
16 → 24 → 32) e `req_por_s` junto; medir 15 min por degrau pela contagem de
`precos_pncp_resultados` e pelos `tempos` das tarefas; voltar um degrau se
aparecer 429 em rajada, latência do banco > 1,5 s ou gravação lenta.

## Controle adaptativo e conexão persistente (v7, 03/12/2026)

**O achado.** Produção, v6, 16 executores, VPS de 1 vCPU: o regulador ia de
16 executores a 1 (`banco_lento`, `cpu_host 2.43/cpu`, fator 0,3) e voltava a
cada minuto. O profiling (`scripts/perfil_importador.py`) mostrou de onde
vinha a CPU:

| Operação (CPU, máquina de desenvolvimento) | ms |
|---|---|
| transformar + validar + hash + serializar **um preço** | 0,32 |
| serialização do lote para o banco, por preço | 0,03 |
| **uma chamada HTTPS com `urlopen`** (contexto TLS + aperto de mão) | **41,7** |
| só criar o contexto TLS | 26–28 |
| uma chamada HTTPS na conexão viva | 3–6 |

A ~7 chamadas/s, o TLS refeito a cada chamada consumia a vCPU; JSON,
validação e gravação somados ficam abaixo de 1%. Gravação em lote entre
contratações foi avaliada e **não** feita: ~4 idas ao banco por contratação,
na conexão viva do cliente do Supabase, ~1% da CPU.

**Conexão persistente.** `_abrir` mantém UMA conexão por thread e por host
(`http.client`, que não é seguro entre threads) e UM contexto TLS por
processo. Conexão que o servidor fechou é refeita uma vez (GET é
idempotente); `Connection: close` é respeitado; redirecionamento seguido até
3 vezes; erro de rede continua `FalhaTransitoria`.

**Concorrência adaptativa** (`Adaptativo`, ligado por padrão; `--sem-adaptativo`
volta ao regulador de antes):

- CPU do host por `/proc/stat` (fração ocupada desde a amostra anterior;
  `steal` conta como ocupada), amostrada a cada 30 s, em média móvel
  exponencial (α 0,3). A carga média de 1 min, atrasada e contando thread
  em espera de rede, só decide a saturação GRAVE.
- Histerese: média acima de 85% desce; abaixo de 70% pode subir; entre os
  dois mantém.
- Intervalo mínimo: desce depois de 90 s do último ajuste; sobe depois de
  300 s, que é a janela que mede a vazão do nível.
- Passos: desce ×0,75 (pelo menos 1); sobe de 1 em 1. Começa na metade do
  teto. O nível que estourou a CPU não é retentado por 30 min.
- Busca da vazão máxima: cada janela mede **preços novos por hora** (linha
  nova no índice, `INCORPORADAS`; atualização e repetição não contam) no
  nível. Se subir um nível rendeu menos que o de baixo (tolerância 5%),
  volta e fica no melhor por 30 min. O log `adaptativo` traz nível, CPU
  média, `vazao_por_nivel` e `melhor`.
- Pressão moderada do banco (latência > 1,5 s, gravação lenta, conexões,
  consultas longas, bloqueios, timeouts de gravação, memória < 8%) desce um
  passo por intervalo, não derruba a 1, e não corta o ritmo.
- Cotação de usuário viva continua com 1 executor (regra de produto).
- **Crítico pausa na hora** (0 executores, sem esperar intervalo): disco do
  banco a 85% do limite, disco local < 1 GB, banco sem resposta ou com
  latência > 4 s, 3 timeouts de gravação em 10 min, carga média > 4/CPU,
  memória livre < 3%. Ao voltar, o nível recomeça da metade.
- `precos_pncp_controle.concorrencia` continua sendo o TETO do operador.

**Taxa adaptativa, à parte** (`RitmoAdaptativo`): 429 de uma fonte numa
janela de 60 s desce o ritmo DELA ×0,7 (mínimo 10% do configurado); 120 s
sem 429 sobe 0,1. O 429 não mexe mais na concorrência. O teto continua
sendo `req_por_s` / `req_por_s_lote` do controle.

**Capacidade do banco** (v7): o limite é **90 GB** desde 19/12/2026
(24 GB em 03/12, 40 GB em 08/12; a carga parou em 17/12 na pausa de 34 GB)
(`LIMITE_DISCO_PADRAO_GB`, o mesmo do script); a pausa vem a 85% (76,5 GB).
O plano Pro inclui 8 GB e cobra o excedente por GB-mês; a organização está
em `tier_payg` (sem teto de gasto), então o disco cresce sozinho — a pausa
do importador é o teto financeiro. `AlertaCapacidade` avisa no log
(`alerta_capacidade`) a 60%, 70% e 80% do limite e quando a pausa, no ritmo
de crescimento das últimas até 6 h, está a menos de 48 h. Normalização do
`bruto`: `docs/PNCP_BRUTO_NORMALIZACAO.md`.

## Pistas e orçamento

- **Duas pistas** no mesmo processo (threads), um limitador por host: a
  do Compras.gov e a do PNCP. O 429 do PNCP dorme só a pista do PNCP.
  Ritmo por host: Compras.gov a 2 req/s (`--req-por-s-lote`, sem 429
  medido); PNCP pelo `req_por_s` de `precos_pncp_controle`. Medido em
  14/11/2026 em dado real: as duas pistas passam metade ou mais do tempo
  na espera do próprio orçamento; transformar e validar custa < 0,1%.
  Um escritor: as duas usam o mesmo `dono` e só o líder reserva.
- **Faixas intercaladas**: prioridade = posição na faixa × passo
  (`recente` 1, `atualizacao` 2, `historico` 4). A cada 7 partições, 4
  do ano da cotação, 2 de publicação fresca (< 30 dias) e 1 do
  histórico. `urgente` (o plano do dia) passa na frente e é pequeno.
- **Plano do dia** (`run --campanha`): o serviço cria sozinho os dois
  últimos dias do lote, a publicação de ontem e as ATUALIZAÇÕES de ontem
  (`/contratacoes/atualizacao`, partição `u:<mod>:<dia>`), que reagendam
  a contratação já lida — correção e resultado tardio entram assim.

## Medição

Cada tarefa grava em `totais`: `recebidos`, `declarados`, `resultados`
(únicos), `faltantes`, `recusadas` por motivo, `inseridas` (linha nova),
`atualizadas` (mesma chave, conteúdo novo), `inalteradas`, `invalidadas`,
`falhas_gravacao` e `tempos` por fase (`espera_s` do limitador,
`requisicao_s`, `transformacao_s`, `validacao_s`, `gravacao_s`). O
gargalo se lê aí. `ritmo --minutos N` soma a janela por fonte, com
inseridas por minuto; o stdout do contêiner tem uma linha JSON por
tarefa. Novos únicos de verdade: a contagem de `precos_pncp_resultados`
entre duas medições (chave primária).

## Medido em produção (14/11/2026, v3 `sha-28e5af645808`)

| Hora (UTC) | Índice | Compras.gov | Outros publicadores (PNCP) |
|---|---|---|---|
| 14:34 | 11.719 | 0 | 11.719 |
| 14:41 | 12.599 | 634 | 11.965 |
| 14:52 | 14.589 | 2.219 | 12.370 |
| 15:03 (depois do `docker restart`) | 16.042 | 3.239 | 12.803 |

- Novos ÚNICOS (chave primária) entre 14:41 e 14:52: 1.990 em 10,6 min
  ≈ 188/min — ~150/min do Compras.gov, ~38/min do PNCP item a item.
- PNCP, 111 contratações: 684 recebidos, 651 inseridos, 0 atualizados,
  0 inalterados, 0 falha de gravação; recusas: 23 cancelado/total
  incoerente, 10 julgamento por desconto. Tempos: requisição 722 s,
  espera do limitador 206 s, gravação 43 s, validação 0,4 s — o gargalo do
  PNCP é a latência da API (~0,76 s/chamada), não o limitador.
- Amostras conferidas na API oficial e pela RPC `precos_pncp_buscar` como
  `authenticated`: ar-condicionado 12.000 BTUs, Jucati/PE (BNC), 12 UNID.
  a R$ 1.690,00 (08/12/2025); lâmpada LED 100 W, Jaú/SP (Compras.gov), 6
  unidades a R$ 74,00 (06/10/2026).
- Reinício (`docker restart`): parada em 1 s, liderança retomada, 11
  tarefas concluídas em 3 min, 16.042 chaves para 16.042 linhas.

### Cobertura e ETA (fila às 14:55)

| Faixa | Compras.gov (dias por ler) | PNCP (contratações por ler) | ETA no ritmo medido |
|---|---|---|---|
| recente (ano da cotação) | 329 de 365 | 1.445 + descobertas de 4.690 partições | Compras.gov ~2–3 semanas; PNCP ~4 meses (~1 milhão de contratações no ano, ~9 mil/dia) |
| atualização (< 30 dias) | — | 6.079 | dias |
| histórico | 1.039 de 1.048 | 7.689 + 14.658 partições | Compras.gov ~2 meses; PNCP: anos sem orçamento maior |

Faixas intercaladas (4:2:1) — o histórico avança desde o 1º dia. ETA é
estimativa grosseira sobre 18 minutos de medição; refaça com `ritmo`.

## Operação (no VPS, `implantacao/importador_pncp.sh`)

```bash
sudo ./importador_pncp.sh subir                       # para o indexador antigo, sobe o novo
sudo ./importador_pncp.sh plano nacional-2026-11 2023-01-01
sudo ./importador_pncp.sh status nacional-2026-11     # JSON por fonte/faixa/estado
sudo ./importador_pncp.sh ritmo 30                    # a janela: inseridas/min, recusas, gargalo
sudo ./importador_pncp.sh logs 50                     # uma linha JSON por tarefa
sudo ./importador_pncp.sh pausar "manutenção do banco"
sudo ./importador_pncp.sh retomar
sudo ./importador_pncp.sh reconciliar nacional-2026-11 2026-10-01 2026-10-31
sudo ./importador_pncp.sh reabrir-falhas nacional-2026-11
sudo ./importador_pncp.sh voltar                      # pausa e religa o indexador antigo
```

Proteções: pausar o backfill se o disco livre do banco cair abaixo de
20% ou a busca dos usuários piorar; o cursor não se perde. Infraestrutura
paga a mais é decisão do dono, com medição.

## O que ainda não está aqui

- descrição de item com nome de pessoa (ex.: inscrição em treinamento)
  segue para a busca, como no coletor antigo — sanitizar é o próximo passo;
- atas, contratos/empenhos e documentos: coletores complementares;
- a atualização é lida só para ONTEM (plano do dia); atualizações de
  dias anteriores à subida do serviço chegam pela releitura por idade.

## Itens sem preço durante a cotação (v9, 27/12/2026)

Antes, com uma cotação rodando, tudo caía a 1 executor e 30% do ritmo — e os
preços dos itens sem preço chegavam depois que a busca acabava. Agora, se há
contratação desses itens na fila (`prioridade <= -10`) e o banco está folgado:

| | regra antiga | com item sem preço na fila |
|---|---|---|
| executores das contratações | 1 | 4 (`--executores-na-cotacao`) |
| ritmo no PNCP | 30% | 70% (o resto fica para a cotação) |
| Compras.gov e descoberta | 1 executor | 1 executor |

Volta sozinho à regra antiga com qualquer sinal de pressão: saúde do banco,
latência, gravação lenta, um timeout de gravação, memória ou CPU acima de 85%.
O 429 continua baixando a taxa. No log, o motivo `itens_sem_preco` mostra
quando está acelerado.

Desligar sem reiniciar: `precos_pncp_controle.concorrencia = 1` (vale para
tudo, também fora da cotação). Só este recurso: `--executores-na-cotacao 1`.
Limite que continua: o portal de BUSCA aceita ~1 descrição por minuto, então
os itens entram na fila nesse passo, qualquer que seja o número de executores.
