# Motor de preços v2 — relatório de implementação e verificação

Pacote de engenharia 2.0 (GovConect_Implementacao_Claude_Code_v2), 17/12/2026.
Modelo seguido: `validacao/RELATORIO_MODELO.md` do pacote. Onde não há prova
executada, está escrito **não executado**.

## Estado do trabalho

- **Branch local:** `claude/motor-precos-v2` (sem push, sem PR, sem merge).
- **SHA base (A0):** `c5afa368871c73484daf5a5ee8f3796b15dfb6fc` (origin/main, igual à referência do pacote).
- **SHA avaliado:** o commit deste relatório (o anterior, `47b533e`, tem o motor; este acrescenta o veto na inclusão manual, o adaptador e o relatório). Diferenças: `git diff c5afa368..claude/motor-precos-v2`.
- **Ambiente:** Windows 11, Python 3.11 (`.venv311`), sem rede para o motor e **sem PostgreSQL local** (sem docker, psql ou pg_ctl). Todo ensaio que precisa de banco descartável, RLS, worker real ou carga ficou **não executado**.
- **Produção:** nada foi lido nem escrito em produção. Nenhuma flag foi ligada. Nenhuma migração foi aplicada. O importador em operação não foi tocado. Nenhuma cotação real foi reprocessada.

### Mudança de esquema

- `supabase/migrations/0066_precos_pncp_mudancas_paginadas.sql` é aditiva: só cria a função `precos_pncp_mudancas_pagina`, com keyset em `(visivel_em, id_externo)` e o indicador `continua`. Ela é SECURITY INVOKER, tem search_path vazio e execute só para authenticated e service_role. Traz conferência que falha sozinha. A reversão é um `drop function`.
- Aplicação: **não aplicada** em nenhum banco. O ensaio SQL é **não executado** porque não há PostgreSQL local. A migração está registrada em `scripts/ensaio_local.py`.
- Nada da 0065 nem do mecanismo de retomada foi duplicado.

### Flags novas (todas desligadas; flag ilegível conta como desligada)

| Flag | Efeito quando ligada |
|---|---|
| `precos_sonda_paginada` | A sonda lê as mudanças em páginas por cursor (exige a 0066 e `precos_busca_indice_novos`). |
| `precos_sonda_desconhecido_reabre` | Item com novidade `desconhecido` por cobertura incompleta volta à fila. |
| `precos_motor_sombra` | O motor candidato roda ao lado do oficial e só grava diagnóstico na trilha (`payload.sombra`). |

**O que muda no fluxo oficial sem flag nenhuma.** São correções de integridade:

- origem atômica do valor;
- barreira de apresentação;
- requisitos e veto na equivalência, inclusive na inclusão manual;
- identidade da transação entre portais;
- CV decidido em aritmética racional;
- a sonda devolve um estado estruturado e mantém o booleano antigo. Com as flags desligadas, só `sim` reabre o item, como antes.

**Reversão:** reverter os commits da branch. Não há dado novo persistido além do payload da trilha, que só existe com a sombra ligada.

## Entregas

| Entrega | Falha anterior (A0) | Resultado novo | Prova | Limitação |
|---|---|---|---|---|
| Origem e natureza (`origem.py`) | `homologado or estimado`: o zero virava estimativa rotulada como homologado. `quantidadeResultado or quantidade`. `para_decimal` aceitava NaN, Infinity e booleano. | Decisão atômica por campo. Valor inválido nunca vira estimativa. Quantidade não é substituída. `temResultado` falso é conflito. OR01–OR24 em 24/24. | `tests/test_precos_motor_v2.py`; adaptador, `logs/origem.txt` | Inclusão de estimado com resultado zero pela API (FL16): **não executado** ponta a ponta. |
| Unidade e apresentação (`apresentacao.py`) | `fator_de_conversao` devolvia 1 para siglas iguais sem capacidade. `matching` deduzia "convertida" do preço normalizado. | Política exata, conversível ou indefinida. Fator 1 nunca por conveniência. Revisão ou veto antes da cesta. UNV01–UNV15 em 15/15. | idem; `logs/apresentacao.txt` | O pedido ainda não tem campo de política na tela; sem ele, vale `indefinida`. |
| Equivalência e H24 (`requisitos.py`) | A0 com 48/58 pares no permitido. | 58/58 no permitido, nas quatro leituras (antes e depois de normalizar, manual e releitura) e com triagem ligada e desligada. H24 fica em revisão (adjudicação humana pendente). O veto vale com o mesmo código CATMAT e na inclusão manual. | adaptador, `logs/pares.txt`; `tests/test_gabarito_cestas_producao.py` (H24 documentado) | A releitura é o registro serializado relido, **sem banco**. |
| Identidade, versões e espelhos (`identidade.py`, `busca.fundir_entre_portais`) | Identidade por (compra, fornecedor, PREÇO): dois itens iguais viravam um, e a correção do mesmo item virava dois. | Chave da transação sem preço. Preços divergentes entre portais viram conflito e vão para revisão. Recusa humana preservada. IDV01–IDV10 em 10/10. | idem; `logs/identidade.txt` | Persistência de versões e corte no banco: **não executado**. |
| PNCP, sonda e retomada (`sonda.py`, `cotacoes.sondar_novidade`, 0066) | Booleano: erro e ausência davam o mesmo `False`. Uma página de 20 por relevância. | `sim`, `nao`, `desconhecido` ou `nao_aplicavel`, com grupos, páginas, cursor e motivo. Lista cheia sem continuação não prova fim. PN01–PN16 em 16/16 com canais controlados pela integração real em `cotacoes`. | idem; `logs/sonda.txt` | RPC 0066 contra índice real e PN15 com banco: **não executado**. Variantes aprovadas só entram quando o item traz `_termos_aprovados`. |
| Seleção, empates e CV (`selecao.py`, `estatistica.cv_abaixo_do_limite`) | O CV era decidido com o decimal arredondado. Não havia seletor cego ao preço. | Fluxo de custo mínimo com J = V·L + W·P + R e desempate por ID. 800/800 universos iguais nas 4 execuções (original, inversa, preço rotacionado, enumeração). A sentinela 395 dá `00,03,05,07,10`, J=7832. CV01–CV07 em 7/7 (racional exato). | idem; `logs/selecao.txt`, `logs/cv.txt` | O seletor só roda na **sombra**; a cesta oficial continua com `selecionar_cesta`. Tempo dos 800: ~16 s com o oráculo incluído. |
| Permissões, API e sessão | — | Inclusão manual recusa o veto técnico (`_impedimento_de_inclusao`). A rota já mapeia 428, 409 e 422 (`apps/api/tests/test_cesta_rotas.py`, 16 passed). | API venv | FL11, FL16, FL17, FL18 e FL20 no contrato: **não executado** (RLS e dois entes exigem banco). |
| Tela, reabertura e emissão | — | **não executado** | — | Sem exibição nova em `apps/web` nesta entrega. |
| Carga, ingestão e recuperação | — | **não executado** | — | Sem ambiente de carga. |
| Isolamento e reversão | — | A sombra trabalha sobre cópias profundas. Falha dela nunca derruba a busca (FL09 e FL10 com 0 efeito). As flags nascem desligadas. A 0066 é aditiva. | `tests/test_precos_motor_v2.py::test_sombra_*`; `logs/fluxo.txt` | Ensaio da 0066 em banco descartável: **não executado**. |

## Números comparáveis (medição local, mesmo recorte do pacote)

| Indicador | A0 | Candidata | Arquivo |
|---|---|---|---|
| Pares dentro das decisões permitidas | 48/58 (falham H24, D02, D03, D05, D09, D10, D11, D12, D14, D15) | 58/58 | `logs/pares.txt` |
| Dirigidos confirmados fora do permitido | 8 (D02, D05, D09, D10, D11, D12, D14, D15) | 0 | idem |
| Positivos históricos retidos | 0 | 1 (H24, adjudicação) | idem |
| Cenários do contrato com resultado executado e conforme | não executado | 77/92 (os 15 FL que faltam dependem de banco, worker ou API real) | `cenarios.jsonl` |
| Seleção: universos iguais nas 4 execuções | não existe em A0 | 800/800 | `selecao.jsonl` |
| Casos originais (64) com teste nomeado | não executado | 0 `passou`, 64 `bloqueado` | `originais.jsonl` |

Base corrigida separada do algoritmo novo: **não executado** como rota própria. As correções de integridade já entram no fluxo oficial, e o algoritmo novo fica só na sombra. A medição de impacto em cotação real, latência e minutos de revisão: **não executado**.

## Provas

- **Conferidor do pacote:** `python -I -B verificar.py` deu "Integridade verificada. 58 pares, 92 cenários, 800 universos e 64 casos". Com `--resultados` ele **sai com código 1** e 65 divergências:
  - 1: cenários FL01, FL02, FL03, FL06, FL07, FL08, FL11, FL12, FL14 a FL20 ausentes, por não terem sido executados;
  - 64: casos originais `bloqueado`.
  - Nenhuma divergência em pares, nos 77 cenários executados nem em seleção.
- **Adaptador** (`tests/contrato_v2/adaptador.py`, fora do produto e sem ler `criterios_*`):

  ```
  python tests/contrato_v2/adaptador.py --pacote <pacote> --saida <pasta nova fora do pacote> --sha-base c5afa368871c73484daf5a5ee8f3796b15dfb6fc
  ```

  Depois, na raiz do pacote: `python -I -B verificar.py --resultados <pasta>`.
- **Suítes:**
  - provas novas `tests/test_precos_motor_v2.py`: 56 passed; mutação no CV estrito e no desempate por ID derruba as provas (prova com dente);
  - suíte completa da raiz: 5.337 passed, 1.205 skipped (dependem de banco), 0 failed em 10 min (1 teste de wordcraft desmarcado, problema antigo do ambiente local; `test_gateway_supabase` falhou uma vez numa rodada anterior e passou isolado, 14/14 — intermitente);
  - API, `test_cesta_rotas.py`: 16 passed.
- **Rótulos:** o gabarito não foi sobrescrito. O teste de produção do H24 agora exige revisão e diz o porquê.

## Pendências provadas

1. Banco descartável: ensaio da 0066, RLS e dois entes (FL11, FL20), idempotência e reentrega (FL14), cancelamento (FL06, FL19). Precisa de PostgreSQL local ou de uma branch descartável, e **a decisão de criá-la é do dono**.
2. Fluxo HTTP ponta a ponta de FL16 a FL18 com o domínio real (hoje cada camada é provada separadamente).
3. Campo de política de apresentação no pedido (tela e API) e exibição das novas razões (`origem_valor`, `apresentacao`, requisitos) em `apps/web`.
4. Os 64 casos originais como testes nomeados.
5. H24: adjudicação humana.
6. Variantes aprovadas da IA na sonda (`_termos_aprovados` vindo do cache de termos).

## Recomendação por etapas (nada disto foi executado)

1. Revisar e abrir PR desta branch. As correções de integridade entram com o CI verde, sem flag.
2. Aplicar a 0066 em banco descartável, depois em produção pelo ritual de migração. Ligar `precos_sonda_paginada` só depois de `precos_busca_indice_novos`.
3. Ligar `precos_motor_sombra` num ente piloto e comparar os diagnósticos com as cestas oficiais por algumas semanas.
4. Só com essa medição, decidir se o seletor sai da sombra. O segundo corte (CV_E) continua sinal, não obrigação.

## Conclusões separadas

- **Aceite de engenharia local:** implementado e testado localmente, com as limitações listadas.
- **Evidência científica:** insuficiente para trocar o algoritmo oficial. Não há medição em cotação real nem validação externa por cesta, e a confiança numérica fica indisponível de propósito.
- **Riscos remanescentes:** a barreira de apresentação com política `indefinida` manda para revisão mais itens de embalagem do que antes (efeito esperado). A sonda estruturada faz mais consultas por item quando a flag paginada for ligada.
- **Implantação:** fora desta execução.

## Atualização de 18/12/2026: cenários de fluxo (FL) executados

Os 15 FL que faltavam rodam agora na pilha real do CI, no job `api-rls`: Postgres com o schema inteiro (até a 0066), GoTrue, PostgREST, as rotas da API, `processar_job` e Celery + Redis. Usam dois entes, um dono, um leitor, um administrador e uma conta de outro município. Só as fontes externas são canais de ensaio. A prova está em `apps/api/tests_rls/test_rls_fluxo_contrato_v2.py`. O obtido sai no artefato `fl-contrato-v2` e entra na conferência com `conferir.py --fl-pilha`. O FL08 roda no adaptador, na sombra com composição externa.

**Resultado:** 92/92 cenários executados e conformes. O verificador acusa 64 divergências, todas dos casos originais "sem prova de aceite no ensaio"; antes eram 65.

Os cenários acharam seis defeitos. Todos foram corrigidos e cada correção tem prova que falha sem ela (mutação conferida):

| Cenário | Defeito medido | Correção |
|---|---|---|
| FL01 | A proposta ficava "apta" com o PNCP em falha, e o "Concluir cotação" a aceitaria em lote. | `proposta_apta` recusa quando há fonte em falha. A API passa a ler `desfechos`. |
| FL06 | Cotação arquivada durante a busca recebia referências e preço. | `pesquisar_item` confere de novo antes de gravar. O item sai por ERRO com o motivo. |
| FL06 (pilha) | O lote transformava a imutabilidade em `busca_falhou` (3 eventos na cotação arquivada), e o job terminava `succeeded`. | O lote para, e o job falha com `IMMUTABLE`. |
| FL08 | A sombra não aceitava composição externa. | Aceita pesos por fonte. Estrato sem observação fica `sem_suporte`, e a inclusão é retida. |
| FL11 | A referência de outro ente, usada pelo próprio item, devolvia 422. | A rota confere referência do item e visível: 404. |
| FL15 (revogação) | O worker não conferia a conta: o RLS só olha o token. | O worker confere `usuarios.ativo` a cada aviso. Se a conta foi revogada, o job falha com `ACCOUNT_REVOKED` sem gravar. |

**Limites:**
- A revogação é conferida a cada aviso ou fatia do lote, não a cada item.
- No FL06 existe uma janela de milissegundos entre a nova conferência e a gravação. Fechá-la pede um gatilho no banco, que não foi feito.
- O FL12 compara os bytes do artefato guardado no depósito em memória da prova (em produção é o Redis) e o hash registrado em `pesquisa_preco_emissoes`.

## Atualização de 18/12/2026 (noite): em produção, 0066 aplicada e flags ligadas

- **Versão:** `sha-699e9c9bdb11`, com o #263. Foi validada com uma cotação real de teste de três itens, arquivada no fim:
  - o Compras.gov falhou na primeira passada e respondeu na segunda;
  - só o item sem fonte em falha ficou apto;
  - o arquivamento não gravou nada além do próprio evento.
- **Flags ligadas** (`config_app`, 23:21–23:30 UTC): `precos_motor_sombra`, `precos_sonda_desconhecido_reabre`, `precos_busca_indice_novos` e `precos_sonda_paginada`. Para desligar uma, basta pôr `off` na linha dela; o efeito vem em até 60 s.
- **0066:** aplicada pelo ritual, com custo medido antes e conferência por comportamento. O cabeçalho do arquivo traz os números.
- **Sombra conferida:** o diagnóstico foi gravado em `payload.sombra` de `busca_concluida` nos três itens, e o resultado oficial ficou idêntico.
- **Sonda paginada conferida:** a nova coleta chamou `rpc/precos_pncp_mudancas_pagina` (200) e não reabriu nenhum item, porque não havia novidade.
- **Lacuna de observabilidade, corrigida no #264:** o resultado da sonda (`item["_sonda"]`) ficava só em memória. Agora `_registrar_sonda` grava UM evento `busca_registrada` por rodada, com o resumo de cada item conferido: novidade, cobertura, motivos, consultas e se reabriu. Um evento por rodada, e não por item, porque leitores da trilha olham só as N linhas mais recentes. A chave de idempotência é a própria resposta. Falha de gravação não derruba a rodada.
