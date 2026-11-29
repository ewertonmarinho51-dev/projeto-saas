# E — Cotação estável, paralela e sem referência falsa (28/11/2026)

Números medidos. O que a medida não cobre, o texto diz.

## 1. Estado de produção antes

Cotação real `505b4321` (materiais de construção, 383 itens), banco de produção:

| O quê | Valor |
|---|---|
| Itens em revisão / incompletos / pendentes | 24 / 65 / 294 |
| Lotes de 9 a 27/11 | todos parados entre 22 e 34 itens |
| Último lote (27/11, `e14ed832`, `89cf6e14`) | `DATABASE_UNAVAILABLE` após 34 e 33 itens, 4 tentativas |
| Causa | token de 1 h do usuário vencido no meio do item; o 401 virava "banco fora"; só a tela aberta retomava |
| Limite da tarefa no Celery | 1 h (`task_time_limit`): lote longo morria e ficava `running` |

## 2. Estabilidade (ADR-012)

| Sintoma | Correção | Prova |
|---|---|---|
| Lote morre quando o token do usuário vence | sessão própria do lote, aberta pela API para a própria conta; o worker renova e grava o par novo antes de usar | `test_lote_com_sessao_propria_renova_o_token_no_meio_e_o_dominio_usa_o_novo` (mutação: sem a troca do token, reprova); `test_rls_sessao_lote.py` no GoTrue real |
| Navegador fechado ou "Sair" para o lote | "Sair" = só esta sessão (`scope: local`); o lote não depende da tela | `test_sair_do_navegador_nao_derruba_o_lote` (GoTrue real); e2e `cotacao-sem-navegador.spec.ts` |
| Celery mata em 1 h | fatias de 45 min com continuação | `test_fatia_acabou_poe_a_continuacao_na_fila` |
| Aviso repetido roda o job duas vezes | trava com batimento, um executor por job | `test_segundo_executor_do_mesmo_job_sai_sem_tocar_em_nada` |
| Banco/rede fora encerra o lote | volta à fila com espera crescente; depois, zelador | `test_banco_fora_no_meio_nao_encerra_o_lote_volta_a_fila_com_espera` |
| Worker cai e o lote fica `running` | zelador a cada 5 min devolve à fila o lote sem executor e sem sinal de vida há 6 min | `test_zelador_*` |
| Troca de senha não para o lote | `signOut global` derruba a sessão do lote: `SESSION_REVOKED` | `test_encerrar_todas_as_sessoes_derruba_tambem_a_do_lote` |

O que a e2e não prova sozinha: o token da pilha do CI vale 10 min, e a e2e termina antes. A expiração real é provada no relógio controlado e a renovação no GoTrue real.

## 3. Paralelo — rampa com fontes reais

Lote A (20 itens), `scripts/medir_cotacao_lote.py --paralelo N`, Compras.gov e busca nacional do PNCP ao vivo, em sequência no mesmo dia:

| Paralelo | Duração | HTTP 429 | Falha da busca do PNCP |
|---|---|---|---|
| 1 | 536 s | 0 | 11 itens |
| 2 | 363 s | 0 | 6 |
| 4 | **239 s** | 0 | 6 |
| 6 | 239 s | 0 | 5 |

- O ganho satura em 4. O gargalo passa a ser o intervalo mínimo que o próprio código impõe ao PNCP (0,35 s por chamada, no processo inteiro); acima de 4 só aumenta a carga.
- Padrão: `GOVCONECT_COLETA_PARALELO=4` (máximo aceito: 8). Conferido por `scripts/conferir_rampa_paralelo.py`.
- Compras.gov com teto de 4 chamadas simultâneas por processo.
- A busca nacional do PNCP "não respondeu" em 5 a 11 de 20 itens **em qualquer paralelo, inclusive 1**: instabilidade da fonte, não da carga. Em produção a fonte do PNCP é o índice regional no banco.
- Prontos por rodada (4–6 de 20) variam com essas falhas da fonte, não com o paralelo.

**Banco:** a RPC do índice do PNCP custa 1,6 s em média (até 8 s; 957 mil linhas, busca textual com OR de até 24 termos). Teto de 2 consultas simultâneas ao índice por processo, inclusive na conferência de novidades da largada: o paralelo dos itens não vira paralelo de consultas pesadas no banco de todos os usuários.

**Jev:** as consultas ambíguas de um item correm em paralelo (3), e o teto de consultas da cotação conta as consultas em voo de outros itens (`test_teto_da_cotacao_conta_as_consultas_em_voo_de_outros_itens`).

**Importador do PNCP:** `--concorrencia N` por pista (1–4). O limitador por host continua mandando no ritmo: a concorrência esconde a latência sem aumentar req/s (`test_concorrencia_nao_passa_do_ritmo_do_host`). Religar o importador continua decisão de operação: ele disputava o banco com a coleta.

## 4. Referência falsa nas cestas de produção

Auditoria das referências SELECIONADAS da cotação real. Itens marcados como prontos tinham na cesta:

- bucha de redução 60 × 50 mm com buchas de 40 × 32, 32 × 25 e 25 × 20 mm;
- vergalhão CA-50 de 6,3, 8, 10 e 32 mm com barras de 1/2", 3/8", 5/8" e CA-25;
- bota de PVC e bota de segurança com **Bota de Unna** (curativo);
- cadeado de 25 mm com 36, 40 e 55 mm; cabo de 3 condutores com unipolar; cabo de 2 condutores com 3 × 4 mm²; cabo isolado com cabo nu;
- aditivo de pega normal com acelerador de pega; bucha S6 com S10.

Causa: a equivalência não lia diâmetro de conexão ("60X50MM"), curta × longa, bitola e categoria do aço (inclusive fração sem aspas), número de condutores, cabo nu, largura do cadeado, tipo de pega; e "Bota" não tinha qualificador exclusivo.

Correção: atributos novos em `equivalencia` (versão `2026-11-28.equivalencia.4`). Gabarito com os pares reais rotulados à mão (`tests/fixtures/gabarito_cestas_producao_2026-11-28.json`): **28 de 28 falsas recusadas, 8 de 8 válidas mantidas** (`test_gabarito_cestas_producao.py`).

Revalidação: item com preço proposto pela automática sob regra antiga volta UMA vez ao lote (`execucao.reavaliar_pendencia`). Concluído não volta; busca manual é do servidor; decisão de pessoa sobre referência é preservada.

## 5. Triagem: "instalação" que é classe do produto

413 referências da cotação real estavam presas em revisão por "condição comercial (instalação)": eram cabos com "aplicação: instalação elétrica" e buchas "instalação predial". O texto de classe sai antes da procura pelos sinais; "fornecimento e instalação", "com instalação" e "instalação inclusa" continuam sinal.

## 6. Pendente, com a causa

| Critério do operador | Situação | O que falta |
|---|---|---|
| Zero interrupção por falha recuperável | implementado e provado | conferir em produção com o lote real |
| Zero referência falsa aceita | gabarito 36/36 | reprocessar as cestas de produção (revalidação) e auditar de novo |
| > 90% prontos, todos com CV < 25% | 30% no lote A com fontes ao vivo; 24/383 em produção | ver a nota abaixo |
| Rastreabilidade total | cada referência guarda fonte, id externo e link; a trilha guarda a busca | conferir no relatório emitido |

**Nota sobre os 90%.** A meta é boa como norte, mas o número precisa de denominador honesto. Serviços sem preço público (recarga de extintor, limpeza de caixa d'água) e itens com especificação que as fontes não declaram (espessura, número de condutores) não chegam a três referências comprovadas por nenhum método lícito. Forçar o CV para baixo escolhendo o subconjunto de menor dispersão é o que a régua proíbe. A proposta: medir a taxa sobre os itens com pelo menos 3 referências comparáveis nas fontes, e listar os demais com a causa e a ação (cotação direta, SINAPI, catálogo).

## 7. Lote real em produção (28–29/11/2026)

Cotação `505b4321`, 383 itens, job `d856024e`. O servidor iniciou a cotação automática e **fechou o navegador**. Imagens `sha-20c8f0463623` e, depois, `sha-d643b536d2da`.

| Medida | Valor |
|---|---|
| Sessão própria do lote | `parametros.sessao_propria = true` |
| Fim | `succeeded`, 383/383, 01:49:39 UTC, `erro_codigo` vazio |
| Ritmo | ~6 itens/min (antes: ~0,4 item/min) |
| Troca de fatia (45 min) | `tentativas` 32 → 33 e seguiu; sem perda |
| Falhas de item depois da correção | 0 `busca_falhou` |
| Rastreabilidade | 275 referências na cesta, todas com id externo e link |

**Interrupção achada e corrigida no caminho (PR #238).** O lote parou em 32 itens às 22:49. Log do Postgres: `api_jobs violates check constraint "api_jobs_resultado_objeto"` — a coluna `resultado` aceita 4 KB, e o mapa {uuid: desfecho} passava disso por volta do 33º item. O 400 era tratado como transitório e o lote girava em falso. Era também a causa das quedas de 27/11 com 33 e 34 itens, antes atribuídas ao token. Correção: progresso compacto (1 caractere por item; 383 itens < 4 KB) e 400 ao gravar o job vira falha com código. Depois da promoção, o lote retomou do item 33 sem refazer nada.

**Desfechos (383 itens):** pronto 30 · revisar CV 128 · revisar similaridade 114 · sem referência compatível 76 · revisar atípico 24 · amostra insuficiente 10 · já resolvido 1.

**Auditoria das cestas refeitas.** 248 pares distintos item × referência na cesta, pelo classificador. Duas referências falsas produzidas por este lote, sem mão humana:
- "LÂMPADA LED 40W, base E27" marcada pronta com tubos LED 18 W base G13: a fonte dizia "equivalência: fluorescente de 40w", lido como a potência do produto;
- haste de aço de 6 m com hastes de 2,4 e 3 m.

Correção (equivalência 2026-11-29.5): "equivalência a … W" não é a potência; "potência nominal: 18" sem unidade é lida; base da lâmpada (E27 × G13); comprimento da haste. Os pares entraram no gabarito (agora 34 falsas e 10 válidas).

**Rodada do fim do lote.** Levou ~18 min reconferindo no índice os ~350 pendentes recém-pesquisados para achar zero item novo. Agora ela olha só os itens que não estavam no lote.

**Qualidade (o critério dos 90%).** Por desfecho, nos itens processados: "revisar similaridade" tem ~107 referências similares por item e ~0,6 elegível — as fontes não declaram a especificação essencial; "revisar CV" tem ~13 elegíveis e CV médio de 50% — dispersão real do preço no Brasil inteiro em 12 meses; "revisar atípico" já tem CV de 12% e espera decisão sobre um preço atípico. Caminhos, com o que cada um exige:
1. recorte geográfico (UF/região) e janela menor na cotação — reduz a dispersão; decisão de política da prefeitura;
2. exclusão automática do preço atípico com critério documentado (IN 65/2021, art. 6º) quando a cesta restante fica com ≥ 3 preços e CV < 25% — decisão jurídica do operador;
3. busca pelo código CATMAT do item quando a planilha o traz — prova documental da especificação.
