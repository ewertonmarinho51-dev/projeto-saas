# Pendências para a direção técnica, por prioridade

Detalhe de cada ID na [matriz](MATRIZ.md). Todas foram reproduzidas, salvo
quando está escrito "hipótese". Nenhuma impede o uso do sistema hoje.

## Fazer primeiro

1. **P-10: item duplicado quando a resposta se perde.** Muda quantidade e valor
   da cotação sem ninguém perceber. A API precisa aceitar chave de idempotência
   em "incluir item", como já faz nas outras criações. Verificar "duplicar".
2. **P-06: importar planilha na Matriz apaga itens digitados.** Perda de
   trabalho com um clique. **Precisa de decisão**: confirmar antes de
   substituir, ou acrescentar às linhas existentes.
3. **P-02, P-03 e P-04: tela de importação.** Plano do arquivo anterior
   continua valendo na tela, a mensagem culpa a cotação e a queda de rede
   derruba a página. Uma correção só, no mesmo componente.
4. **P-01: emissão de relatório sem rede derruba a tela.** Correção pequena, com
   o mecanismo já criado neste PR.
5. **P-07: Next.js com avisos de segurança moderados.** Atualizar em PR próprio,
   com a suíte E2E como rede.

## Fazer depois

6. **P-05: valor na lista de pesquisas.** A API devolver a soma dos itens; hoje
   a lista só omite o valor.
7. **P-09: cabeçalho de Preços.** Quatro consultas de referência aparecem antes
   da ação principal. **Precisa de decisão** de design.
8. **P-08: mensagens do domínio com inicial minúscula.**

## Confirmar antes de mexer (hipóteses)

9. H-01 (justificativa sem aviso de saída) e H-02 (prévia do timbrado sem rede).
10. H-03 (componente sem uso) e H-04 (prova do design system instável).

## Não coberto por esta rodada

- **Aprovar documento no editor**: depende do runtime do WordCraft, que a pilha
  não tem. A sequência DFD → ETP → TR → edital foi provada com o documento
  anterior já aprovado por semeadura.
- **Qualidade do texto e do preço**: motor de IA falso e índice de preços
  sintético. A suíte prova o fluxo, não o conteúdo.
- **Desempenho de produção**: as medidas são locais.
- **Outros navegadores e leitor de tela**: só Chromium.
