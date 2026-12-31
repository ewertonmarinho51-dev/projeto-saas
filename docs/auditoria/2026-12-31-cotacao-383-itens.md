# Auditoria individual dos 83 itens incompletos — cotação de 383 itens

**Data:** 31/12/2026 · **Cotação:** `6b478c27…` (amostra autorizada) · **Último lote:** 28/12/2026, terminado às 20:26 UTC, em 2.658 s (44 min 18 s)
**Método:** consultas somente leitura com `statement_timeout` e limite, só nessa cotação. Lemos contagens, motivos gravados, a melhor referência retida e o desfecho da última busca de cada item (`busca_concluida`). Não saíram fornecedor, CNPJ nem órgão.

## 1. Números conferidos (todos batem com a auditoria anterior)

| Indicador | Valor |
|---|---|
| Itens | 383 |
| Com preço estimado | 313 |
| Concluídos estatisticamente (`review`) | 300 → 245 `pronto_para_revisao` + 55 `revisar_atipico` |
| Incompletos | 83 |
| Incompletos com 2 referências selecionadas | 13 |
| Sem preço | 70 |
| `manual_review` nesses 70 | 948 |
| Itens com alguma referência | 383 |
| Cobertura automática (300/383) | 78,33% |

**Desfecho da última busca dos 83:** 52 `revisar_similaridade`, 18 `revisar_cv`, 11 `amostra_insuficiente`, 2 `consulta_parcial`.

## 2. Legenda das causas (pedido da missão)

A ausência real de referência compatível · B falha de recuperação · C falha de normalização · D unidade/embalagem não reconhecida · E falsa incompatibilidade técnica · F referência corretamente retida/rejeitada · G dispersão excessiva (CV > 25% ou atípico sem decisão) · H duplicidade · I falha de indexação/atualização · J limitação de fonte

Cada item recebe **uma causa principal** e, quando há, uma secundária. "Recuperação" indica o que pode tirar o item da pendência **sem afrouxar critério**:
- **mais dados**: vigília, importador ou cotação direta;
- **correção geral**: código;
- **decisão do servidor**: o caso já está em revisão, com comparativo.

Colunas: sel/cand/rev/rej = selecionadas / candidatas / em revisão manual / rejeitadas.

## 3. Resultado individual

| Nº | Item (resumo) | Desfecho | sel/cand/rev/rej | Causa | Retenção relevante (motivo gravado) | Recuperação |
|---|---|---|---|---|---|---|
| 2 | Aço CA-50 12,5/16 mm, vergalhão 12 m | similaridade | 0/0/13/0 | F | Fontes com bitola 3/8" ≈ 9,5 mm: "não comprova bitola 12,5/16 mm" | mais dados |
| 3 | Aço CA-50 20/25 mm, vergalhão 12 m | similaridade | 0/0/12/0 | F | Fonte CA-50 1/2" (12,5 mm) ≠ 20/25 mm | mais dados |
| 4 | Aço CA-50 32 mm, vergalhão 12 m | similaridade | 0/0/8/0 | F | Fonte CA-50 1/4" ≠ 32 mm | mais dados |
| 7 | Aço CA-60 4,2/5,0 mm dobrado e cortado | similaridade | 0/0/11/0 | B | Melhor retida é "guilhotina" — a busca trouxe outro produto | busca por "CA-60" e bitola |
| 15 | Aditivo impermeabilizante pega normal | revisar_cv | 0/0/15/1 | G (H) | 5 preços idênticos ao item, de R$ 35,00 a R$ 139,83, triagem SMALL_SAMPLE/DISPERSION; 1 duplicata da mesma linha | decisão do servidor |
| 16 | Aditivo impermeabilizante pega ultrarrápida 18 L | similaridade | 2/0/10/2 | A (H) | 2 selecionadas; demais são "aditivo de polissacarídeos" (tipo não informado); 2 duplicatas | mais dados |
| 30 | Betoneira 600 L 10 CV | similaridade | 0/0/13/0 | G | 2 preços comparáveis muito distantes (R$ 14.387 × R$ 37.285) | mais dados |
| 31 | Bloquete intertravado 16 faces 10 cm 35 MPa | amostra insuf. | 0/0/4/18 | F | Fonte do mesmo modelo sem espessura (4); 18 com outra espessura | mais dados |
| 32 | Bomba submersível trifásica 3,75 HP | similaridade | 0/0/10/3 | F | Fontes "bomba hidráulica" sem "submersível" | mais dados |
| 37 | Bucha nylon sem aba S4 | similaridade | 0/0/13/0 | G | Mesmo produto, 2 preços: R$ 0,13 × R$ 1,14 (provável preço de pacote × unidade) | decisão do servidor |
| 38 | Bucha nylon sem aba S5 | revisar_cv | 0/0/13/1 | G (F) | Série proposta com CV de 107,62%; melhor fonte é "com aba" | decisão do servidor |
| 58 | Bucha de redução PVC roscável 1 1/2"×1" | similaridade | 2/0/10/0 | A | 2 selecionadas; demais são buchas de aço ou alumínio | mais dados |
| 59 | Bucha de redução PVC roscável 1"×1/2" | revisar_cv | 0/0/14/0 | G | 4 preços do mesmo item, R$ 2,45 de mediana, R$ 4,07 fora | decisão do servidor |
| 62 | Cabo 1 condutor 750 V 1,0 mm² | similaridade | 0/0/10/0 | F | Melhor fonte é bipolar 2 × 1,5 | mais dados |
| 65 | Cabo 1 condutor 750 V 16 mm² | revisar_cv | 0/5/11/0 | E + G | "Não comprova 1 condutor" em fonte "750 V, 16 mm²" (corrigido no #303); série com CV de 29,04% | #303 + decisão |
| 67 | Cabo 1 condutor 750 V | similaridade | 2/1/10/0 | A (E) | 2 selecionadas; retenção "1 condutor" (corrigida no #303) | #303 + mais dados |
| 68 | Cabo 1 condutor 750 V | similaridade | 2/0/10/0 | A (E) | Idem | #303 + mais dados |
| 70 | Cabo 1 condutor 0,6/1 kV × 750 V 50 mm² | similaridade | 0/0/11/0 | A | Uma fonte idêntica, sozinha: "menos de 2 preços na série" | mais dados |
| 72 | Cabo 1 condutor 750 V 70 mm² | similaridade | 0/0/10/0 | F | Melhor fonte tem seção 10 mm² | mais dados |
| 73 | Cabo flexível PVC 750 V 2 × 1,5 mm² | revisar_cv | 0/0/13/0 | G (D) | 3 preços de mesmo texto, R$ 1,99 × mediana R$ 3,78; 10 com "unidades de grandezas diferentes" | decisão do servidor |
| 87 | Caixa de passagem elétrica de piso PVC | similaridade | 0/0/10/4 | F | Fontes de caixa de aterramento/inspeção | mais dados |
| 106 | Cavadeira articulada 120 mm, cabo 120 cm | similaridade | 0/0/10/10 | F | Cavadeira "para eliminar brotas"; medidas diferentes | mais dados |
| 112 | Compensado de paricá 10 mm 1,60×2,20 | amostra insuf. | 0/0/11/10 | F | Fonte "compensado 10 mm 1,60×2,20" não diz paricá (espécie muda o preço); outras são de pinho | mais dados |
| 113 | Compensado de paricá 12 mm 1,60×2,50 | amostra insuf. | 0/0/2/10 | F | Curupixá; espessura 10 mm | mais dados |
| 114 | Compensado de paricá 15 mm | amostra insuf. | 0/0/11/10 | F | Pinho | mais dados |
| 115 | Compensado de paricá 18 mm | amostra insuf. | 2/0/10/10 | A (F) | 2 selecionadas; demais de pinho | mais dados |
| 116 | Compensado de paricá 20 mm | amostra insuf. | 0/0/11/10 | F | Pinho, 15 mm | mais dados |
| 117 | Compensado de paricá 3 mm | amostra insuf. | 2/0/10/10 | A (F) | 2 selecionadas | mais dados |
| 118 | Compensado de paricá 30 mm | amostra insuf. | 2/0/10/10 | A (F) | 2 selecionadas | mais dados |
| 119 | Compensado de paricá 6 mm | amostra insuf. | 2/0/10/10 | A (F) | 2 selecionadas | mais dados |
| 123 | Desmoldante para formas, balde 18 L | similaridade | 0/0/10/0 | B (D) | Melhor retida: "blocos de construção em madeira" (KIT) | busca |
| 150 | DPS classe II 1 polo 175 V 90 kA | revisar_cv | 0/0/15/0 | J (G) | Fonte truncada em "CORRENTE MÁXIMA" (não comprova 90 kA); 3 completas dispersas | decisão do servidor |
| 155 | DPS classe II 385 V 20 kA | similaridade | 0/0/10/0 | A | 1 fonte idêntica: "menos de 2 preços" | mais dados |
| 156 | DPS classe II 385 V 30 kA | similaridade | 0/0/10/0 | A | Idem | mais dados |
| 157 | DPS classe II 385 V 45 kA | revisar_cv | 0/0/12/0 | G | CV de 83,24%; R$ 205,03 contra R$ 62,43 de mediana | decisão do servidor |
| 158 | DPS classe II 385 V 90 kA | similaridade | 0/0/11/0 | G | 2 fontes idênticas, CV de 34,87% | decisão do servidor |
| 159 | DPS classe II 460 V 20 kA | similaridade | 0/0/11/0 | G | 2 fontes idênticas, CV de 52,63% | decisão do servidor |
| 160 | DPS classe II 460 V 30 kA | similaridade | 0/0/10/0 | A | 1 fonte idêntica | mais dados |
| 162 | DPS classe II 460 V 90 kA | similaridade | 0/0/10/0 | A | 1 fonte idêntica | mais dados |
| 167 | Facão terçado 17" | similaridade | 0/0/11/0 | A (F) | 1 fonte idêntica ("terçado 17 POL"); demais "para mato 16" | mais dados |
| 168 | Fechadura auxiliar porta externa inox | similaridade | 2/0/10/0 | A | 2 selecionadas; demais sem "auxiliar" | mais dados |
| 170 | Fecho de segurança tipo batom latão | revisar_cv | 0/0/14/0 | G | 3 fontes idênticas ao item, CV de 146,78% | decisão do servidor |
| 177 | Furadeira de impacto 1/2" 2.750 rpm | similaridade | 0/0/11/1 | F | Mandril 3/8" ou "furadeira e parafusadeira" | mais dados |
| 178 | Graxa lubrificante 1 kg | similaridade | 0/0/12/1 | G (E, D) | 2 "graxa lubrificante" com CV de 54,81%; as demais "graxa … lítio NLGI 2" retidas por não escreverem "lubrificante" (redundância) | decisão do servidor |
| 180 | Haste de aterramento 6,00 m 5/8" | similaridade | 0/0/10/10 | F | Hastes de 2,40 m e 3,00 m | mais dados |
| 185 | Interruptor bipolar simples 10 A | similaridade | 2/0/10/0 | A (F) | 2 selecionadas; demais "simples tecla dupla" | mais dados |
| 200 | 2 interruptores simples + tomada 2P+T | revisar_cv | 0/0/16/0 | G | 5 fontes idênticas: R$ 6,99 a R$ 24,58 | decisão do servidor |
| 202 | 2 interruptores simples + 1 paralelo | similaridade | 0/0/17/0 | A (J) | 1 fonte completa ("menos de 2 preços"); 2 truncadas sem "4"×2"" | mais dados |
| 203 | 3 interruptores simples, 4"×2" | revisar_cv | 0/0/24/0 | G | 4 fontes idênticas: R$ 5,90 / 9,76 / 9,85 / 17,89 | decisão do servidor |
| 206 | Joelho de redução PVC roscável 1"×3/4" | similaridade | 0/0/11/0 | A | 1 fonte (sem a redução); "menos de 2 preços" | mais dados |
| 228 | Joelho PVC soldável 90° 60 mm marrom | revisar_cv | 0/0/28/0 | G | 5 fontes idênticas: R$ 9,99 a R$ 30,00 | decisão do servidor |
| 229 | Joelho PVC soldável 90° 85 mm marrom | similaridade | 0/0/28/0 | G (A) | 2 preços comparáveis: R$ 110,59 × R$ 72,80 | mais dados |
| 231 | Joelho PVC 45° DN 40 esgoto | revisar_cv | 0/5/12/1 | G | 5 candidatas de R$ 1,61 a R$ 2,55 + R$ 6,26 extremo; a série proposta teve CV de 84,14% | decisão do servidor; recomposição a investigar (4 candidatas de R$ 2,15 a R$ 2,55 formariam cesta coerente) |
| 250 | Lâmpada LED 7 W bulbo E27 | similaridade | 0/0/15/0 | F (G) | Fonte "bulbo PAR 20" (outro formato); 2 preços distantes | mais dados |
| 254 | Lixa para madeira grão 180 (cód. fabricante) | revisar_cv | 0/0/13/1 | G | Fonte idêntica; CV de 52,10% | decisão do servidor |
| 255 | Lixa para madeira grão 150 (cód. colado) | consulta parcial | 0/0/10/0 | J (C) | Fonte caiu na consulta; código e grão colados no texto ("…775150") | reprocessar |
| 257 | Lixadeira angular p/ concreto 1.400 W | similaridade | 0/0/10/0 | F | "Lixadeira pneumática Roloc" | mais dados |
| 259 | Lona plástica preta 150 micras | revisar_cv | 0/5/8/0 | G | Série com CV de 195,39% (rolos × metro) | decisão do servidor |
| 284 | Luva de vaqueta (par) | revisar_cv | 0/7/55/9 | G (D) | 24 na triagem; 12 "unidades de grandezas diferentes"; conversões de caixa | decisão do servidor |
| 294 | Maçaneta alavanca reta oca zamac (par) | similaridade | 0/0/12/0 | G | 2 fontes idênticas: R$ 23,06 × R$ 50,00 | decisão do servidor |
| 295 | Maderite resinado 6 mm 1,10×2,20 | similaridade | 0/0/12/0 | E | "Maderite para forma 6 mm … cola fenólica" retido por não dizer "resinado" (é sinônimo técnico) | decisão do servidor |
| 296 | Martelo de soldador / picador | consulta parcial | 0/0/11/0 | J (A) | Fonte caiu; 1 preço | reprocessar |
| 305 | Parafusadeira com fio 2/8" | similaridade | 0/0/10/0 | B | Melhor retida: "martelete" | busca |
| 306 | Parafuso nº 06 (pacote 100) | similaridade | 0/0/21/12 | F (A) | Fontes "parafuso francês 5/16×2"; o item não diz o tipo de parafuso | qualificar o item |
| 307 | Parafuso nº 07 (pacote 100) | similaridade | 0/0/20/11 | F (A) | Idem | qualificar o item |
| 308 | Parafuso nº 08 (pacote 100) | similaridade | 0/0/21/12 | F (A) | Idem | qualificar o item |
| 309 | Parafuso nº 10 (pacote 100) | similaridade | 0/0/21/12 | F (A) | Idem | qualificar o item |
| 310 | Parafuso nº 12 (pacote 100) | similaridade | 0/0/20/11 | F (A) | Idem | qualificar o item |
| 316 | Porta de alumínio 2,10×0,70 com portal | similaridade | 0/7/17/10 | F | Fonte idêntica sem portal ("não comprova portal incluso"); 10 com 800 mm | decisão do servidor |
| 317 | Porta de compensado naval com portal 70×210 | similaridade | 0/0/13/0 | B (F) | Melhor retida é chapa de compensado | busca |
| 318 | Porta de compensado naval com portal 90×210 | similaridade | 0/0/10/0 | B (F) | Idem | busca |
| 339 | Quadro de distribuição PVC de embutir | similaridade | 0/0/10/0 | B | Melhor retida: quadro com moldura para sala de aula | busca |
| 342 | Rejunte cimentício cores variadas | revisar_cv | 0/0/18/1 | G | 2 fontes idênticas: R$ 14,00 × R$ 7,62 (CV de 39,16%) | decisão do servidor |
| 343 | Roçadeira costal FS220 | similaridade | 0/0/10/0 | F | Fonte é a lâmina da roçadeira (acessório) | mais dados |
| 346 | Seixo lavado (m³) | amostra insuf. | 2/2/14/0 | A (J) | O Jev mandou 3 das 5 escolhidas para revisão ("seixo fino/médio" × "seixo lavado"); as reservas (R$ 255,50 e R$ 320,00) ficaram SEM parecer por orçamento de consultas e não podem repor a cesta | decisão do servidor ou teto do Jev (§5.2) |
| 348 | Serrote 26" | similaridade | 0/0/18/2 | A | 1 fonte idêntica ("menos de 2 preços") | mais dados |
| 349 | Solda em barra estanho-chumbo 50/50 | similaridade | 0/0/10/0 | F | Fontes de fio para eletrônica | mais dados |
| 350 | Solda em vareta foscoper 2,5 mm × 500 mm | revisar_cv | 0/0/16/2 | G | 6 preços: R$ 2,77 contra R$ 11,25 de mediana (unidade × kg provável) | decisão do servidor |
| 351 | Solda estanho/cobre fio 2,5 mm carretel 500 g | similaridade | 0/0/14/0 | F (D) | Solda "em barra 300 mm"; conversão de embalagem | mais dados |
| 359 | Telha residencial 2,44×1,10 6 mm | similaridade | 2/0/11/17 | A (F) | 2 selecionadas; "TELHA 6MM" sem medida | mais dados |
| 360 | Telha residencial 3,66×1,10 6 mm | similaridade | 0/0/11/19 | A | 1 fonte idêntica | mais dados |
| 372 | Conjunto 2 tomadas 2P+T 10 A 4"×2" | revisar_cv | 0/0/13/0 | G | 2 fontes idênticas: R$ 12,63 × R$ 7,00 | decisão do servidor |
| 373 | Treliça TR 8 L leve 6 m | amostra insuf. | 2/0/11/4 | A | 2 selecionadas | mais dados |

## 4. Consolidação por causa principal

| Causa | Itens | Leitura |
|---|---:|---|
| A | 23 | Há referência compatível, mas menos que 3. Só dado novo resolve: vigília, importador ou cotação direta |
| F | 26 | O que a busca trouxe é outro produto ou outra medida; a retenção está certa |
| G | 23 | Referências do mesmo item com preços dispersos; a regra de CV > 25% bloqueia, como deve |
| B | 6 | A busca trouxe outra família de produto (guilhotina, martelete, blocos de madeira, quadro escolar, chapa) |
| E | 2 | Falsa incompatibilidade: cabo 750 V "sem 1 condutor" (#65, corrigido no #303) e maderite "cola fenólica" × "resinado" (#295) |
| J | 3 | Fonte caiu na consulta (#255, #296) ou texto da fonte truncado (#150) |
| C, D, H, I | 0 principais | Aparecem como secundárias: duplicatas da mesma linha (H, já tratadas pelo Jev), unidade fora do dicionário (D), código colado no texto (C) |

> Soma 83. O critério é o motivo dominante gravado; a causa secundária fica entre parênteses na tabela.

## 5. Causas gerais encontradas e o que foi feito

1. **Cabo de 750 V sem "1 condutor" escrito** (E): #65 e as retenções secundárias de #67 e #68. O PR #303 trata o caso de forma conservadora: vale só sem sinal de PP, paralelo, multipolar, "2 x" ou 1 kV. Revisado e atualizado com a `main`; 160 provas de equivalência verdes.
2. **Teto de consultas ao Jev (5 por item, 60 por cotação) esgota cedo** (J, limitação de custo configurada). Na última rodada de cada item desta cotação, **5.037 análises ambíguas ficaram sem parecer por orçamento**, e o Jev respondeu 51. Reserva sem parecer não repõe a cesta depois do Jev (#346). A regra de não deixar entrar o que ninguém analisou está certa; o efeito é de orçamento. **Decisão do Ewerton**: subir o teto custaria, pelo custo unitário gravado (~US$ 0,000045 por consulta), ~US$ 0,23 por cotação de 383 itens, mais latência (~2,7 s por consulta, em paralelo). Não alterado.
3. **"(CAIXA + 2 MÓDULOS)" lido como caixa com 2 unidades** (D): a composição de um conjunto montado vira contagem de embalagem. O caso "caixa 4×2 pol" já estava corrigido no código em produção. Efeito pequeno nesta cotação.
4. **Itens A (23)**: é a frente da vigília (#307). O preço novo que o importador traz entra na mesma cotação sem nova coleta manual. Está mesclada; a implantação espera aprovação.

5. **Seletor V2 (#283) em produção — confirmado**: nas 383 últimas buscas da cotação, `motor_selecao = v2` com a política `2026-11-10.teto-5.4`. Não há caminho legado ativo no modo automático (`cotacoes.py`: `motor_v2=politica is not None`).

Nenhuma exceção por número de item, descrição ou cotação foi criada.

## 6. Meta de cobertura: o que é honesto dizer

- Hoje são **300/383 (78,33%)**. A meta de 95% (≥ 364) pede **+64 itens**.
- Dos 83, **26 são F** e não devem virar "concluídos": seria falsa equivalência. **23 são G**: a regra de CV > 25% é para bloquear, e a decisão é do servidor.
- O teto que se alcança sem afrouxar critério vem de A, B, E e J, com dado novo e correção geral: **até +34 itens** (A 23 + B 6 + E 2 + J 3), ou ~87%. Isso é um teto, não um resultado.
- Para passar disso sem fabricar resultado, o caminho é o servidor decidir os G com o comparativo, já gravado, ou qualificar itens vagos como "parafuso nº 06" sem tipo.

## 7. Os 300 concluídos: falsa equivalência

**Método.** Nos 300 itens concluídos estatisticamente há 1.409 referências na cesta (`selected`/`warning`). Um filtro objetivo no banco separou 175 delas, em 64 itens: as que não trazem na descrição algum número que o item traz (medida, bitola, polos, comprimento). Li as 175 uma a uma, só pela descrição pública e pela unidade. CV baixo não foi critério.

**O filtro só pega divergência numérica.** Produto errado sem número diferente (ex.: a descrição de bloco de concreto colada à de forro) escapa dele. A contagem abaixo é **piso**, não total.

| Nº | Item | Referência na cesta que diverge | Atributo |
|---|---|---|---|
| 43 | Bucha furo 8 mm + parafuso 4,8 × 50 | S12 5/16" × 80; S10 6,10 × 65; S6 4,20 × 40 | medida (3 refs) |
| 76 | Cabo PVC 750 V, 3 condutores 1,5 mm² | cabo "tipo: unipolar" | condutores |
| 77 | Cabo PVC 750 V, 3 condutores 4 mm² | cabo "tipo: unipolar" | condutores |
| 130 | Disco de desbaste 9" | disco 7" | diâmetro |
| 135 | Disjuntor DIN monopolar 6–32 A | disjuntor de alta tensão tripolar 5.000 A | produto/polos |
| 139 | Disjuntor DIN monopolar 40–50 A | disjuntor de alta tensão tripolar 5.000 A | produto/polos |
| 163 | Dobradiça 3" × 2 1/2" | "altura 1 1/2, largura 3" | medida (dúvida) |
| 175 | Forro PVC liso 20 cm | forro **frisado**; 2 descrições de bloco de concreto com o forro colado | acabamento / fonte (J) |
| 182 | Haste p/ gancho 1/4" × 30 cm, telha metálica | 1/4" × **40 cm**, fibrocimento | comprimento (4 refs) |
| 184 | Haste p/ gancho 5/16" × 35 cm | 5/16" × 40 cm | comprimento |
| 230 | Joelho soldável 90° 50 mm | joelho **45°** | ângulo |
| 261 | Spot para 1 lâmpada | spot para **2** lâmpadas | contagem |
| 270 | Luva de correr soldável "40M" (40 mm) | luvas de 20 mm e 25 mm | diâmetro (5 refs) |
| 313 | Piso cerâmico PEI ≥ 4 | PEI ≥ 3 | classe |
| 356 | Telha fibra de vidro 0,50 × 2,44 m | 1,10 × 3,05 m | medida |
| 357 | Telha fibrocimento 2,44 × 0,50 m 4 mm | comprimento 1,22 m (2 refs; uma de 5 mm) | medida |
| 377 | Tubo PVC soldável 32 mm, 6 m | tubo **PPR**, 3 m | material/comprimento |
| 379 | Tubo PVC soldável 50 mm, água fria | tubo de esgoto, branco, 3 m, leve | aplicação/comprimento |

**Resultado: pelo menos 18 itens dos 300 (6%) têm alguma referência de outro produto ou medida na cesta**, cerca de 30 referências (≥ 2% das 1.409). Esses itens não devem ser aceitos sem conferência; o comparativo está na tela de cada um. Não foi recalculado quanto cada preço muda sem essas referências.

**Barreira por atributo depois desta auditoria** (`especificacao`, usada por `atributos.conflito` na busca e na emissão): passam a contradizer o diâmetro em polegada (disco 9" × 7"), o ângulo (joelho 90° × 45°), cada medida do nome (o tubo de 32 mm × 6 m perdia para o de 25 mm × 6 m porque os 6 m conferiam) e a largura e o comprimento da fita (25 mm × 48 mm). As equivalências abaixo seguem passando. Provas em `tests/test_atributos_medida_angulo.py`, com mutação.

**Comparação com as equivalências comerciais**, que NÃO são erro e ficaram fora da tabela:
- vergalhão de 10 mm com 3/8", 8 mm com 5/16" e 6,3 mm com 1/4";
- fita crepe de 25 mm com 24 mm;
- protetor "acima de 22 dB" para pedido "acima de 21 dB";
- disjuntor de 20 A ou 30 A dentro da faixa de 6 a 32 A.

### A camada #280 sobre estes casos (medida independente)

Rodei `relevancia.veto`, a camada do #280 que entrou em modo de observação, sobre 20 dessas referências erradas e sobre 12 corretas da mesma amostra:

| | casos | com alerta |
|---|---:|---:|
| referência errada na cesta | 20 | **13** (65%) |
| referência correta | 12 | **3** (25%) |

- **Os 3 alarmes falsos**:
  - erro de digitação no item: "DISJUNTO", "920 GRAUS";
  - "acima de 22 dB" lido como divergência de "acima de 21 dB".
- **Os 7 erros que passaram sem alerta**:
  - "unipolar" contra "3 condutores";
  - 1 × 2 lâmpadas;
  - PEI 3 × 4;
  - PPR;
  - esgoto;
  - uma das telhas de 1,22 m.

A amostra foi escolhida por mim, por isso é viesada e pequena. A conclusão é a mesma do #280: **sinal para o servidor, não filtro**.

Com a flag `precos_inteligencia_alerta` ligada, o alerta passa a ser gravado em toda cotação. A medida em produção fica então contínua.
