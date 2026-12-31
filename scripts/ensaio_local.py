#!/usr/bin/env python3
"""
Ensaio da camada SQL num PostgreSQL LOCAL e descartável.

    export GOVDOCS_ENSAIO_PG_PORTA=55432
    export GOVDOCS_ENSAIO_PG_DIRETORIO=/caminho/do/cluster/descartavel
    python scripts/ensaio_local.py --dsn "host=127.0.0.1 port=55432 dbname=... user=..."

Por que isto existe
-------------------
As provas de autorização estavam todas PULANDO por falta de um projeto
Supabase descartável. Um teste que pula não prova nada, e uma matriz de
28 tabelas que ninguém executou é uma promessa, não uma contenção.

Este módulo levanta o schema REAL — as migrações do repositório, sem
cópia nem paráfrase — num Postgres local, e deixa a 0020 aplicada e
exercitável. As provas então RODAM.

O que ele prova, e o que NÃO prova
----------------------------------
PROVA: tudo que vive no banco. Políticas de RLS, `SECURITY DEFINER`,
a matriz papel×evento, a resolução de escopo da aprovação, os GRANTs.
É onde a autorização mora, e é o que estava sem execução.

NÃO PROVA: PostgREST (tradução de HTTP para SQL, códigos PGRST*),
GoTrue (emissão e validação de JWT, `app_metadata` gravável só por
servidor) nem o cliente `supabase-py`. Aqui o JWT é INJETADO via
`request.jwt.claims`, que é exatamente o que o PostgREST faz — mas
quem confere a assinatura é o GoTrue, e ele não está neste ensaio.

Essa fronteira é dita no laudo. Um ensaio que se apresentasse como
completo seria pior que nenhum: passaria a ser usado como se cobrisse
a rede.

Emulação do `auth`
------------------
`auth.uid()` e `auth.jwt()` são reproduzidos com a MESMA definição que
o Supabase usa: leitura de `request.jwt.claims`. Não é uma versão
simplificada — é a implementação, e é por isso que a 0020 roda aqui
sem nenhuma adaptação.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import re
import sys
import uuid

RAIZ = pathlib.Path(__file__).resolve().parent.parent
MIGRACOES = RAIZ / "supabase/migrations"

# As quatro migrações de contenção/autorização são o objeto do ensaio,
# aplicadas NA ORDEM do runbook. As demais são o schema sobre o qual elas
# atuam.
#
# Elas já NÃO têm o sufixo `.NAO_APLICAR`: as três primeiras foram
# aplicadas em produção em 06/09/2026 e a 0021 no ambiente de ensaio.
# Continuam AQUI, e não entre as migrações de schema, porque a ORDEM
# entre elas é o que importa — a 0021 chama funções da 0020, a 0020
# depende do fechamento da 0019.
#
# Ensaiar a 0020 sozinha esconderia uma dependência real: é a 0019 que
# revoga o `EXECUTE ON FUNCTIONS FROM PUBLIC` default, e sem ela toda
# função criada pela 0020 — o gatilho da trilha inclusive — nasce
# executável por `anon`. O ensaio pegou isso na primeira execução.
SEQUENCIA_EM_ENSAIO = (
    "0018_rls_config_app_e_processos.sql",
    "0019_emergencial_fecha_anon.sql",
    "0020_definitiva_supabase_auth_rls.sql",
    # A 0021 entra na sequência, e não entre as migrações de schema,
    # porque DEPENDE da 0020: suas políticas chamam `tenant_do_jwt`,
    # `secretaria_do_jwt` e `e_admin`. Aplicada antes, nem seria
    # criada — e, se fosse, as tabelas de pesquisa de preços nasceriam
    # no mundo pré-0019, onde `anon` ainda tem grant amplo.
    # Destravada nesta rodada (o sufixo saiu), mas continua AQUI e
    # não entre as migrações de schema: a ordem importa mais que a
    # extensão do arquivo.
    "0021_pesquisa_precos.sql",
    # A 0024 entra por ÚLTIMO, e a posição é o conteúdo dela: ela
    # afirma algo sobre o schema inteiro — "nenhum papel de rede tem
    # TRUNCATE em `public`". Aplicada no meio, a afirmação valeria só
    # para as tabelas criadas até ali, e a 0021, que cria mais quatro,
    # decidiria o veredito por acidente de ordem.
    #
    # Ela também não cabe entre as migrações de schema: o glob roda
    # ANTES desta sequência, e lá a 0024 conferiria um mundo em que a
    # 0020 ainda não passou. Passaria — sem ter provado nada.
    "0024_service_role_sem_truncate.sql",
    # A 0025 entra DEPOIS da 0024, e a ordem é o conteúdo de novo: ela
    # cria dez tabelas, e é o `alter default privileges` estreitado pela
    # 0024 que faz cada uma delas NASCER sem TRUNCATE para
    # `service_role`. Invertido, o ensaio provaria a contenção de tabelas
    # que a 0024 já tinha alcançado e deixaria as novas de fora — que é
    # exatamente o defeito que a 0021 cometeu e a 0024 consertou.
    #
    # E, como toda migração desta sequência, ela DEPENDE da 0020: as
    # políticas chamam `tenant_do_jwt()`, `e_admin()` e
    # `pode_ler_processo()`. No glob ela rodaria antes e quebraria por um
    # motivo que não tem nada a ver com o conteúdo dela.
    "0025_multi_prefeituras_servidores_portarias.sql",
    # A 0026 só acrescenta uma coluna a `geracoes`, que existe desde a
    # 0006, então a posição dela é indiferente à contenção. Fica NOMEADA
    # na sequência, em vez de cair no glob, porque a sequência é a
    # declaração de ordem deste ensaio: migração que aparece só pelo
    # glob é migração cuja posição ninguém pensou.
    "0026_geracoes_roteamento.sql",
    # A 0028 entra na sequência pelo motivo que este arquivo já previa
    # por escrito ao falar da 0021: migração que PERDE o sufixo
    # `.NAO_APLICAR` passa a casar com o glob numérico, e lá ela roda
    # ANTES da 0020. As políticas da 0028 chamam `pode_ler_processo`,
    # `tenant_do_jwt` e `e_admin` — no glob o ensaio quebrava com
    # `function does not exist`, por um motivo que não tem nada a ver
    # com o conteúdo dela. Foi exatamente o que aconteceu quando ela
    # foi destravada, e a suíte pegou na primeira execução.
    #
    # Ela também depende da 0024, pela razão da 0025: é o `alter
    # default privileges` estreitado lá que faz `cache_geracoes` NASCER
    # sem TRUNCATE para `service_role` — conferido no catálogo de
    # produção depois da aplicação.
    #
    # Fica ANTES da 0027 porque o que não é livre é a 0027 ser a
    # última. A 0027 é indiferente a esta tabela: ela revoga DELETE de
    # uma lista NOMEADA de treze tabelas da trilha, e `cache_geracoes`
    # não está nela nem na lista de "usadas" que ela confere. E tem de
    # continuar fora das duas: o `invalidar_processo` do cache APAGA, e
    # o aplicativo fala como `service_role`.
    "0028_controle_de_consumo_e_cache.sql",
    # A 0029 (Cotações unificadas) pelo mesmo motivo da 0028: sem o
    # sufixo, o glob a rodaria antes da 0021, cujas tabelas ela altera, e
    # da 0020, cujas funções as políticas dela chamam. Fica antes da 0027
    # porque a 0027 é a última; a tabela nova (`pesquisa_preco_emissoes`)
    # revoga o próprio DELETE/TRUNCATE do `service_role` e confere no
    # bloco final, sem depender da lista nomeada da 0027.
    "0029_cotacoes_unificadas.sql",
    # A 0027 entra por ÚLTIMO e a posição é o conteúdo dela, como na
    # 0024: ela afirma algo sobre o estado FINAL dos privilégios. No
    # meio da sequência, a 0025 — que cria dez tabelas depois — poderia
    # devolver DELETE por default e a conferência da 0027 teria passado
    # sobre um mundo que deixou de existir três linhas abaixo.
    #
    # Ela não depende da 0026: `geracoes` existe desde a 0006, e o
    # `revoke` daqui não sabe nem se importa com as colunas dela. A
    # ordem ENTRE as duas é livre; o que não é livre é a 0027 ser a
    # última.
    "20261015035015_documentos_editor.sql",
    "20261015045831_documentos_editor_proveniencia.sql",
    "20261015122441_documentos_editor_persistencia_g2.sql",
    "20261015124841_documentos_editor_snapshot_institucional.sql",
    "20261015174145_documentos_editor_aprovacao_nativa.sql",
    "20261016041756_documentos_editor_patch_lote.sql",
    "20261016231514_documentos_editor_emissao_nativa.sql",
    "20261017204526_documento_editor_aplicacao_template_nativa.sql",
    "20261018120000_documento_editor_emissao_arp_condicional.sql",
    # A 0030 confere os grants de `processos` (nenhum ao `anon`), que só
    # valem depois da 0019/0020. Pelo glob ela rodaria ANTES delas e
    # reprovaria um mundo que ainda não existe.
    "0030_api_idempotencia_processos.sql",
    # A 0031 também confere grants que só fazem sentido depois da 0019
    # (nada ao `anon`), e usa `tenant_do_jwt()` da 0020 nas políticas.
    "0031_api_jobs.sql",
    # A 0032 só alarga a 0031 e confere o que ela garantiu.
    "0032_api_jobs_relatorio.sql",
    # A 0033 confere que `config_app` continua sem grant e sem política —
    # o que só é verdade depois da 0018/0020.
    "0033_flags_do_app.sql",
    # A 0034 usa `e_admin()` e `tenant_do_jwt()` da 0020 nas políticas e
    # confere grants que só fazem sentido depois da 0019. Antes da 0027,
    # que é a última.
    "0034_base_conhecimento_escrita_admin.sql",
    # A 0035 pelo mesmo motivo da 0034: políticas com `e_admin()` e
    # `tenant_do_jwt()` (0020) e grants que só fazem sentido depois da 0019.
    "0035_cadastro_institucional_admin.sql",
    # A 0036 cria RPCs que chamam a matriz da 0020 e conferem que
    # `authenticated` segue SEM escrita direta — o que só vale depois dela.
    "0036_governanca_escrita_por_rpc.sql",
    # A 0037 chama funções da 0020 e confere que `authenticated` segue sem
    # UPDATE em `fatos_canonicos`: só vale depois dela.
    "0037_fatos_canonicos_transicao_por_rpc.sql",
    # A 0038 confere o RLS das tabelas da Base e `anon` sem acesso, o que só
    # vale depois da 0019/0020, e as RPCs documentais, que vêm das datadas.
    "0038_busca_rag_para_authenticated.sql",
    # A 0039 confere o RLS de `api_jobs` e `anon` sem acesso, o que só vale
    # depois das migrações de contenção.
    "0039_api_jobs_elaboracao.sql",
    # A 0040 confere o RLS de `processos` e `anon` sem leitura: mesma razão.
    "0040_documentos_gerados.sql",
    # A 0041 altera `pesquisas_preco` (0021) e redefine a revisão da 0029;
    # pelo glob rodaria antes das duas.
    "0041_pesquisa_destinatario.sql",
    # A 0042 confere que `anon` e `authenticated` não alcançam o controle da
    # coleta do PNCP e que `service_role` nasce sem DELETE/TRUNCATE nas três
    # tabelas: só vale depois das migrações de contenção (0019, 0024).
    "0042_precos_pncp_indice.sql",
    # A 0043 altera a tabela de contratações da 0042.
    "0043_precos_pncp_termos.sql",
    # A 0044 (índice do BPS) confere que `anon` e `authenticated` não
    # alcançam o controle da importação e que `service_role` fica sem
    # DELETE/TRUNCATE/REFERENCES/TRIGGER: só vale depois da contenção.
    "0044_precos_bps_indice.sql",

    # A 0045 (fila do importador nacional) confere RLS, EXECUTE revogado de
    # PUBLIC e `service_role` sem DELETE: só vale depois da contenção.
    "0045_precos_pncp_fila.sql",
    # A 0046 (referência SINAPI) confere que `anon` e `authenticated` não
    # alcançam o controle da importação e que `service_role` nasce sem
    # DELETE/TRUNCATE: só vale depois das migrações de contenção.
    "0046_precos_sinapi_referencia.sql",
    # A 0047 (referência SEOP-PA) confere o mesmo que a 0046 e o check que
    # impede publicar sem aprovação: só vale depois da contenção.
    "0047_precos_seop_referencia.sql",
    # A 0048 (remuneração SUS, SIGTAP) confere o mesmo que a 0046: só vale
    # depois das migrações de contenção.
    "0048_precos_sigtap_referencia.sql",
    # A 0049 (referência SICRO) confere o mesmo que a 0046: só vale depois
    # das migrações de contenção.
    "0049_precos_sicro_referencia.sql",
    # A 0050 (teto CMED) confere o mesmo que a 0046: só vale depois
    # das migrações de contenção.
    "0050_precos_cmed_teto.sql",
    # A 0051 tira de `authenticated` a resolução de escopo de aprovação
    # (SECURITY DEFINER com tenant em argumento). As provas da trilha de
    # governança sobre `aprovacao` passam a rodar DEPOIS dela: é o que
    # mostra que a chamadora interna segue funcionando.
    "0051_escopo_de_aprovacao_so_por_dentro.sql",
    # A 0052 troca o corpo da busca do índice do PNCP (metade dos termos,
    # pelos raros) mantendo o contrato da 0042; confere grants e search_path.
    "0052_precos_pncp_buscar_termos_raros.sql",
    # A 0053 corrige data de resultado impossível no índice (original
    # preservado) e confere que a coluna nova não ganhou escrita de usuário.
    "0053_precos_pncp_data_resultado_plausivel.sql",
    # A 0054 expõe a frequência das palavras da busca (definer estreito, sem
    # argumento) e a 0052 passa a lê-la: `pg_stats` some para quem tem RLS.
    "0054_precos_pncp_frequencia_dos_termos.sql",
    # A 0055 dá ao regulador do importador a saúde do banco (só contagens e
    # tamanho; definer estreito, EXECUTE só de `service_role`).
    "0055_precos_pncp_saude_do_banco.sql",
    # A 0056 cria a busca enxuta (schema `precos_interno`, por ano, gatilho);
    # a 0057 troca a busca para ela e recusa enxuta incompleta.
    "0056_precos_pncp_busca_enxuta.sql",
    "0057_precos_pncp_buscar_na_enxuta.sql",
    # A 0058 põe a concorrência do importador no controle (rampa sem reiniciar).
    "0058_precos_pncp_controle_concorrencia.sql",
    # A 0059 troca a reserva da fila por uma que usa o índice por fonte.
    "0059_precos_pncp_reservar_por_fonte.sql",
    # A 0060 leva a rampa a 32 executores, o ritmo do Compras.gov ao controle
    # e cria o registro individual das recusas da validação.
    "0060_precos_pncp_escala_e_recusas.sql",
    # A 0061 normaliza o bruto: cabeçalho da contratação uma vez só, conferido.
    "0061_precos_pncp_bruto_normalizado.sql",
    # A 0062 indexa (atualizado_em, id): o `ritmo` do importador sem varrer a fila.
    "0062_precos_pncp_tarefas_atualizado_idx.sql",
    # A 0063 dá à atualização da contratação uma banda e a reserva por banda.
    "0063_precos_pncp_fatia_da_atualizacao.sql",
    # A 0064 cria a busca do índice em camadas (função nova, atrás de flag).
    "0064_precos_pncp_buscar_em_camadas.sql",
    # A 0065 marca quando a linha ficou visível e busca só o que entrou depois.
    "0065_precos_pncp_buscar_novos.sql",
    # A 0066 pagina as mudanças do índice por cursor estável (sonda, flag OFF).
    "0066_precos_pncp_mudancas_paginadas.sql",
    # A 0067 tira o GIN sem leitor de `precos_pncp_resultados` e confere que
    # a coluna e a busca enxuta (0056) continuam — por isso vem depois dela.
    "0067_precos_pncp_sem_indice_de_texto_morto.sql",
    # A verificação externa dos relatórios usa as funções da 0021 nas políticas
    # e confere que nenhum papel de rede escreve nas tabelas dela.
    "20261224010000_relatorios_verificacao.sql",
    # Cotação externa: depende da 0021 e confere que `anon` só executa duas
    # funções dela.
    "0068_cotacao_externa.sql",
    # A 0069 depende das funções da 0020 e das colunas da 0028.
    "0069_geracoes_sem_processo.sql",
    # Proposta assinada e registro manual: troca funções da 0068.
    "20261229030000_cotacao_externa_proposta_assinada.sql",
    # Situação e etapa do processo no banco: lê `documentos_editor`.
    "20261229040000_painel_de_processos.sql",
    # A 0070 refaz o CHECK de tipo da 0029: vem depois dela.
    "0070_evento_cabecalho_editado.sql",
    # Soma dos itens para a lista (QA-08): lê `pesquisa_preco_itens` com RLS.
    "20261231120000_soma_dos_itens_da_pesquisa.sql",
    "0027_service_role_sem_delete_na_trilha.sql",
)


class EnsaioLocal(RuntimeError):
    """A preparação falhou. É erro, nunca skip."""


# ---------------------------------------------------------------------------
# Emulação do ambiente Supabase
#
# Papéis e schema `auth`. As definições de `auth.uid()`/`auth.jwt()` são
# as do Supabase: ler `request.jwt.claims`, que o PostgREST injeta na
# transação. É o que permite a 0020 rodar aqui SEM ADAPTAÇÃO — e uma
# migração que precisasse ser adaptada para o ensaio não estaria sendo
# ensaiada.
# ---------------------------------------------------------------------------
PREAMBULO = """
create extension if not exists pgcrypto;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then
    create role anon nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    create role authenticated nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then
    create role service_role nologin noinherit bypassrls;
  end if;
  -- `supabase_admin` é dono de objetos no Supabase real, e a 0019
  -- ajusta `alter default privileges` PARA ELE além de para `postgres`.
  -- Sem o papel aqui, a 0019 falha — e falhar por papel ausente é
  -- justamente o tipo de coisa que só um ensaio EXECUTADO revela.
  if not exists (select 1 from pg_roles where rolname = 'supabase_admin') then
    create role supabase_admin nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticator') then
    create role authenticator nologin noinherit;
  end if;
end $$;

grant anon, authenticated, service_role to authenticator;

grant usage on schema public to anon, authenticated, service_role;

create schema if not exists auth;
grant usage on schema auth to anon, authenticated, service_role;

-- `auth.users` de verdade tem muito mais colunas; aqui ficam as que a
-- 0020 referencia (a FK de `auth_user_id`) e o `raw_app_meta_data`,
-- que é onde papel/tenant/secretaria moram.
create table if not exists auth.users (
  id uuid primary key default gen_random_uuid(),
  email text unique,
  raw_app_meta_data jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

-- DEFINIÇÃO DO SUPABASE, não uma simplificação.
create or replace function auth.uid() returns uuid
language sql stable as $fn$
  select coalesce(
    nullif(current_setting('request.jwt.claim.sub', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')
  )::uuid
$fn$;

create or replace function auth.jwt() returns jsonb
language sql stable as $fn$
  select coalesce(
    nullif(current_setting('request.jwt.claim', true), ''),
    nullif(current_setting('request.jwt.claims', true), '')
  )::jsonb
$fn$;

create or replace function auth.role() returns text
language sql stable as $fn$
  select coalesce(
    nullif(current_setting('request.jwt.claim.role', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'role')
  )
$fn$;

grant execute on function auth.uid(), auth.jwt(), auth.role()
  to anon, authenticated, service_role;

-- DEFAULT PRIVILEGES DO SUPABASE — a parte que faltava, e que fez o
-- ensaio ser MAIS FROUXO que a realidade.
--
-- O Supabase configura o schema `public` com `alter default privileges
-- ... grant all on tables to postgres, anon, authenticated,
-- service_role`. Sem isso aqui, toda tabela criada no ensaio nascia sem
-- grant nenhum, e uma migração que dependesse do revoke explícito
-- passava — enquanto no Supabase real a mesma tabela nascia com ALL
-- para `service_role`.
--
-- Foi assim que a 0021 chegou a ser aplicada no projeto de ensaio
-- afirmando "não há grant de DELETE para ninguém" e o `service_role`
-- tendo DELETE nas quatro tabelas. O ensaio precisa ser tão permissivo
-- quanto o ambiente que ele imita — senão ele prova o mundo errado.
--
-- ADENDO, medido no Supabase de produção em 06/09/2026: o
-- `pg_default_acl` do schema `public` lá tem DUAS entradas, e qual
-- delas vale depende de QUEM cria a tabela —
--
--   dono `supabase_admin`: `arwdDxtm` a postgres, anon, authenticated
--                          e service_role;
--   dono `postgres`      : `arwdDxtm` só a postgres e service_role.
--
-- As migrações rodam como `postgres`, então na prática vale a segunda,
-- mais estreita. O ensaio reproduz de propósito a PRIMEIRA, que é a
-- mais larga: assim ele acusa todo privilégio que a migração não
-- revogar explicitamente, em vez de depender da circunstância de ter
-- rodado com um dono e não com o outro. Ensaio pessimista gera revoke
-- a mais; ensaio otimista deixa buraco. Foi este ensaio, mais largo
-- que a realidade, que revelou o TRUNCATE de `service_role` que a
-- 0021 não revogava — e que produção de fato concedia.
alter default privileges in schema public
  grant all on tables to postgres, anon, authenticated, service_role;
alter default privileges in schema public
  grant all on functions to postgres, anon, authenticated, service_role;
alter default privileges in schema public
  grant all on sequences to postgres, anon, authenticated, service_role;
"""

# One SQL source. Preserve the default PREAMBULO verbatim, and omit precisely
# its reduced auth.users fixture when the official GoTrue has migrated Auth.
# The shared roles/schema are needed before GoTrue; helpers/default privileges
# remain the canonical Supabase prerequisites after its migrations.
_INICIO_FIXTURE_AUTH = PREAMBULO.index("-- `auth.users` de verdade")
_FIM_FIXTURE_AUTH = PREAMBULO.index("-- DEFINIÇÃO DO SUPABASE")
PREAMBULO_ANTES_AUTH = PREAMBULO[:_INICIO_FIXTURE_AUTH]
PREAMBULO_DEPOIS_AUTH = PREAMBULO[_FIM_FIXTURE_AUTH:]
PREAMBULO_AUTH_REAL = PREAMBULO_ANTES_AUTH + PREAMBULO_DEPOIS_AUTH
AUTH_MIGRACAO_EXIGIDA = "20260831180000"  # official Auth v2.197.0


def exigir_auth_real(cursor) -> None:
    """A reduced fixture or an uninitialized/mismatched GoTrue is not Auth."""
    cursor.execute("select table_name,column_name from information_schema.columns "
                   "where table_schema='auth' and table_name in "
                   "('users','identities','sessions','refresh_tokens')")
    tables = {}
    for table, column in cursor.fetchall():
        tables.setdefault(table, set()).add(column)
    required = {"users": {"id", "email", "encrypted_password", "raw_app_meta_data", "raw_user_meta_data",
                          "aud", "role", "confirmed_at", "last_sign_in_at", "created_at"},
                "identities": {"user_id", "provider", "identity_data"},
                "sessions": {"id", "user_id"},
                "refresh_tokens": {"token", "user_id", "revoked"}}
    if any(not columns.issubset(tables.get(table, set())) for table, columns in required.items()):
        raise EnsaioLocal("Auth real não migrado; fixture reduzida recusada.")
    # GoTrue v2.197 keeps the goose ledger in `public`; Auth data remains in
    # `auth`. Check the pinned official version at its actual upstream path.
    cursor.execute("select version from public.schema_migrations where version::text=%s",
                   (AUTH_MIGRACAO_EXIGIDA,))
    if cursor.fetchone() is None:
        raise EnsaioLocal("Histórico de migrações incompatível com Auth pinado.")


def migracoes_do_schema() -> list[pathlib.Path]:
    """
    As `.sql` aplicáveis, em ordem. `.PENDENTE` e `.NAO_APLICAR` fora.

    E fora também o que já está em `SEQUENCIA_EM_ENSAIO`. Sem esta
    exclusão, uma migração que PERDE o sufixo `.NAO_APLICAR` — como a
    0021 ao ser destravada nesta rodada — passa a casar com o glob e é
    aplicada DUAS vezes: uma aqui, na ordem numérica, e outra na
    sequência. A primeira viria antes da 0020, cujas funções ela chama,
    e o ensaio quebraria com um erro que não tem nada a ver com o
    conteúdo da migração.

    A sequência é a autoridade sobre ordem; o glob cuida do resto.
    """
    em_sequencia = set(SEQUENCIA_EM_ENSAIO)
    return sorted(caminho for caminho
                  in MIGRACOES.glob("[0-9][0-9][0-9][0-9]_*.sql")
                  if caminho.name not in em_sequencia)


def sequencia_em_ensaio() -> list[pathlib.Path]:
    caminhos = []
    for nome in SEQUENCIA_EM_ENSAIO:
        caminho = MIGRACOES / nome
        if not caminho.exists():
            raise EnsaioLocal(f"migração em ensaio não encontrada: {caminho}")
        caminhos.append(caminho)
    return caminhos


# ---------------------------------------------------------------------------
# `.NAO_APLICAR` é para PRODUÇÃO
#
# A extensão existe para impedir que a migração seja aplicada por
# engano no banco real. Aplicá-la num cluster local descartável é o
# oposto disso: é o único jeito de saber se ela funciona antes que
# alguém a aplique de verdade.
#
# A guarda abaixo torna a distinção MECÂNICA, não uma promessa: o DSN
# precisa ser local, e a recusa é explícita.
#
# E "local" não basta: a máquina pode ter OUTRO cluster na porta ao lado.
# Quem ensaia declara porta e diretório de dados do cluster descartável, e
# os dois são conferidos — a porta antes de conectar, o diretório na mesma
# conexão que vai criar, migrar ou descartar. Divergiu, ou não deu para
# conferir, recusa.
# ---------------------------------------------------------------------------
VAR_HOST = "GOVDOCS_ENSAIO_PG_HOST"            # opcional; padrão 127.0.0.1
VAR_PORTA = "GOVDOCS_ENSAIO_PG_PORTA"
VAR_DIRETORIO = "GOVDOCS_ENSAIO_PG_DIRETORIO"

# Sem "localhost": quem o resolve é o sistema, não este arquivo.
_ENDERECOS_LOCAIS = ("127.0.0.1", "::1")
_PARAMETROS_ACEITOS = frozenset({
    "host", "hostaddr", "port", "dbname", "user", "password", "sslmode",
    "connect_timeout"})
# O libpq lê estas do ambiente e elas mudam o destino por fora do DSN.
_AMBIENTE_QUE_DESVIA = (
    "PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGSERVICE",
    "PGSERVICEFILE", "PGSYSCONFDIR", "PGOPTIONS", "PGTARGETSESSIONATTRS")
_NOME_DESCARTAVEL = re.compile(r"[a-z][a-z_]*_[0-9a-f]{12,32}")


@dataclasses.dataclass(frozen=True)
class ClusterEsperado:
    """O cluster descartável, dito por quem o criou. Sem valor padrão."""

    host: str
    porta: int
    diretorio: str

    def __post_init__(self):
        if self.host not in _ENDERECOS_LOCAIS and not self.host.startswith("/"):
            raise EnsaioLocal("Cluster esperado: o host é 127.0.0.1, ::1 ou o "
                              "caminho absoluto do socket.")
        if type(self.porta) is not int or not 1 <= self.porta <= 65535:
            raise EnsaioLocal("Cluster esperado: porta inválida.")
        if not pathlib.PurePath(self.diretorio).is_absolute():
            raise EnsaioLocal("Cluster esperado: o diretório de dados precisa "
                              "ser um caminho absoluto.")

    def ambiente(self) -> dict[str, str]:
        """A declaração, para um processo filho."""
        return {VAR_HOST: self.host, VAR_PORTA: str(self.porta),
                VAR_DIRETORIO: self.diretorio}


def cluster_declarado() -> ClusterEsperado:
    porta = os.environ.get(VAR_PORTA, "").strip()
    diretorio = os.environ.get(VAR_DIRETORIO, "").strip()
    if not re.fullmatch(r"[0-9]{1,5}", porta) or not diretorio:
        raise EnsaioLocal(
            f"Declare {VAR_PORTA} e {VAR_DIRETORIO}: a porta e o diretório de "
            "dados do cluster descartável. Sem eles não há como saber que o "
            "banco do outro lado é o de ensaio.")
    host = os.environ.get(VAR_HOST, "").strip() or "127.0.0.1"
    return ClusterEsperado(host, int(porta), diretorio)


def exigir_dsn_local(dsn: str, esperado: ClusterEsperado | None = None) -> str:
    """
    Recusa, SEM conectar, todo DSN que não seja o do cluster declarado.

    Sem isto, a mesma ferramenta que ensaia serviria para aplicar a
    0020 em produção com uma variável de ambiente trocada. Quem lê o DSN é
    o parser do próprio libpq: URI e chave=valor passam pela mesma regra, e
    nada fica por conta de valor padrão. A mensagem nunca repete o DSN.
    """
    import psycopg

    esperado = esperado or cluster_declarado()
    desvios = [v for v in _AMBIENTE_QUE_DESVIA if os.environ.get(v)]
    if desvios:
        raise EnsaioLocal("Retire do ambiente: " + ", ".join(desvios)
                          + ". O libpq as usa para trocar o destino.")
    try:
        partes = psycopg.conninfo.conninfo_to_dict(dsn)
    except (psycopg.Error, TypeError, ValueError):
        raise EnsaioLocal("DSN ilegível.") from None
    estranhos = sorted(set(partes) - _PARAMETROS_ACEITOS)
    if estranhos:
        raise EnsaioLocal("DSN com parâmetro não aceito: " + ", ".join(estranhos))
    faltam = [c for c in ("host", "port", "dbname", "user") if not partes.get(c)]
    if faltam:
        raise EnsaioLocal("DSN sem " + ", ".join(faltam)
                          + ": o ensaio não usa valor padrão do libpq.")
    if (partes["host"] != esperado.host
            or partes.get("hostaddr", esperado.host) != esperado.host):
        raise EnsaioLocal(f"DSN não é local: o host não é {esperado.host}.")
    if str(partes["port"]) != str(esperado.porta):
        raise EnsaioLocal(f"DSN não aponta para a porta {esperado.porta} do "
                          "cluster de ensaio.")
    return dsn


def confirmar_cluster(conexao, esperado: ClusterEsperado | None = None) -> None:
    """Confere, já conectado e antes de escrever, em que cluster se está."""
    esperado = esperado or cluster_declarado()
    try:
        with conexao.cursor() as cursor:
            cursor.execute("select current_setting('data_directory'), "
                           "current_setting('port')")
            diretorio, porta = cursor.fetchone()
        mesmo = (pathlib.Path(diretorio).resolve()
                 == pathlib.Path(esperado.diretorio).resolve()
                 and str(porta) == str(esperado.porta))
    except Exception as erro:  # noqa: BLE001
        raise EnsaioLocal("Não deu para confirmar o cluster de ensaio: "
                          f"{type(erro).__name__}.") from None
    if not mesmo:
        raise EnsaioLocal("O servidor conectado NÃO é o cluster de ensaio "
                          "declarado (porta ou diretório de dados diferem). "
                          "Nada foi escrito.")


def conectar_ensaio(dsn: str, *, autocommit: bool = True,
                    esperado: ClusterEsperado | None = None):
    """A porta de entrada: valida o DSN, conecta e confirma o cluster."""
    import psycopg

    esperado = esperado or cluster_declarado()
    exigir_dsn_local(dsn, esperado)
    conexao = psycopg.connect(dsn, autocommit=True)
    try:
        confirmar_cluster(conexao, esperado)
        if not autocommit:
            conexao.autocommit = False
    except BaseException:
        conexao.close()
        raise
    return conexao


def exigir_http_local(url: str) -> str:
    """A API do ensaio atende em 127.0.0.1, por http, em porta explícita."""
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{2,5}/?", url or ""):
        raise EnsaioLocal("A URL da API não é a do ensaio local.")
    return url


def exigir_nome_descartavel(nome: str) -> str:
    """Só se cria ou apaga banco com nome sorteado para uma execução."""
    if not _NOME_DESCARTAVEL.fullmatch(nome or ""):
        raise EnsaioLocal("Nome de banco que não é de uma execução descartável.")
    return nome


def criar_banco_descartavel(dsn: str, *,
                            esperado: ClusterEsperado | None = None) -> tuple[str, str]:
    """
    Cria um banco NOVO para esta execução e devolve (dsn_novo, nome).

    Reaproveitar o banco entre execuções faz a segunda rodada morrer em
    `relation already exists` — e, pior, faz uma rodada herdar o estado
    da anterior. Um ensaio que depende de ter sido limpo à mão não é
    reprodutível.
    """
    import psycopg

    nome = f"ensaio_{uuid.uuid4().hex[:12]}"
    with conectar_ensaio(dsn, esperado=esperado) as conexao:
        with conexao.cursor() as cursor:
            cursor.execute(f'create database "{nome}"')
    # psycopg accepts URI and PostgreSQL keyword/value conninfo. Rebuild both
    # forms through libpq's parser so the returned DSN always names the new
    # database and preserves host, port, SSL and timeout options.
    parametros = psycopg.conninfo.conninfo_to_dict(dsn)
    parametros["dbname"] = nome
    novo = psycopg.conninfo.make_conninfo(**parametros)
    return novo, nome


def descartar_banco(dsn_admin: str, nome: str, *,
                    esperado: ClusterEsperado | None = None) -> None:
    """
    Some com o banco da execução.

    Falha do DROP avisa e não derruba; cluster ou nome errado derruba.
    """
    exigir_nome_descartavel(nome)
    try:
        with conectar_ensaio(dsn_admin, esperado=esperado) as conexao:
            with conexao.cursor() as cursor:
                cursor.execute(
                    "select pg_terminate_backend(pid) from pg_stat_activity "
                    "where datname = %s and pid <> pg_backend_pid()", (nome,))
                cursor.execute(f'drop database if exists "{nome}"')
    except EnsaioLocal:
        raise
    except Exception as erro:  # noqa: BLE001
        print(f"  (aviso) banco de ensaio remanescente {nome}: "
              f"{type(erro).__name__}")


def preparar(conexao, *, auth_real: bool = False,
             esperado: ClusterEsperado | None = None) -> dict:
    """
    Levanta o schema inteiro e aplica a 0020. Devolve o relatório.

    Qualquer falha levanta — nunca devolve um banco pela metade, porque
    um ensaio sobre schema incompleto mede outra coisa.
    """
    if type(auth_real) is not bool:
        raise EnsaioLocal("Modo de Auth inválido.")
    confirmar_cluster(conexao, esperado)
    relatorio = {"preambulo": False, "migracoes": [], "em_ensaio": []}
    with conexao.cursor() as cursor:
        if auth_real:
            exigir_auth_real(cursor)
        cursor.execute(PREAMBULO_AUTH_REAL if auth_real else PREAMBULO)
        relatorio["preambulo"] = True

        for arquivo in migracoes_do_schema():
            try:
                cursor.execute(arquivo.read_text(encoding="utf-8"))
            except Exception as erro:  # noqa: BLE001
                raise EnsaioLocal(
                    f"{arquivo.name}: {type(erro).__name__}: {erro}") from erro
            relatorio["migracoes"].append(arquivo.name)

        for alvo in sequencia_em_ensaio():
            try:
                cursor.execute(alvo.read_text(encoding="utf-8"))
            except Exception as erro:  # noqa: BLE001
                raise EnsaioLocal(
                    f"{alvo.name}: {type(erro).__name__}: {erro}") from erro
            relatorio["em_ensaio"].append(alvo.name)
    conexao.commit()
    return relatorio


# ---------------------------------------------------------------------------
# Sessões: virar `authenticated` com um JWT injetado
#
# É o que o PostgREST faz a cada requisição: `set local role` para o
# papel do token e `set local request.jwt.claims` para o conteúdo dele.
# ---------------------------------------------------------------------------
def claims(sub: str, papel: str = "usuario", tenant: str | None = None,
           secretaria: str | None = None,
           papel_governanca: str | None = None) -> str:
    metadados: dict = {"papel": papel}
    if tenant:
        metadados["tenant_id"] = tenant
    if secretaria:
        metadados["secretaria_id"] = secretaria
    if papel_governanca:
        metadados["papel_governanca"] = papel_governanca
    return json.dumps({"sub": sub, "role": "authenticated",
                       "app_metadata": metadados})


def como(cursor, corpo_do_jwt: str, papel_do_banco: str = "authenticated"):
    """Assume a identidade dentro da transação corrente."""
    cursor.execute(f"set local role {papel_do_banco}")
    cursor.execute("select set_config('request.jwt.claims', %s, true)",
                   (corpo_do_jwt,))


def voltar_a_ser_servidor(cursor) -> None:
    cursor.execute("reset role")
    cursor.execute("select set_config('request.jwt.claims', '', true)")


def novo_id() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Vocabulário do veredito
#
# Três estados, os mesmos do ensaio remoto — e três, não dois, porque
# "não consegui" não é "foi negado". Um erro de schema, de sintaxe ou
# de tipo não mede autorização nenhuma; contá-lo como negação faz um
# banco quebrado parecer um banco contido.
#
# Vivia duplicado em `tests/test_ensaio_sql_local.py`. Com a Fase 3 da
# pesquisa de preços passaram a ser dois arquivos de prova usando o
# mesmo classificador, e duas cópias de um veredito de segurança são
# exatamente o tipo de coisa que diverge sem ninguém notar.
# ---------------------------------------------------------------------------
PERMITIDO = "PERMITIDO"
NEGADO = "NEGADO"
INCONCLUSIVO = "INCONCLUSIVO"

# `42501` é insufficient_privilege: a negação inequívoca. `42P17`
# (recursão de política) NÃO entra aqui — é defeito, não decisão.
SQLSTATE_DE_NEGACAO = "42501"


def classificar_sql(erro: Exception) -> str:
    """NEGADO só com `42501`. Todo o resto é INCONCLUSIVO."""
    if getattr(erro, "sqlstate", None) == SQLSTATE_DE_NEGACAO:
        return NEGADO
    return INCONCLUSIVO


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dsn", required=True,
                   help="DSN de um cluster PostgreSQL LOCAL e descartável")
    args = p.parse_args()

    try:
        aberta = conectar_ensaio(args.dsn, autocommit=False)
    except EnsaioLocal as erro:
        print(f"RECUSADO — {erro}")
        return 2

    with aberta as conexao:
        try:
            relatorio = preparar(conexao)
        except EnsaioLocal as erro:
            print(f"PREPARAÇÃO FALHOU — {erro}")
            return 1

    print(f"preâmbulo ................ {relatorio['preambulo']}")
    print(f"migrações do schema ...... {len(relatorio['migracoes'])}")
    for nome in relatorio["migracoes"]:
        print(f"    {nome}")
    print(f"migrações em ensaio ...... {len(relatorio['em_ensaio'])}")
    for nome in relatorio["em_ensaio"]:
        print(f"    {nome}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
