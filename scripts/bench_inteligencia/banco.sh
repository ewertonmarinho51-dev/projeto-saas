#!/usr/bin/env bash
# Postgres LOCAL e descartável com a função de busca REAL do repositório (0064).
# Uso: banco.sh <pasta de dados> <porta>
set -euo pipefail
PASTA=${1:-/var/tmp/pgirp}; PORTA=${2:-5544}
RAIZ=$(cd "$(dirname "$0")/../.." && pwd)
BIN=$(ls -d /usr/lib/postgresql/*/bin | tail -1)
como() { if [ "$(id -u)" = 0 ]; then su postgres -s /bin/bash -c "$1"; else bash -c "$1"; fi; }
if [ ! -f "$PASTA/PG_VERSION" ]; then
  mkdir -p "$PASTA"; [ "$(id -u)" = 0 ] && chown postgres "$PASTA"
  como "$BIN/initdb -D $PASTA -A trust -E UTF8 --locale=C.UTF-8 >/dev/null"
fi
como "$BIN/pg_ctl -D $PASTA status >/dev/null || $BIN/pg_ctl -w -D $PASTA -o '-p $PORTA -k /tmp -c shared_buffers=256MB -c max_wal_size=8GB -c fsync=off' -l $PASTA/log start >/dev/null"
P="psql -h /tmp -p $PORTA -U postgres -v ON_ERROR_STOP=1 -q"
$P -c "select 1" >/dev/null
$P <<'SQL'
do $$ begin
  if not exists (select 1 from pg_roles where rolname='anon') then create role anon; create role authenticated; create role service_role; end if;
end $$;
create extension if not exists pg_trgm;
create schema if not exists precos_interno;
create table if not exists public.precos_pncp_resultados(
  id_externo text primary key, descricao text, descricao_busca text, unidade text,
  codigo_catalogo text, plataforma text, uf char(2), data_resultado date, vigente boolean default true,
  bruto jsonb, cabecalho_hash text,
  busca tsvector generated always as (to_tsvector('portuguese', coalesce(descricao_busca,''))) stored);
create table if not exists precos_interno.busca(
  id_externo text not null, dia date not null, data_resultado date, uf char(2),
  vigente boolean not null, busca tsvector not null, primary key(id_externo, dia));
create index if not exists busca_gin on precos_interno.busca using gin(busca);
create or replace function public.precos_pncp_bruto_completo(b jsonb, h text) returns jsonb language sql immutable as 'select b';
SQL
# as funções REAIS, do repositório: frequências (0054) e busca em camadas (0064)
python3 - "$RAIZ" <<'PY' | $P
import pathlib,sys,re
m=pathlib.Path(sys.argv[1])/"supabase/migrations"
t=(m/"0054_precos_pncp_frequencia_dos_termos.sql").read_text()
print(re.search(r"create or replace function public\.precos_pncp_frequencias\(\).*?\n\$\$;",t,re.S).group(0))
t=(m/"0064_precos_pncp_buscar_em_camadas.sql").read_text()
print(re.search(r"create or replace function public\.precos_pncp_buscar_camadas\(.*?\nend\n\$\$;",t,re.S).group(0))
PY
echo "pronto: host=/tmp port=$PORTA user=postgres"
