# QA da jornada do servidor: relatório executivo

24/12/2026 · branch `claude/qa-jornada-servidor`, já integrada à `main` cf971d4

## Conclusão

A jornada principal funciona de ponta a ponta: entrar, criar pesquisa, importar
planilha, incluir item à mão, coletar com o navegador fechado, revisar a cesta,
concluir, baixar relatório, duplicar, arquivar e gerar os documentos em
sequência. **Nenhum defeito impeditivo (P0).**

O problema dominante era outro: **o sistema perdia o que o servidor digitava**.
Um campo recusado apagava o formulário inteiro; uma queda de rede trocava a tela
por uma página de erro. Isso está corrigido neste PR, exceto na importação de
planilha e na emissão de relatório, que estavam fora da autorização.

| | Quantidade |
|---|---|
| Reproduzidos e corrigidos | 10 |
| Reproduzidos e só mitigados na tela (QA-08 e QA-12) | 2 |
| Reproduzidos e pendentes, incluindo a correção de fundo dos dois mitigados | 10 |
| Hipóteses, não confirmadas | 4 |

Detalhe na [matriz](MATRIZ.md); ordem sugerida nas [pendências](PENDENCIAS.md).

**Estado:** implementado e testado. **Não implantado**, nem validado em produção.

## O que pede decisão

- **Item duplicado (P-10):** se a resposta se perde depois de gravar, reenviar
  cria um segundo item. A tela agora avisa; a correção é na API.
- **Planilha na Matriz (P-06):** importar substitui o que foi digitado, sem
  perguntar. Confirmar ou acrescentar?
- **Next.js (P-07):** avisos de segurança moderados na versão atual.

## Provas

| Prova | Resultado |
|---|---|
| Playwright completo, pilha descartável | 98 de 98 (75 já existentes, 23 novos) |
| Unitários, tipos e lint do web | 130 de 130; sem apontamento |
| API | 786 de 786 (antes de integrar a `main` atual) |
| Autorização na pilha real (`tests_rls`) | 94 de 94 |
| Suíte raiz | 5.664 passaram, 1.157 puladas, **1 falhou** |

A falha da suíte raiz é `test_pdf_analitico_paisagem_com_todas_as_referencias`.
Ela ocorre igual na `main` sem este trabalho, só nesta máquina: a fonte
instalada quebra a linha no meio do identificador. O CI da `main` está verde.

**Os testes novos pegam os defeitos.** As 12 provas de formulário e rede
escritas primeiro foram rodadas também contra o build original: 9 reprovaram
(QA-01, 02, 03, 04 e 07) e as 3 de comportamento geral passaram. As regressões
das demais correções não passaram por esse contraste no navegador.

## Desempenho

Pilha local, sem a distância da produção: serve para comparar rodadas, não como
meta. Mediana de três aberturas.

| Tela | Pronta (ms) | Leituras | Repetidas |
|---|---|---|---|
| Início | 183 | 3 | 0 |
| Processos | 186 | 5 | 0 |
| Lista de pesquisas | 132 | 5 | 0 |
| Nova pesquisa | 136 | 7 | 0 |
| Pesquisa | 539 | 8 | 0 |
| Item | 383 | 9 | 0 |
| GovBot | 65 | 5 | 0 |

| Operação | Tempo (ms) |
|---|---|
| Incluir item | 1462 |
| Coletar 1 item (clique até o resumo) | 3885 |
| Abrir item pela lista | 372 |
| Retirar da cesta (clique até confirmar) | 1364 |

Nas telas medidas: sem erro de console, sem resposta 5xx e sem rolagem lateral
em 360, 768, 1366 e 1920 px. A releitura duplicada da pesquisa (QA-09) foi
eliminada. Re-renderizações internas do React não foram perfiladas.

## Como rodar de novo

```bash
scripts/pilha_e2e_local.sh subir            # requisitos no topo do script
eval "$(scripts/pilha_e2e_local.sh ambiente)"
cd apps/web && npx playwright test e2e/jornada --trace off   # cerca de 2 min
../../scripts/pilha_e2e_local.sh parar
```

| Arquivo em `apps/web/e2e/jornada/` | Cobre |
|---|---|
| `completa.spec.ts` | Jornada inteira, duplicar e arquivar, item sem preço, sequência documental |
| `formularios.spec.ts` | Recusas, aviso de saída, planilha inválida, link vencido |
| `rede.spec.ts` | Rede caída, lenta e com erro 503; sessão encerrada; resposta perdida |
| `medidas.spec.ts` | Tempos, leituras repetidas, erros de console e larguras |

A suíte recusa rodar fora de `localhost`, usa contas `jornada_1` a `jornada_8`
num órgão fictício só dela e entra no job `web-e2e` do CI sem configuração nova.

## Limites

Não cobertos: aprovação no editor WordCraft (runtime ausente na pilha),
qualidade do texto e dos preços (motor falso, índice sintético), outros
navegadores e leitor de tela. Todas as capturas têm só dados fictícios.
