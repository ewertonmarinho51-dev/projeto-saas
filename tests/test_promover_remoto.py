"""
O comando forçado da chave do workflow de promoção, e o próprio workflow.

A chave que o GitHub guarda entra no VPS como `promotor` e só alcança
`implantacao/promover_remoto.sh`. Estas provas fixam o que ela consegue
pedir: `promover sha-<12>` em produção e `atual`. Nada de staging, de
`--voltar` ou de comando emendado.

FRONTEIRA: o `sudo` aqui é um substituto que anota o que recebeu. O
sudoers e o `restrict` do authorized_keys são configuração do VPS
(docs/IMPLANTACAO_VPS.md) e não estão em prova.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
SCRIPT = RAIZ / "implantacao" / "promover_remoto.sh"
WORKFLOW = RAIZ / ".github" / "workflows" / "govconect-promover.yml"
BASH = shutil.which("bash")
SHA = "sha-0123456789ab"

SUDO_FALSO = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$SUDO_LOG"
"""


def _rodar(tmp_path: Path, pedido: str | None):
    sudo = tmp_path / "sudo"
    sudo.write_text(SUDO_FALSO, encoding="utf-8", newline="\n")
    sudo.chmod(sudo.stat().st_mode | stat.S_IEXEC)
    log_sudo = tmp_path / "sudo.log"
    log_sudo.touch()
    env = {**os.environ, "SUDO": sudo.as_posix(), "SUDO_LOG": str(log_sudo),
           "PROMOVER": "/opt/promover_govconect.sh",
           "LOG_REMOTO": str(tmp_path / "remoto.log")}
    env.pop("SSH_ORIGINAL_COMMAND", None)
    if pedido is not None:
        env["SSH_ORIGINAL_COMMAND"] = pedido
    r = subprocess.run([BASH, SCRIPT.as_posix()], env=env, capture_output=True,
                       encoding="utf-8", stdin=subprocess.DEVNULL, timeout=30)
    return r, log_sudo.read_text(encoding="utf-8").strip()


def test_promover_vira_o_script_em_producao(tmp_path):
    r, sudo = _rodar(tmp_path, f"promover {SHA}")
    assert r.returncode == 0, r.stderr
    assert sudo == f"-n /opt/promover_govconect.sh {SHA} production"
    assert "ACEITO" in (tmp_path / "remoto.log").read_text(encoding="utf-8")


def test_atual_so_le(tmp_path):
    r, sudo = _rodar(tmp_path, "atual")
    assert r.returncode == 0, r.stderr
    assert sudo == "-n /opt/promover_govconect.sh --atual"


@pytest.mark.parametrize("pedido", [
    None, "", "bash", "promover", f"promover {SHA} --voltar",
    f"promover {SHA} staging", f"promover {SHA}; id", f"promover {SHA}\nid",
    f"promover  {SHA}", "promover sha-0123456789AB", "promover sha-0123456789a",
    "promover sha-0123456789abc", f"atual; promover {SHA}", "atual --voltar",
    f"promover $(id){SHA}",
])
def test_qualquer_outro_pedido_e_recusado_sem_sudo(tmp_path, pedido):
    r, sudo = _rodar(tmp_path, pedido)
    assert r.returncode == 2
    assert sudo == ""
    assert "recusado" in r.stderr


def _wf() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_workflow_so_por_disparo_manual_sem_permissao_e_com_aprovacao():
    wf = _wf()
    gatilhos = wf.get("on") or wf.get(True)      # `on` vira True no YAML 1.1
    assert set(gatilhos) == {"workflow_dispatch"}
    assert wf["permissions"] == {}
    [job] = wf["jobs"].values()
    assert job["environment"] == "production", "é o ambiente que pede aprovação"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_workflow_nao_interpola_entrada_dentro_do_shell():
    """`${{ inputs.versao }}` dentro de `run:` vira injeção de comando."""
    [job] = _wf()["jobs"].values()
    for passo in job["steps"]:
        assert "${{" not in passo.get("run", ""), passo["name"]


def test_workflow_confere_o_host_e_apaga_a_chave():
    [job] = _wf()["jobs"].values()
    passos = {p["name"]: p for p in job["steps"]}
    chamadas = [p["run"] for p in job["steps"] if "ssh " in p.get("run", "")]
    assert len(chamadas) == 2
    for run in chamadas:
        assert "StrictHostKeyChecking=yes" in run and "BatchMode=yes" in run
        assert "IdentitiesOnly=yes" in run
    assert not any("--voltar" in p.get("run", "") for p in job["steps"])
    assert passos["Apagar a chave"]["if"] == "always()"
    conferir = passos["Conferir o pedido"]["run"]
    assert re.search(r"\^sha-\[0-9a-f\]\{12\}\$", conferir)
