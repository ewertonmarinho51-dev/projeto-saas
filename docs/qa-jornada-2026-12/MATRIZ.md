# Matriz de problemas: jornada do servidor

**Como ler.** *Reproduzido* = visto no navegador, na pilha descartável, com os
passos descritos. *Hipótese* = só leitura de código; não trate como defeito
confirmado. Gravidade: P0 impede ou corrompe o trabalho; P1 perde trabalho ou
trava a tela; P2 engana ou esconde; P3 acabamento. **Nenhum P0 encontrado.**

Capturas em [`evidencias/`](evidencias/), só com dados fictícios. Testes em
`apps/web/e2e/jornada/`. "Corrigido" quer dizer implementado e testado neste
PR; nada foi implantado.

## 1. Reproduzidos e corrigidos

| ID | Grav. | Passos | Esperado × observado | Causa | Arquivos | Regressão |
|---|---|---|---|---|---|---|
| QA-01 | P1 | Nova pesquisa: preencher tudo, "Outro órgão" sem nome, Criar. Igual em item à mão, processo e outros | Só o campo errado pede correção × **o formulário inteiro volta vazio** ([antes](evidencias/QA-01-antes-nova-pesquisa.png), [depois](evidencias/QA-01-depois-nova-pesquisa.png)) | React 19 limpa `<form action>` ao fim da ação, inclusive na recusa | `components/formulario-seguro.ts` e os formulários que o usam | `formularios.spec.ts` |
| QA-02 | P1 | Preencher, perder a rede (ou a sessão) e enviar. Vale para o login e "Coletar preços" | Mensagem ao lado, texto mantido × **a tela vira página de erro e o texto some** ([antes](evidencias/QA-02-antes-rede-caiu.png), [depois](evidencias/QA-02-depois-rede-caiu.png)) | A chamada rejeita dentro da transição e sobe até `error.tsx` | os mesmos e `coleta.tsx` | `rede.spec.ts` |
| QA-03 | P1 | Formulário Matriz: digitar e clicar em outro menu ou recarregar | Aviso antes de descartar × **descarta em silêncio** ([antes](evidencias/QA-03-antes-matriz.png)) | Nada observava o formulário alterado | `formulario-matriz.tsx` | `formularios.spec.ts` |
| QA-04 | P1 | Item com cesta: perder a rede e retirar uma referência | Avisar e destravar × **fica "gravando" para sempre** ([antes](evidencias/QA-04-antes-cesta-presa.png), [depois](evidencias/QA-04-depois-cesta.png)) | A fila não tratava promessa rejeitada | `fila-da-cesta.ts`, `cesta-do-item.tsx` | `rede.spec.ts`, `tests/fila-da-cesta.test.ts` |
| QA-05 | P2 | Incluir item, sem coletar | Etapa pendente × "Coletar preços" aparece **concluída** | A etapa era deduzida só da existência de itens | `etapas-da-pesquisa.ts` | `tests/stepper.test.ts` |
| QA-06 | P2 | Arquivar e procurar a pesquisa | Achá-la × **não há caminho na tela** (a API já oferecia) ([depois](evidencias/QA-06-depois-arquivadas.png)) | Lista não expunha `arquivadas=1` | `app/app/precos/page.tsx` | `completa.spec.ts` |
| QA-07 | P2 | Abrir link de recuperação vencido | Explicar × formulário comum, sem aviso ([antes](evidencias/QA-07-antes-link-vencido.png)) | `?expirado=1` era ignorado | `app/entrar/recuperar/*` | `formularios.spec.ts` |
| QA-08 | P2 | Concluir cotação e voltar à lista | Mesmo valor × lista: "Valor global não calculado"; página: R$ 12.089,69 | `valor_global` só é gravado ao **aplicar ao processo**; a lista lia isso como ausência de cálculo | `app/app/precos/page.tsx`. **Mitigado**: a lista omite o valor em vez de afirmar algo falso. Fundo: P-05 | `completa.spec.ts` |
| QA-09 | P3 | Reabrir pesquisa com lote já concluído | Uma leitura × a página é lida **duas vezes** | `router.refresh()` também para lote antigo | `coleta.tsx`, `precos/[id]/page.tsx` | `medidas.spec.ts` |
| QA-10 | P2 | Pesquisa sem itens | Coleta indisponível × botão ativo gera "0 de 0, Coleta concluída" ([antes](evidencias/QA-05-10-antes-pesquisa-vazia.png)) | Botão não olhava a quantidade | `precos/[id]/page.tsx` | `formularios.spec.ts` |
| QA-11 | P3 | Pesquisa em 360 px | "Relatório" inteiro × "Relatóri/o" ([depois](evidencias/QA-11-depois-360.png)) | Folga lateral do rótulo da etapa | `design-system/styles/components.css` | captura de `medidas.spec.ts` (conferência visual) |
| QA-12 | P1 | Incluir item; o servidor grava, mas a **resposta se perde**; incluir de novo | Um item × **dois itens iguais** (reproduzido cortando só a resposta) | `POST .../itens` não aceita chave de idempotência; "Duplicar" tem a mesma forma, por leitura | `components/gestao-cotacao.tsx`. **Mitigado**: a tela avisa que o item pode já existir. Fundo: P-10 | `rede.spec.ts` |

Acabamento corrigido junto (P3): "Tirar" → "Retirar da cesta"; "Esqueci minha
senha" → "Esqueci a senha"; dica do botão "Nova revisão".

**Limites do que foi corrigido.** QA-03 não cobre o botão Voltar do navegador
(o Next não permite segurá-lo). O convite de usuários recebeu a mesma correção
da QA-01 por leitura: a pilha não exibe esse formulário e o caso **não foi
reproduzido**. Os demais formulários de administração e governança usam o mesmo
mecanismo, mas não têm teste próprio de recusa.

## 2. Reproduzidos e NÃO corrigidos

Ficam em importador, relatórios, dados ou dependências, fora da autorização
desta frente.

| ID | Grav. | Passos | Esperado × observado | Causa provável | Arquivos | Recomendação e regressão sugerida |
|---|---|---|---|---|---|---|
| P-01 | P1 | "Memória analítica (XLSX)" sem rede | Mensagem × **tela de erro** | Mesma da QA-02 | `components/emissao.tsx` | Usar `useFormularioSeguro`. Teste igual ao de `rede.spec.ts` |
| P-02 | P1 | Conferir planilha A, escolher B, Confirmar | Plano de A some × continua na tela, e confirmar responde "**A cotação mudou** desde a conferência" ([captura](evidencias/P-02-plano-do-arquivo-anterior.png)). Nada errado é gravado | Trocar o arquivo não zera o plano | `components/importar-planilha.tsx` | Guardar o arquivo junto do plano; plano só vale para ele |
| P-03 | P2 | Conferir, remover o arquivo | Confirmar some × botão **visível e sem efeito** ([captura](evidencias/P-03-confirmar-sem-arquivo.png)) | Mesma da P-02 | idem | idem |
| P-04 | P1 | Conferir planilha sem rede | Mensagem × tela de erro | Mesma da QA-02 | idem | `comResposta` na chamada |
| P-05 | P2 | Ver QA-08 | Lista com o mesmo valor da página | Coluna só preenchida ao aplicar | `apps/api/govconect_api/precos.py` (lista) | API devolver a soma dos itens. Teste de contrato lista = detalhe |
| P-06 | P1 | Matriz: digitar itens e importar planilha | Perguntar antes × **substitui as linhas digitadas** | Importação sobrescreve a lista | `components/formulario-matriz.tsx` (`importarPlanilha`) | Confirmar, ou oferecer acrescentar. É decisão de produto |
| P-07 | P2 | `npm audit --omit=dev` | Sem aviso × Next 16.0.0–16.4.4 e `semver` com avisos **moderados** | Versão instalada: 16.4.2 | `apps/web/package.json` | Subir para 16.5.3 em PR próprio, com a suíte E2E |
| P-08 | P3 | Item com quantidade "x" | "A quantidade…" × "a quantidade…" | Texto do domínio | `src/precos/cotacoes.py` | Padronizar no domínio |
| P-09 | P3 | Abrir Preços em 1280 px | "Nova pesquisa" em destaque × vem depois de quatro consultas de referência e quebra de linha | Hierarquia do cabeçalho | `app/app/precos/page.tsx` | Agrupar as consultas num menu. Decisão de design |
| P-10 | P1 | Ver QA-12 | Repetir o mesmo envio não duplica | Rota sem `Idempotency-Key` (nova pesquisa, processo, coleta e emissão já têm) | `apps/api/govconect_api/precos_gestao.py`, `app/app/precos/gestao.ts` | Mesmo contrato das outras criações. Teste: dois POST com a mesma chave = um item |

## 3. Hipóteses (leitura de código, não reproduzidas)

| ID | Se confirmada | O que foi lido | Como confirmar |
|---|---|---|---|
| H-01 | P2 | A justificativa digitada em "Concluir item e avançar" não tem aviso de saída | Digitar, sair e voltar |
| H-02 | P2 | `previaDoModelo` (`admin-instituicao.tsx`) não trata rejeição de rede | Pedir a prévia sem rede, como administrador |
| H-03 | P3 | `components/acao-cesta.tsx` não é importado por ninguém: parece código morto | Remover e rodar o build |
| H-04 | P3 | `design-system.spec.ts` (navegador de itens, 1920) falhou uma vez com a máquina carregada e passou em 15 repetições: parece medir antes de a lista rolar | Atrasar a hidratação; trocar por `expect.poll` |
