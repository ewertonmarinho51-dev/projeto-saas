# Prova dos atributos essenciais: ordem de serviço de 22/12/2026

Partida: produção em `34858c6af4ff`. A auditoria independente da cotação `265d8409` estava certa nos três itens.

## O que a investigação encontrou

**Item 9, GRAMPEADOR DE MESA 23/8 100FLS.** Das cinco referências, uma era só para grampo 23/13 e duas não diziam o grampo. O Jev nunca analisou essas três: texto com 75% ou mais de semelhança é dado como comparável por regra, e a regra não conferia o grampo do grampeador. Ele analisou reservas e apontou, certo, duas de 26/6, que mesmo assim continuaram "elegíveis" na tela. Quatro referências provadas de 23/8 estavam disponíveis e ficaram fora; uma quinta foi recusada por engano ("capacidade: 25 a 100" lida como 25).

**Item 13, QUADRO BRANCO MAGNÉTICO 120 × 90.** Três das cinco não dizem "magnético". O Jev marcou duas delas como compatíveis (0,77 e 0,83). A opinião da IA não é prova. Aqui a cesta veio da busca de coerência do CV, não da recomposição.

**Item 15, ESPIRAL 14MM, por pacote.** Pacotes de 100, de 50 e sem conteúdo informado na mesma média. O item também não diz quantas unidades quer.

**Evidência além da descrição.** O registro bruto do Compras.gov traz grupo e código do catálogo, marca, descrição do item, descrição detalhada e capacidade da embalagem. O do PNCP traz descrição, unidade e link; o código de catálogo veio vazio nas amostras. Nas referências conferidas nenhum desses campos provou o atributo que faltava. Marca não é usada para deduzir atributo.

## O que foi implementado

Tudo atrás da flag `precos_atributo_provado`, que nasce **desligada**. Desligar é o rollback.

| Regra | Onde |
|---|---|
| Cada palavra do nome do item que distingue o produto precisa estar escrita na fonte; cor, tamanho, grampo e construção também | `src/precos/prova.py` |
| A fonte que se contradiz na medida não prova a medida | `src/precos/prova.py` |
| Item por pacote ou caixa: a cesta só soma embalagens do mesmo conteúdo declarado | `src/precos/estatistica.py` |
| Se o item não diz o conteúdo, a situação vira **Definir embalagem** e não fica pronta | `src/precos/cotacoes.py` |
| Depois do Jev, só entra reserva que ele aprovou ou que a regra deu como comparável, com o atributo conferido de novo. Reserva não analisada não entra | `src/precos/cotacoes.py` |

Sem flag, por serem correções de defeito: faixa de folhas ("25 a 100"); folhas do grampeador, caderno, livro e pasta deixam de ser lidas como conteúdo da embalagem; medida depois de vírgula ("ENCADERNAÇÃO,14MM"); reserva apontada pelo Jev vai para revisão; o Jev analisa primeiro quem está na cesta.

## Resultado nos 210 itens

Ambiente controlado: banco falso, nenhuma cotação de usuário tocada, os 210 itens sem exclusão. Mesmo recorte das fontes antes e depois. Regras congeladas antes de abrir o lote reservado.

| | Antes | Depois |
|---|---|---|
| **Cobertura** (itens prontos) | 35 de 210 (16,7%) | 21 de 210 (10,0%) |
| lote de desenvolvimento | 16 de 105 | 9 de 105 |
| lote reservado | 19 de 105 | 12 de 105 |
| **Assertividade** (prontos sem falso positivo) | 19 de 35 (54%) | 19 de 21 (90%) |
| lote de desenvolvimento | 7 de 16 | 9 de 9 |
| lote reservado | 12 de 19 | 10 de 12 |
| Referências únicas recuperadas | 30.038 | 30.038 |
| Tecnicamente válidas | 1.278 | 967 |
| Tempo de seleção, soma dos 210 | 11,3 s | 15,5 s |

A meta de 95% **não foi atingida**. A cobertura caiu porque quase metade dos prontos de antes continha referência errada ou sem prova. O número do lote reservado é o que vale; o do desenvolvimento serviu para escrever as regras.

O comparativo por item, com recuperadas, válidas, descartadas por motivo, cesta, CV, falhas, tempos e falsos positivos, está em [COMPARATIVO_210.md](COMPARATIVO_210.md). Os dados estão em `medicao/prova-*.json`.

### Falsos positivos que restam no lote reservado

* Item 26: envelope 162 × 229 na cesta de um 114 × 229. A medida está na especificação, não no nome.
* Item 9: caderno 20 × 27 onde o item pede pequeno. A fonte não escreve "grande".

### Rigor que provavelmente custou cobertura

* Item 43: "flexível, forte e precisa" foi exigido da fonte; são adjetivos.
* Item 42: "kraft" foi tratado como outro produto; fita gomada em papel kraft pode atender.
* Item 105: "Pacote 100,00 un" não foi lido como 100 unidades.

Nenhum dos cinco foi corrigido aqui: ajustar regra pelo lote reservado o inutilizaria como prova. Ficam para a próxima rodada, com lote reservado novo.

## Por que os outros itens não ficam prontos

Lidos os 28 de similaridade, 17 de consulta parcial e 15 de amostra insuficiente do lote reservado (situação de antes):

1. **Grupo errado do catálogo.** É a causa mais frequente vista na leitura. "Marcador de texto" recupera marcador de instrumental cirúrgico; "pasta", pasta abrasiva; "balões", balão ureteral; "elástico", elástico ortodôntico; "papel sulfite", bobina de impressão. A referência certa nem chega à regra técnica. O lote de desenvolvimento mostra o mesmo.
2. **Só a primeira página de cada grupo.** Espiral, clipe, pincel e grampo trazem cem referências de todas as medidas e poucas da pedida.
3. **Embalagem sem conteúdo informado**, na fonte ou no item.
4. **Busca do portal PNCP sem resposta.** Os 17 de consulta parcial têm falha de fonte gravada no recorte.

As causas 1 e 2 aumentam a cobertura sem afrouxar critério. São o próximo trabalho.

## Limites desta medição

* Não é a produção: aqui não há Jev nem o índice próprio do PNCP; a fonte PNCP é a busca do portal.
* O recorte guarda 137 consultas ao PNCP e 8 ao Compras.gov que falharam. Tentei repetir só essas em 22/12 entre 20h58 e 21h10; o portal do PNCP derrubou as conexões, e a repetição foi interrompida. Não houve execução ao vivo completa.
* Os tempos são da repetição sem rede. Eles comparam o custo das regras, não o tempo das fontes. Em produção, no mesmo dia, a coleta levou de 13 a 60 s por item.
* Falso positivo foi contado por leitura humana assistida das cestas prontas, uma leitura só. Dúvidas que não contei: item 5 (bateria alcalina com "zinco-carbono" no texto) e item 60 (organizador de aço aramado), do desenvolvimento.

## Como repetir

```bash
python scripts/medir_cotacao_lote.py --lote tests/fixtures/lote_210_val.json \
  --recorte <recorte.pkl> --offline \
  --ligar precos_cesta_coerente precos_atributo_provado --saida depois.json
```

`--completar` volta à rede só pelas consultas que o recorte guarda como falha.
