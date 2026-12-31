# Verificação de relatórios: implantação

Decisão: ADR-013. Tudo nasce desligado (`flag_relatorio_verificacao = off`):
migração e imagem nova não mudam nenhum relatório.

## Ordem

1. **Migração** `20261224010000_relatorios_verificacao.sql`. Só acrescenta
   (duas tabelas, funções, bucket privado, uma flag); a conferência final
   desfaz tudo se algo faltar. Depois, conferir:

   ```sql
   select id, public, file_size_limit from storage.buckets where id = 'relatorios-emitidos';
   -- uma linha, public = false
   select count(*) from pg_policies where schemaname = 'storage';
   -- 0 em 23/12/2026: nenhuma política dá acesso ao bucket
   ```

   O limite global de upload do projeto (Storage → Settings) tem de ser de
   50 MB ou mais; ele vale acima do limite do bucket.
2. **Chave.** Supabase → Settings → API Keys → nova chave secreta, nome
   `verificacao_relatorios`. É uma chave SÓ para isto: a API não sobe se ela
   repetir a da Admin API ou a documental.
3. **`/etc/govdocs/api.env`** (lido pela API e pelo worker; o worker descarta a
   chave ao subir):

   | Variável | Valor |
   |---|---|
   | `GOVCONECT_VERIFICACAO_KEY` | a chave do passo 2 |
   | `GOVCONECT_URL_PUBLICA` | `https://govconect.com` (é o padrão) |

   **`/etc/govdocs/env`** (Streamlit): só `GOVCONECT_URL_PUBLICA`, se o
   endereço for outro. Ele usa a credencial de servidor que já tem.

   O endereço vai IMPRESSO no QR: trocar de domínio depois exige manter o
   antigo redirecionando `/verificar/*`.
4. **Imagens** de app, API, worker e web, do MESMO commit, e o **Caddy**. A
   promoção não toca no Caddy, e sem a rota nova `/verificar` cai no Streamlit,
   que responde 200 a qualquer caminho (por isso a conferência olha o texto).
   Com o `Caddyfile.convivencia` deste commit em `implantacao/`:

   ```bash
   docker compose up -d --force-recreate caddy   # só `up -d` não relê o arquivo
   ```

   Conferir:

   ```bash
   curl -s https://govconect.com/verificar | grep -c 'Confira um relatório'   # 1 ou mais
   curl -s https://govconect.com/verificar/0000-0000-0000-0000 | grep -o 'data-situacao="[a-z]*"'
   # inexistente: chave e migração certas.  indisponivel: falta chave ou migração.
   ```
5. **Ligar**, só depois de o passo 4 responder `inexistente`:

   ```sql
   update public.config_app set valor = 'on' where chave = 'flag_relatorio_verificacao';
   ```
6. **Caso real**: emitir um relatório resumido em PDF, ler o QR com o celular,
   conferir o arquivo baixado na página e ver a linha em "Relatórios emitidos".
   O Storage de verdade só é exercido aqui: na pilha de testes ele é falso.

## Desligar

`flag_relatorio_verificacao = off`. Os relatórios voltam a sair sem código, e os
já emitidos continuam verificáveis. **Não** tirar a chave da API: a consulta dos
documentos em circulação passaria a responder "indisponível". `rollback.sql`
tem o resto, comentado: apagar as tabelas quebra a verificação de tudo que já
saiu.

## Sinais no log da API

| Linha | Causa provável |
|---|---|
| `verificacao_storage status=` | bucket ausente, chave sem acesso ou limite de upload do projeto |
| `verificacao_rpc ... codigo=PGRST202` | migração não aplicada, ou esquema não recarregado |
| `verificacao_hash_divergente` | o original arquivado não é mais o registrado: investigar |

## Custo

Cada download novo guarda um original (o caminho é o hash: repetir não ocupa
mais espaço). Não há limpeza automática. Acompanhar o uso do Storage do plano.
