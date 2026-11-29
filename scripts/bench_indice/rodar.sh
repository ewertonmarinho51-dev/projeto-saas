#!/usr/bin/env bash
# Bancada de carga do índice do PNCP (isolada). Uso: rodar.sh "1000000 5000000 10000000 20000000"
# Requer: docker, python com psycopg, sudo (para esvaziar o cache do SO).
set -euo pipefail
AQUI="$(cd "$(dirname "$0")" && pwd)"
VOLUMES="${1:-1000000 5000000 10000000 20000000}"
LARGO_ATE="${LARGO_ATE:-5000000}"        # a tabela larga (2,2 KB/linha) só até aqui: disco do runner
DADOS="${DADOS:-/mnt/bench-pg}"
SAIDA="${SAIDA:-$AQUI/resultados}"
NOME=bench-pg
export BENCH_DSN="host=127.0.0.1 port=5433 dbname=postgres user=postgres password=bench"
export BENCH_CONTEINER="$NOME"
# tetos (minutos): a carga e cada medição; estourou, a fase morre e o resto segue
TETO_CARGA="${TETO_CARGA:-150}"
TETO_MEDIDA="${TETO_MEDIDA:-40}"
log() { echo "[$(date -u +%H:%M:%S)] $*"; }
medir() { timeout "${TETO_MEDIDA}m" python "$AQUI/medir.py" "$@" || log "medição interrompida ($?)"; }
mkdir -p "$SAIDA"
sudo mkdir -p "$DADOS" && sudo chmod 777 "$DADOS"

docker build -q -t bench-pg-rum - <<'EOF'
FROM postgres:17
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-17-rum && rm -rf /var/lib/apt/lists/*
EOF

# A instância de produção: ~1 GB de RAM, shared_buffers 256 MB, work_mem 3,5 MB
docker rm -f "$NOME" >/dev/null 2>&1 || true
docker run -d --name "$NOME" --memory=1g --memory-swap=1g -p 127.0.0.1:5433:5432 \
  -e POSTGRES_PASSWORD=bench -v "$DADOS:/var/lib/postgresql/data" bench-pg-rum \
  -c shared_buffers=256MB -c effective_cache_size=768MB -c work_mem=3500kB \
  -c maintenance_work_mem=256MB -c max_wal_size=8GB -c checkpoint_timeout=30min \
  -c synchronous_commit=off -c jit=off >/dev/null
for i in $(seq 1 60); do docker exec "$NOME" pg_isready -q && break; sleep 1; done
psql() { docker exec -i "$NOME" psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }
psql < "$AQUI/esquema.sql"

REINICIAR="docker restart $NOME >/dev/null && sleep 3"
LIMPAR="sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'"
tamanhos() {
  psql -At -c "select json_object_agg(relname, pg_size_pretty(pg_total_relation_size(oid)))
               from pg_class where relname in ('largo','enxuto','enxuto_ano',
               'largo_busca_gin','enxuto_busca_gin','enxuto_busca_rum') or relname like 'enxuto_ano_%'"
}
cronometro() { local t0=$SECONDS; "$@"; echo $((SECONDS - t0)); }

for V in $VOLUMES; do
  log "=== volume $V"
  psql -c "drop index if exists enxuto_busca_gin; drop index if exists enxuto_busca_rum; drop index if exists largo_busca_gin"
  LARGO=""; [ "$V" -le "$LARGO_ATE" ] && LARGO="--largo"
  [ -z "$LARGO" ] && psql -c "truncate largo"
  log "carga até $V"
  timeout "${TETO_CARGA}m" python "$AQUI/carga.py" --ate "$V" $LARGO || log "carga interrompida ($?)"
  log "índice GIN"
  t_gin=$(cronometro psql -c "create index enxuto_busca_gin on enxuto using gin (busca); analyze enxuto")
  VARS="enxuto:raros"
  if [ -n "$LARGO" ]; then
    psql -c "create index largo_busca_gin on largo using gin (busca); analyze largo"
    VARS="$VARS largo:antiga largo:raros enxuto:raros+largo"
  fi
  log "medindo GIN: $VARS"
  medir --volume "$V" --referencia enxuto:antiga --variantes $VARS \
    --reiniciar "$REINICIAR" --limpar "$LIMPAR" --saida "$SAIDA/v$V-gin.json"
  # (C) RUM no lugar do GIN
  psql -c "drop index enxuto_busca_gin"
  t_rum=$(cronometro psql -c "create index enxuto_busca_rum on enxuto using rum (busca rum_tsvector_ops); analyze enxuto")
  log "medindo RUM (índice em ${t_rum}s)"
  medir --volume "$V" --referencia enxuto:antiga --variantes enxuto:rum \
    --reiniciar "$REINICIAR" --limpar "$LIMPAR" --saida "$SAIDA/v$V-rum.json"
  psql -c "drop index enxuto_busca_rum"
  # (D) enxuta particionada por ano
  psql -c "truncate enxuto_ano; insert into enxuto_ano select id_externo, data_resultado, uf, vigente, busca from enxuto;
           create index if not exists enxuto_ano_busca_gin on enxuto_ano using gin (busca); analyze enxuto_ano"
  psql -c "create index enxuto_busca_gin on enxuto using gin (busca); analyze enxuto"
  log "medindo partição por ano"
  medir --volume "$V" --referencia enxuto:antiga --variantes enxuto_ano:raros \
    --reiniciar "$REINICIAR" --limpar "$LIMPAR" --saida "$SAIDA/v$V-ano.json"
  echo "{\"volume\": $V, \"gin_s\": $t_gin, \"rum_s\": $t_rum, \"tamanhos\": $(tamanhos)}" > "$SAIDA/v$V-tamanhos.json"
  cat "$SAIDA/v$V-tamanhos.json"
  psql -c "truncate enxuto_ano"
  df -h "$DADOS" | tail -1
done
log "=== fim"
