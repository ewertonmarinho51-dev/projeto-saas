#!/usr/bin/env bash
# ###########################################################
#  Comando FORÇADO da chave do workflow "Gov Conect - promover"
#
#  Instalado pelo dono, como root, FORA do clone do repositório:
#
#      install -o root -g root -m 755 implantacao/promover_remoto.sh \
#          /usr/local/sbin/govconect-promover-remoto
#
#  e preso à chave em ~promotor/.ssh/authorized_keys:
#
#      command="/usr/local/sbin/govconect-promover-remoto",restrict ssh-ed25519 AAAA... github-promover
#
#  `restrict` tira shell, túnel, agente e X11: a chave só chega aqui. O
#  pedido vem em SSH_ORIGINAL_COMMAND e só três formas passam:
#
#      promover sha-<12 hex>   → sudo -n promover_govconect.sh <sha> production
#      atual                   → sudo -n promover_govconect.sh --atual
#      conferir                → sudo -n promover_govconect.sh --conferir
#
#  `--voltar` e staging NÃO passam: voltar de propósito continua sendo
#  decisão de quem está no terminal. O sudoers libera ao `promotor` só o
#  script de promoção (docs/IMPLANTACAO_VPS.md).
# ###########################################################
set -euo pipefail

PROMOVER="${PROMOVER:-/opt/govdocs/implantacao/promover_govconect.sh}"
SUDO="${SUDO:-sudo}"
LOG="${LOG_REMOTO:-/var/log/govconect-promocoes-remotas.log}"
pedido="${SSH_ORIGINAL_COMMAND:-}"

registrar() {
  printf '%s %s %q\n' "$(date -u +%FT%TZ)" "$1" "$pedido" >> "$LOG" 2>/dev/null || true
}

if [[ "$pedido" == "atual" ]]; then
  exec "$SUDO" -n "$PROMOVER" --atual
fi

if [[ "$pedido" == "conferir" ]]; then
  exec "$SUDO" -n "$PROMOVER" --conferir
fi

if [[ "$pedido" =~ ^promover\ (sha-[0-9a-f]{12})$ ]]; then
  registrar "ACEITO"
  exec "$SUDO" -n "$PROMOVER" "${BASH_REMATCH[1]}" production
fi

registrar "RECUSADO"
echo "recusado: só 'promover sha-<12 hex>', 'atual' ou 'conferir'" >&2
exit 2
