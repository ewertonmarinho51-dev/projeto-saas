# Inteligência de recuperação e equivalência de produtos

Camada independente em `src/precos/inteligencia/`. **Nada no motor a chama
ainda**: este documento diz o que ela faz, o que foi medido e como ligá-la.
Sem migração, sem API paga, sem flag nova. Preço não entra em nenhuma decisão.

## Situação em 29/12/2026: sinal de revisão, não filtro

**Auditoria do lote reservado** (26/12, feita pelo dono: 105 itens,
`precos_cesta_coerente` ligada, `classificar == aceito` como filtro da cesta):

| | motor | motor + filtro |
|---|---|---|
| Itens prontos | 20 | 16 |
| Itens com 3 ou mais referências | 30 | 24 |
| Itens sem cesta | 73 | 81 |
| Referências nas cestas | 141 | 106 |
| Tempo do lote | 7,8 s | 39,3 s |

Ganhou 1 item e perdeu 5. Em 65 dos 105 itens alguma consulta falhou no recorte,
igual nos dois lados. Conclusão: **não integrar como filtro**. O lote reservado
já foi usado e não serve mais de validação cega para esta camada.

**O que a segunda rodada mudou**, sem ajustar regra pelos casos do lote:

* O filtro da auditoria exigia `ACEITO`, e assim descartava também o que a
  fonte só *não informa*. Entrou `relevancia.veto`, que aponta apenas o que a
  fonte **contradiz**.
* Causas gerais corrigidas: "azul ou preto", polegada escrita `''`, "E8cm" e
  produto com dois nomes ("PILHA - BATERIA").
* `com_motor=False` não repete as barreiras que a referência já passou.

**Medida limpa, rodada 5** (45 itens do PNCP fora das rodadas 3 e 4, 274 pares,
regras e rótulos em commit antes de medir, motor da `main` de 29/12):

| | certos | errados | dúvida | precisão (IC 95%) | itens com 3+ | … sem erro visto |
|---|---|---|---|---|---|---|
| motor | 68 | 71 | 23 | 0,489 (0,41–0,57) | 21 | 5 |
| motor com atributo provado | 63 | 48 | 18 | 0,568 (0,48–0,66) | 18 | 7 |
| **motor menos o que `veto` aponta** | 61 | 24 | 22 | **0,718** (0,61–0,80) | 17 | 9 |
| camada nova sozinha | 71 | 28 | 21 | 0,717 (0,62–0,80) | 16 | 5 |

De 55 alertas, 47 eram erro do motor, 7 eram referência boa e 1 dúvida. O alerta
achou 47 dos 71 erros. O aviso "não informa" **não** serve de alerta: de 47,
24 eram referência certa e 3 erradas (20 dúvidas).

Mesmo assim o veto tira 1 em cada 10 referências boas e 4 itens deixam de ter
três aceitas. Por isso continua sendo alerta para a pessoa, não exclusão.
Poucos itens com muitos pares pesam no resultado (broca e cadeado: 16 dos 24
erros que passaram).

**Depois de medir**, corrigi a causa de cinco dos sete alertas errados (luva
"de correr", campo "rede hidráulica e esgoto", "lado roscável: não aplicável") e
passei a ler "numeração americana". Na mesma amostra dá 66 certos e 14 errados.
É medida **contaminada**: falta conferir em itens novos. Restam dois alertas
errados, por medida aproximada de grampeador (26 e 28,7 cm contra 28 cm).

**Tempo por par**, 1.541 pares, mesma máquina:

| | primeira vez | repetido |
|---|---|---|
| `classificar`, antes | 1,39 ms | 0,76 ms |
| `classificar`, agora | 1,20 ms | 0,63 ms |
| `veto`, ao lado do motor | **0,56 ms** | **0,07 ms** |

O tempo do lote inteiro não foi remedido: o recorte da auditoria não está aqui.

## Resultado da primeira rodada (motor de 24/12)

O motor da `main` melhorou desde então. Com o de 29/12 a precisão dele nas
rodadas 1 a 4 é 0,801 / 0,636 / 0,352 / 0,680; compare com ela, não com a coluna
`hoje` abaixo.

Quatro amostras de TESTE, 160 itens. Em cada uma as regras foram congeladas em
commit, os pares rotulados às cegas (sem saber que sistema aceitou) e só depois
medidos. `hoje` = motor atual (`rigor=False`); `provado` = flag
`precos_atributo_provado`.

| Rodada | Itens | hoje | provado | **nova** (IC 95%) | Aceitos rotulados da nova: certo / errado / dúvida |
|---|---|---|---|---|---|
| 1 planilhas, v1 | 50 | 0,662 | 0,708 | **0,861** (0,813–0,898) | 217 / 35 / 23 |
| 2 planilhas, v2 | 44 | 0,354 | 0,325 | **0,719** (0,643–0,784) | 110 / 43 / 10 |
| 3 PNCP, v3 | 30 | 0,291 | 0,310 | **0,594** (0,423–0,745) | 19 / 13 / 3 |
| 4 PNCP, v4 | 36 | 0,505 | 0,522 | **0,667** (0,549–0,766) | 46 / 23 / 18 |

Precisão = certos ÷ (certos + errados); dúvida fica fora da conta.

| Somando as quatro | hoje | provado | nova |
|---|---|---|---|
| Referências certas na amostra rotulada | 290 | 230 | **392** |
| Falsos positivos na amostra rotulada | 320 | 243 | **114** |
| Itens com 3 ou mais aceitos | **85** | 68 | 60 |
| … e nenhum erro entre os rotulados | 21 | 18 | **27** |

A soma junta quatro versões das regras: serve para comparar os sistemas, não
para prometer um número.

**O que isso sustenta:** a nova aceita mais referências certas, com pouco
mais de um terço dos falsos, e mais itens chegam a 3 referências sem erro visto
(27 contra 21).
**O que não sustenta:**

* menos itens chegam a 3 aceitos (60 contra 85). Parte dessa diferença são
  cestas que hoje fecham com produto errado; parte é item que passa a pedir
  revisão;
* o ganho não é uniforme. Em **expediente na rodada 2** a nova foi pior:
  0,618 contra 0,694. Em construção foi 0,859 contra 0,252;
* na rodada 3 a cobertura dos bons caiu (0,512 contra 0,679);
* cada amostra nova trouxe erro novo. Não prometa precisão acima de 0,9.

**Correção da rodada 4.** Na primeira gravação, 17 dos 224 rótulos, em sete
itens, saíram diferentes dos decididos na leitura, sem motivo registrado. O erro
foi percebido depois da primeira medição. Valem os decididos antes de medir, e
a tabela usa esses. Com os gravados por engano a nova daria 0,706 e hoje 0,481.

### Cobertura, recuperação e tempo

| Rodada | Cobertura dos bons hoje → nova | Bons no conjunto recuperado hoje → nova |
|---|---|---|
| 1 | 0,344 → 0,561 | 0,823 → 0,762 |
| 2 | 0,350 → 0,382 | 0,886 → 0,678 |
| 3 | 0,679 → 0,512 | 0,704 → 0,861 |
| 4 | 0,402 → 0,398 | 0,925 → 0,993 |

O plano para ao juntar 15 aceitos, então a cobertura e a recuperação da nova
saem subestimadas nos itens fartos. Tempo mediano por item, na bancada: hoje
≈ 0,10 s (0,07 recuperar + 0,02 classificar); nova ≈ 0,08–0,09 s, p95 até 0,16 s.

### Depois dos erros vistos (medida contaminada)

As regras finais foram corrigidas olhando os erros acima. Nas mesmas amostras
dão 0,996 / 0,942 / 1,000 / 0,754. Isso mostra que o erro visto foi corrigido,
**não** qual será a precisão em item novo. As travas acrescentadas depois da
rodada 4 só recusam: nos 1.541 pares rotulados, nenhum aceite novo e oito
aceites errados a menos.

### Grupo do catálogo

94 itens das planilhas, juízo por leitura (`avaliar_grupos.py`):

| | hoje | nova |
|---|---|---|
| Primeiro grupo é de outro produto | 12 | **1** |
| Algum grupo da lista é de outro produto | 40 | **2** |
| Sem grupo (a busca segue pelo texto) | **9** | 17 |

Exemplos de hoje: pincel artístico → pincel predial; linha de pedreiro → linha
de costura; clipe → clipe para aneurisma; óleo de motor → óleo de peroba. A
nova perde grupos certos em compensado de paricá e pistola de cola quente.

## Como funciona

| Módulo | Papel |
|---|---|
| `normalizacao` | abreviação, acento, plural, número brasileiro, medida em unidade única |
| `dicionario` + `.json` | 44 equivalências, 4 atributos, 4 espécies, 10 armadilhas, com trecho real de compra |
| `nucleo` | produto, atributos essenciais e complementares, peça ou serviço que não é o produto |
| `relevancia` | aceito, revisar ou rejeitado, com pontos e motivo escrito |
| `grupos` | grupo confiável ou suspeito; alternativa por dicionário ou por votação |
| `plano` | sete níveis de busca, fusão por posto e prazo |
| `memoria` | decisões de pessoas, por organização, revogáveis |

Regra de decisão: atributo essencial que a fonte **contradiz** rejeita; que ela
**não informa** manda para revisão; só o que confere tudo é aceito. O nível em
que o candidato foi achado nunca o aprova.

O nível semântico existe só como contrato (`MotorSemantico`). **Não foi
medido**: exigiria gerar vetores do índice por API paga. O trigrama corrige a
palavra do item contra o vocabulário, não busca linhas parecidas.

## Integração proposta

Em ordem, cada passo reversível:

1. **Sombra.** Ao lado de `precos_motor_sombra`, rodar `veto(item, ref)`
   sobre as referências já escolhidas e gravar só o diagnóstico. Não muda cesta.
2. **Alerta.** `veto(item, ref)` nas referências que já estão na cesta; se
   devolver um motivo, `motivo.texto` vai para a revisão do servidor. Na medida
   limpa, 47 de 55 alertas eram erro. Não exclui nada sozinho e não use
   `REVISAR` como alerta.
3. **Grupo.** Trocar `Catalogo.pdms_para` por `grupos.escolher`; sem grupo
   confiável, buscar pelo texto.
4. **Recuperação.** `plano.montar` gera listas de até 8 termos aceitas por
   `precos_pncp_buscar_camadas` sem migração; `plano.executar` recebe a função
   de busca.

```python
from src.precos.inteligencia import grupos, plano

bons, suspeitos = grupos.escolher(descricao, catalogo)      # [(código, nome), …]
passos = plano.montar(descricao, codigo=catmat, grupos=[g.codigo for g in bons])
saida = plano.executar(descricao, passos, buscar, unidade=unidade, prazo=estourou)
for c in saida.aceitos:
    c.linha, c.classe.pontos, c.classe.explicacao
```

Os passos 3 e 4 mudam o que é buscado e exigem validação própria com itens
novos: o lote reservado já foi usado na auditoria de 26/12.

## Memória de equivalências

`memoria.Memoria` nasce de uma organização e recusa registro de outra. Vale
para o par exato de textos e unidades, não vira sinônimo, e resolve apenas o
que estava em revisão: medida ou tipo que contradiz continua fora. Revogar
exige autor e motivo; decisões opostas de pessoas diferentes voltam à revisão.

O módulo não grava. **Proposta não aplicada**, a passar por `revisar-migracao`:

```sql
create table public.precos_equivalencias (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references public.tenants(id) on delete restrict,
  chave text not null,                    -- memoria.chave_do_par
  descricao_item text not null,
  descricao_fonte text not null,
  decisao text not null check (decisao in ('serve', 'nao_serve')),
  motivo text,
  autor_id uuid not null,
  criado_em timestamptz not null default now(),
  revogado_por uuid, revogado_em timestamptz, motivo_revogacao text,
  check ((revogado_em is null) = (revogado_por is null)
         and (revogado_em is null) = (motivo_revogacao is null))
);
create index on public.precos_equivalencias (tenant_id, chave);
alter table public.precos_equivalencias enable row level security;
-- políticas por public.tenant_do_jwt(); sem DELETE; UPDATE só para revogar
```

## Desempenho e escala

**Medido** nesta máquina (4 CPUs, PostgreSQL local, 20 consultas por tamanho,
cache quente). Acima do recorte real as linhas são repetição dele.

| Linhas | Índice textual | Índice de trigramas | Busca textual (mediana / p95) | Trigrama nas linhas (mediana / p95) |
|---|---|---|---|---|
| 250 mil | 12 MB | 52 MB | 1,0 / 1,5 ms | 302 / 604 ms |
| 500 mil | 21 MB | 95 MB | 1,3 / 2,8 ms | 612 / 1.365 ms |
| 1 milhão | 38 MB | 175 MB | 1,8 / 3,2 ms | 1.220 / 2.509 ms (1 de 20 passou de 3 s) |

Corrigir a palavra contra 27.852 palavras distintas: mediana 5,9 ms, p95
11,6 ms. Classificar: cerca de 2.100 linhas por segundo por processo.

A busca textual acima é uma consulta simples com limite de 200, **não** a
função de produção. Para ela vale a bancada de `precos-escala/PROGRESSO.md`
(partição por ano): 5 milhões, mediana 157 ms e p95 2,3 s; 10 milhões, 2,9 s e
5,9 s; 20 milhões, acima do teto.

**Projetado, não medido** (índice em proporção às linhas; vocabulário pela
curva ajustada em até 40 mil linhas reais, muito fora do intervalo):

| Linhas | Índice textual | Índice de trigramas | Palavras distintas |
|---|---|---|---|
| 10 milhões | 0,4 GB | 1,7 GB | 0,4 milhão |
| 50 milhões | 1,9 GB | 8,5 GB | 0,9 milhão |
| 100 milhões | 3,7 GB | 17,1 GB | 1,3 milhão |

As linhas repetidas comprimem bem no índice: os tamanhos reais tendem a ser
maiores. Leitura: trigrama sobre as linhas não serve, porque o tempo dobra com
a base e já passa de 1 s em 1 milhão. O custo que manda é o volume dentro da
janela de 12 meses, não o histórico: partição mensal vem antes de qualquer
busca nova. Com um milhão de palavras, a correção em Python precisa ser
remedida ou ir para uma tabela pequena com `pg_trgm`.

## Defeitos achados no motor atual

Na rodada 5 o motor aceitou bloquete de 8 cm por 6 cm, pincel nº 12 por nº 14
e caixa de 12 tesouras por caixa de 30; o último a camada também aceita.

Contornados só dentro desta camada; o motor não foi alterado.

* Clipe: o número só é lido no campo `TAMANHO:`. "CLIPE Nº 2/0" comparado com
  ele mesmo sai como "não informa a numeração" (`atributos._clipe`).
* "Caixa 4 x 2" e "(CAIXA + 2 MÓDULOS)" são lidos como embalagem com N peças.
* "PASTA A - Z" não é lida como AZ; "(APENAS MÓDULO)" vira tipo "apenas".
* "TESOURA SEM PONTA" sai como contradição de "pontas arredondadas".
* `_SINONIMOS` tem pares duvidosos: PILHA/BATERIA, FITILHO/BARBANTE,
  MARCADOR/CANETA, GRAMPOMOL/BINDER.

## Limites

* Rótulos por leitura assistida de uma pessoa só, sem segunda conferência. As
  descrições dos itens de TESTE foram vistas ao inspecionar perfis e grupos.
* O corpus é um recorte por família (até 1.500 linhas por família, 01/03 a
  22/12/2026), não o índice inteiro. Compras.gov não foi consultado ao vivo.
* `hoje` é o teto do motor atual: não aplica preço, data nem CV.
* Erros conhecidos que continuam: bloquete em que "10 cm" bate com a largura;
  pistola de cola quente que não informa o bastão; tinta de caneta sem ponta.
* Item "sem aba" e fonte calada: aceita. Só "com aba" escrito contradiz.
* "Chata × chanfrada", "artístico" e "composto" ficam em revisão por falta de
  evidência escrita.

## Reproduzir

```bash
cd scripts/bench_inteligencia
./banco.sh                            # PostgreSQL local descartável
python avaliar.py medir 5             # 1 a 5; versões guardadas: resultado_teste*_vN.json
python avaliar_grupos.py
python desempenho.py                  # ~2 min
python minerar_dicionario.py --conferir
python -m pytest -q ../../tests/test_inteligencia_produtos.py
```

Provas: 80. Trinta e quatro mutações do código (onze na segunda rodada), todas
detectadas; as três correções
da revisão do PR (negação, "OU" repetido, revogação) falham sem o conserto.
