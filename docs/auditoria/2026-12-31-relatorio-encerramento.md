# Relatório de encerramento — Missão executiva Gov Conect (31/12/2026)

Estados usados: **Não iniciada · Em andamento · Implementada** (código na `main`) **· Testada** (prova rodou e passou) **· Implantada** (SHA em produção conferido) **· Validada em produção** (caso real conferido) **· Bloqueada** (com motivo).

**Versão em produção ao fechar este documento:** `sha-a33411da8598`, conferida nos 6 contêineres do VPS: api, worker e web nessa imagem; app, caddy e redis sem troca. Todos estavam no ar havia 41 h, os que têm checagem de saúde reportavam *healthy*, e não houve reinício. **A versão nova não está implantada**: o ambiente `production` do GitHub exige aprovação humana, e a integração recebe 403 ao aprovar (ver §15).

## Quadro das entregas

| Frente | Estado | Evidência | Resultado medido | Próximo passo | Bloqueio |
|---|---|---|---|---|---|
| 01 Auditoria e sincronização | Testada | `main` a2cd582 → f03762c; VPS lido pela API da Hostinger | 6 contêineres saudáveis, sem reinício, em `sha-a33411da8598` | `--atual`/`--conferir` após a promoção | — |
| 02 Cotação externa | Testada (código em produção desde a33411d, flag desligada) | 0068, 20261229030000 e 20261229040000 aplicadas; catálogo; suíte 68/68 | `anon` executa só `abrir`/`responder`; convites com RLS; `/cotar` servido pelo site novo | ligar `flag_precos_cotacao_externa` após a promoção; jornada com fornecedor fictício | promoção; convite externo real exige autorização específica |
| 03 Painel de processos | Testada | #305 na `main`; ESLint; `design-system.test.ts` 20/20 | só peças de `@/design-system`, sem hex/px solto | validar no navegador após a promoção | promoção |
| 04 Auditoria dos 83 | Testada | `docs/auditoria/2026-12-31-cotacao-383-itens.md` §3–§6 | 83 linhas: A 23 · F 26 · G 23 · B 6 · E 2 · J 3 | — | — |
| 04 Auditoria dos 300 | Testada | mesmo documento, §7 | ≥ 18 itens (6%) com referência de outro produto ou medida na cesta (piso) | sinalizar ao servidor (alerta #280) | — |
| 05 #280 inteligência | Implementada (modo observação, flag desligada) | 80/80 da camada; suíte raiz 6.469 verdes; 3 mutações mortas | sobre casos reais: 13/20 erradas com alerta, 3/12 alarmes falsos | ligar `precos_inteligencia_alerta` após a promoção | promoção |
| 05 #303 cabos 750 V | Implementada | 160 provas de equivalência; suíte sem regressão | causa E de #65 corrigida de forma conservadora | — | promoção |
| 05 Seletor V2 (#283) | Validada em produção | 383/383 buscas com `motor_selecao=v2`, política `teto-5.4` | sem caminho legado no automático | — | — |
| 06 Vigília (passos 7–10) | Implementada · Testada | #307; C1 vigília verde; API 973 verdes | item sem preço recebe referência nova na mesma cotação, sem nova coleta | ligar `precos_vigilia_lote` por tenant após a promoção | promoção |
| 06 Importação nacional | Validada em produção (sem interrupção) | `precos_pncp_controle` e tarefas da última hora | 2.146 tarefas concluídas/h; líder vivo; 6 req/s; concorrência 16 | medir durante a cotação da cópia | — |
| 07 Indicador verde | Implementada · Testada | #311; vitest 189, e2e | "Concluído pelo sistema • Pendente de avaliação" ≠ aprovação humana | ver na tela após a promoção | promoção |
| 08 QA-12 (item duplicado) | Implementada · Testada | #308; `Idempotency-Key` na API; e2e de rede | re-clique após resposta perdida: 1 item | — | promoção |
| 08 QA-08 (valor da lista) | Implementada · Testada · migração aplicada | #310; função `pesquisa_soma_dos_itens` em produção | soma no banco = regra da API nos 383 itens | — | promoção |
| 08 #296 data-base/responsável | Implementada · migração 0070 aplicada | CHECK com 21 tipos; 14.928 eventos antes e depois | — | — | promoção |
| 08 #277 verificação por QR | Implementada · migração aplicada · flag desligada | API 1004; web 200; mutação morta; catálogo antes/depois | bucket privado, 0 política no Storage | chave e passos 2–6 do RUNBOOK | chave secreta nova (Ewerton) |
| 08 #278 / #184 / #62 / #245 | Revisados | ver §4 | — | — | — |
| 09 Cópia controlada (383) | Não iniciada | — | — | rodar após a promoção, com a versão nova | promoção |
| Vercel | Resolvido | `vercel.json` (`deploymentEnabled:false`), #309 | sem status da Vercel nos commits novos | — | — |

## 1. O que já estava implementado

- O portal da cotação externa e o painel de processos (#305/#306) já estavam no código em produção (a33411d), com a flag desligada.
- O seletor V2, o teto de 5 referências e o bloqueio por CV > 25% (`teto-5.4`).
- O importador nacional, com regulador e líder por lease.

## 2. Defeitos identificados

- **QA-12**: perder a resposta ao incluir um item e clicar de novo criava um item duplicado.
- **QA-08**: a lista de pesquisas mostrava um valor diferente do da página.
- **Cabos de 750 V**: rejeitados quando a fonte não escrevia "1 condutor".
- **Teto do Jev esgotado**: 5.037 análises ficaram sem parecer por orçamento.
- **Falsa equivalência**: ao menos 18 dos 300 itens concluídos.
- **Inventário de segurança desatualizado**: dizia "não implantadas" 8 tabelas que estão em produção.
- **Conflito entre o selo (#277) e o anexo de proposta (0068)**: anexar depois de selar faria o hash registrado mentir.
- **#278**: carregava um binário de 37 MB.
- **#62**: está numa história sem base comum com a `main`.

## 3. O que foi corrigido (na origem)

- **QA-12**: idempotência na API.
- **QA-08**: soma calculada no banco, sob RLS.
- **#303**: equivalência dos cabos de 750 V.
- **#311**: indicador verde.
- **#313**: inventário de 65 para 73, medido nome a nome.
- **#277**: emissão com proposta anexada não é selada; prova e mutação.
- **#280**: modo de observação, só alerta.
- **#296**: adaptado ao `useFormularioSeguro`.

Nenhuma exceção por item, descrição ou cotação.

## 4. Situação de cada PR

| PR | Situação |
|---|---|
| #303 | mesclado |
| #307 | mesclado |
| #308 | mesclado |
| #309 | mesclado |
| #296 | mesclado |
| #280 | mesclado |
| #310 | mesclado |
| #311 | mesclado |
| #312 | mesclado |
| #313 | mesclado |
| #245 | atualizado com a `main` e mesclado (só prova) |
| #277 | atualizado com a `main` e mesclado |
| #278 | **não mesclar**: o útil saiu no #304; o aviso de duplicado foi substituído pela causa corrigida no #308; carrega binário de 37 MB |
| #184 (rascunho) | substituído pela política `teto-5.4`, já na `main` |
| #62 | história sem base comum; a ideia (conferir atributos da cesta gravada na emissão) não existe na `main` e foi deixada como tarefa sugerida |

## 5. Migrações aplicadas nesta missão (com medida antes e depois)

| Registro | Antes | Depois |
|---|---|---|
| `m0070_evento_cabecalho_editado` | CHECK com 20 tipos; 14.928 eventos | 21 tipos; 14.928 eventos |
| `soma_dos_itens_da_pesquisa` | — | `invoker`/`stable`; sem `anon`; 29 pesquisas antes e depois |
| `relatorios_verificacao` | 73 tabelas; grants 409; 16 emissões | 75 tabelas, todas com RLS; bucket privado; grants 411 (só o SELECT de `authenticated`); `anon` 120 → 120; emissões 16 → 16; flag `off` |

As três da cotação externa (0068, 20261229030000, 20261229040000) já estavam aplicadas em 29/12 e **não foram reaplicadas**.

## 6–7. Versão implantada e evidência em produção

- Em produção está `sha-a33411da8598`.
- As imagens novas foram publicadas no GHCR (api, worker e web de produção).
- A promoção de `sha-f03762c67ef9` (execução 53046637117) está disparada e aguarda aprovação (§15).

Já validado em produção:
- o seletor V2 nas 383 buscas;
- as migrações e o catálogo;
- `/cotar` servido pelo site novo;
- a importação nacional ativa.

## 8–9. Auditorias

As duas estão em `docs/auditoria/2026-12-31-cotacao-383-itens.md`:
- os 83 incompletos, um por linha, com a causa;
- os 300 concluídos, com as referências que divergem e a medida da camada #280.

## 10–12. Itens com preço, critérios automáticos, cobertura

| Indicador | Valor |
|---|---|
| Itens com preço | 313/383 |
| Dentro dos critérios automáticos | 300/383 (**78,33%**) |
| Precisão técnica medida | ao menos 18 dos 300 com alguma referência errada na cesta (a maioria das cestas tem outras referências corretas) |

Números sem nova rodada: a cópia controlada com a versão nova depende da promoção.

**95% não é alcançável sem afrouxar critério**:
- 26 itens são rejeições corretas (F);
- 23 itens têm dispersão real (G);
- o teto honesto é de ~87% (+34: A 23, B 6, E 2, J 3) e depende de dado novo (vigília) e de correção geral.

## 13. Tempo de processamento

Antes: 44 min 18 s, no lote de 28/12. Depois: **não medido**, pela mesma dependência da promoção. Nenhum ganho é anunciado sem medir.

## 14. Importação simultânea

Na última hora medida (até 22:01 UTC): 2.146 tarefas concluídas, 34 em execução, líder vivo, 6 req/s, concorrência 16, regulador sem pausa.

A contagem da fila inteira estourou o limite de 10 s. Ficou registrada como lacuna: não foi forçada consulta pesada em produção.

## 15. Pendências e decisões do Ewerton

1. **Aprovar a promoção** (execução 53046637117, `sha-f03762c67ef9`). No GitHub: Actions → "Gov Conect - promover" → Review deployments → Approve. Rollback: promover `sha-a33411da8598` com `--voltar`. As execuções anteriores (52979665467, 52993242274) foram canceladas por estarem superadas.
2. **Verificação por QR.** Criar a chave secreta `verificacao_relatorios` no Supabase e pô-la em `/etc/govdocs/api.env` como `GOVCONECT_VERIFICACAO_KEY` (RUNBOOK, passos 2–3). Só então ligar a flag.
3. **Teto do Jev.** Decidir se sobe (~US$ 0,23 a mais por cotação de 383 itens). Hoje está em 5 por item e 60 por cotação.
4. **Convite a fornecedor real.** Exige autorização específica. A validação usa fornecedor fictício.
5. **Itens G (23).** Decisão do servidor, com o comparativo já gravado.
