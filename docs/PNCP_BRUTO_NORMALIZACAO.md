# Normalização do `bruto` de `precos_pncp_resultados` — preparação

Estado: **preparado, não aplicado** (03/12/2026). Nada aqui muda o banco nem
o importador em produção; a execução é um PR próprio, com migração revisada
(`revisar-migracao`) e ensaio.

## Medido em produção (03/12/2026, 22:40 UTC)

`precos_pncp_resultados`: 1,76 milhão de linhas, **4,84 GB** (~2,75 KB/linha).

| Parte | Tamanho |
|---|---|
| tabela (colunas) | 2,29 GB |
| TOAST (`bruto`) | **2,13 GB** |
| índices | 0,42 GB (`pkey` 147 MB, `contratacao` 147 MB, `busca` 112 MB, `data` 18 MB) |

Amostra de 3.000 linhas (`tablesample`): `bruto` ocupa **1.462 bytes**
armazenado (comprimido). Por componente, medidos isoladamente:

| Componente do `bruto` | bytes | repete? |
|---|---|---|
| `contratacao` (cabeçalho da compra) | 760 | **sim, em cada item da mesma contratação** |
| `item` | 474 | não |
| `resultado` | 847 | não |

`precos_pncp_contratacoes` já tem uma linha por contratação (272 mil), com
47 MB de tabela.

## Proposta

1. **Cabeçalho uma vez por contratação.** Coluna nova
   `precos_pncp_contratacoes.cabecalho jsonb` com o `resumo_da_contratacao`
   exatamente como hoje vai em `bruto.contratacao`, mais
   `cabecalho_hash text` (sha-256 do JSON canônico).
2. **`bruto` novo sem o cabeçalho**: `{"contratacao_ref": {"numero_controle",
   "hash"}, "item", "resultado"}`. Se o cabeçalho da fonte mudar, a linha
   aponta para o hash que valia quando foi coletada — a versão anterior vai
   para `precos_pncp_contratacoes_cabecalhos (numero_controle, hash,
   cabecalho, primeira_em)`, sem nunca sobrescrever.
3. **`hash_linha` não muda de definição**: continua o sha-256 do `bruto`
   COMPLETO (cabeçalho + item + resultado), calculado antes de separar. A
   prova de integridade da linha e a detecção de "inalterada" seguem
   iguais.
4. **Leitura**: `referencia_da_linha` (e a busca da cotação) recompõe o
   `bruto` juntando o cabeçalho pelo hash. Uma função SQL
   `precos_pncp_bruto(id_externo)` devolve o JSON inteiro para auditoria.
5. **Transição sem parar a importação**:
   - fase A: migração aditiva (coluna, tabela de versões, função);
     importador grava os DOIS formatos por uma versão — leitores aceitam
     ambos;
   - fase B: importador grava só o formato novo;
   - fase C: reescrita das linhas antigas em lotes de 5.000, à noite, com o
     regulador (pausa por pressão como qualquer carga), conferindo por lote
     que `hash(bruto recomposto) == hash_linha`; lote que não confere fica
     intacto e é listado.
   - O espaço liberado no TOAST é reaproveitado por linhas novas (o disco do
     Supabase não encolhe sem `VACUUM FULL`/`pg_repack`, que bloqueiam — fora
     do escopo).

## Ganho esperado (estimativa, não medido)

- ~700 bytes a menos por linha nova enquanto a contratação tem vários itens
  (média de resultados por contratação a medir antes da fase A);
- de ~2,75 KB para ~2,0–2,1 KB por preço (−25% a −30%);
- a 25 mil preços/h: de ~70 MB/h para ~50 MB/h; importação de 12 meses
  (estimada em ~25 milhões de linhas) de ~69 GB para ~50 GB.

## Riscos e provas exigidas

- recomposição perfeita: prova de ida e volta (`bruto` → partes → `bruto`)
  em todas as linhas do caso de 210 itens e em amostra de produção;
- leitura antiga intacta: as provas atuais de `referencia_da_linha` e da
  busca passam com os dois formatos;
- nenhuma perda de rastreabilidade: o cabeçalho que valia na coleta é
  recuperável pelo hash, mesmo depois de a fonte mudar;
- RLS e grants da tabela nova iguais aos de `precos_pncp_contratacoes`
  (inventário de contenção).
