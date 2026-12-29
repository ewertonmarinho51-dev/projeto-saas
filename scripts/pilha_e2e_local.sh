#!/usr/bin/env bash
# Pilha E2E DESCARTÁVEL na máquina de quem desenvolve: a mesma do job
# `web-e2e` do CI (Postgres + GoTrue + PostgREST + API + worker + web), só
# com contas e dados fictícios. Nunca recebe credencial nem URL de produção.
#
#   scripts/pilha_e2e_local.sh subir      # sobe o que faltar (build do web incluso)
#   scripts/pilha_e2e_local.sh ambiente   # exports para rodar o Playwright
#   scripts/pilha_e2e_local.sh parar      # derruba SÓ o que este script subiu
#
# Requisitos: um Postgres 16 com pgvector DESCARTÁVEL, declarado por você em
# GOVCONECT_RLS_PG_DSN, GOVDOCS_ENSAIO_PG_PORTA e GOVDOCS_ENSAIO_PG_DIRETORIO
# (sem padrão: o ensaio confere os três antes de escrever), redis-server, LibreOffice, Node 24 e os binários
# pinados do CI (GOVCONECT_GOTRUE_TAR e GOVCONECT_POSTGREST_BIN). A chave
# anônima da pilha vale 1 h: rodada mais longa pede `parar` e `subir`.
set -euo pipefail
raiz="$(cd "$(dirname "$0")/.." && pwd)"
d="${PILHA_DIR:-${TMPDIR:-/tmp}/govconect-pilha-e2e}"; mkdir -p "$d"
py="${PILHA_PYTHON:-python3}"
export GOVCONECT_RLS_PG_DSN="${GOVCONECT_RLS_PG_DSN:?declare o Postgres descartável}"
export GOVDOCS_ENSAIO_PG_PORTA="${GOVDOCS_ENSAIO_PG_PORTA:?declare a porta do Postgres descartável}"
export GOVDOCS_ENSAIO_PG_DIRETORIO="${GOVDOCS_ENSAIO_PG_DIRETORIO:?declare o diretório de dados do Postgres descartável}"
export GOVCONECT_E2E_ESTADO="$d/pilha-e2e.json" PYTHONUTF8=1 NEXT_TELEMETRY_DISABLED=1 RUNNER_TEMP="$d"

campo() { "$py" -c 'import json,sys;print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$GOVCONECT_E2E_ESTADO" "$1"; }
# Cada serviço num grupo próprio: `parar` leva os filhos junto.
servico() { local n="$1"; shift; setsid nohup "$@" >"$d/$n.log" 2>&1 </dev/null & echo $! >"$d/$n.pid"; }
esperar() { for _ in $(seq 1 90); do curl -fs -o /dev/null "$1" && return 0; sleep 1; done; echo "não respondeu: $1 (logs em $d)" >&2; return 1; }

parar() {
  for n in web worker api motor redis pilha; do
    [ -f "$d/$n.pid" ] || continue
    kill -TERM -- "-$(cat "$d/$n.pid")" 2>/dev/null || true
    for _ in $(seq 1 40); do kill -0 -- "-$(cat "$d/$n.pid")" 2>/dev/null || break; sleep 0.25; done
    rm -f "$d/$n.pid"
  done
  rm -f "$GOVCONECT_E2E_ESTADO"
}

subir() {
  : "${GOVCONECT_GOTRUE_TAR:?aponte para o tar do GoTrue}" "${GOVCONECT_POSTGREST_BIN:?aponte para o PostgREST}"
  [ ! -f "$d/pilha.pid" ] || { echo "já há uma pilha em $d: rode 'parar' antes" >&2; exit 1; }
  cd "$raiz/apps/api"
  servico redis redis-server --port 6379 --bind 127.0.0.1 --save '' --appendonly no
  servico pilha "$py" tests_rls/pilha.py --estado "$GOVCONECT_E2E_ESTADO"
  for _ in $(seq 1 120); do [ -s "$GOVCONECT_E2E_ESTADO" ] && break; sleep 1; done
  [ -s "$GOVCONECT_E2E_ESTADO" ] || { tail -30 "$d/pilha.log" >&2; exit 1; }
  local url anon servidor; url="$(campo url)"; anon="$(campo anon)"; servidor="$(campo servidor)"
  local comum=(env APP_ENV=test SUPABASE_URL="$url" SUPABASE_KEY="$anon" PYTHONPATH=.:../..
    REDIS_URL=redis://127.0.0.1:6379/0 GOVCONECT_FONTES_COLETA=indice
    OPENAI_API_KEY=motor-falso-do-ci OPENAI_MODEL=modelo-falso
    OMNIROUTE_ENABLED=1 OMNIROUTE_BASE_URL=http://127.0.0.1:8099/v1)
  servico motor "$py" tests_rls/motor_falso.py --porta 8099
  servico api "${comum[@]}" GOVCONECT_LIMITE_POR_MINUTO=10000 PRICE_RESEARCH_ENABLED=1 \
    GOVCONECT_GOVERNANCA_ESCRITA=1 GOVCONECT_GOVBOT=1 GOVCONECT_WORDCRAFT_WORKSPACE=1 \
    GOVCONECT_PILHA_DESCARTAVEL=1 GOVCONECT_PILHA_SESSAO_LOTE_KEY="$servidor" \
    "$py" -m uvicorn govconect_api.asgi:app --host 127.0.0.1 --port 8000
  servico worker "${comum[@]}" "$py" -m celery -A govconect_api.fila:celery worker --pool=solo \
    --concurrency=1 --loglevel=WARNING --without-gossip --without-mingle
  esperar http://127.0.0.1:8000/health/ready
  cd "$raiz/apps/web"
  # Segunda tentativa: o CLI do Next pode interromper a primeira só para avisar
  # de versão com vulnerabilidade conhecida (o aviso fica em build.log).
  local construir=(env GOVCONECT_VITRINE=1 NEXT_PUBLIC_SUPABASE_URL="$url" NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY="$anon" npm run build)
  "${construir[@]}" >"$d/build.log" 2>&1 || "${construir[@]}" >>"$d/build.log" 2>&1 || { tail -40 "$d/build.log" >&2; exit 1; }
  servico web env GOVCONECT_API_URL=http://127.0.0.1:8000 GOVCONECT_SITE_URL=http://localhost:3000 \
    PRICE_RESEARCH_ENABLED=1 GOVCONECT_GOVBOT=1 GOVCONECT_VITRINE=1 npx next start -p 3000
  esperar http://localhost:3000/
  echo "pilha de pé; logs em $d"
}

case "${1:-}" in
  subir) subir ;;
  parar) parar ;;
  ambiente) echo "export GOVCONECT_E2E_ESTADO=$GOVCONECT_E2E_ESTADO GOVCONECT_E2E_API_PID=$d/api.pid" ;;
  *) echo "uso: $0 subir|parar|ambiente" >&2; exit 2 ;;
esac
