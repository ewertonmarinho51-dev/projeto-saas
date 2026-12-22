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


def test_conferir_so_le_os_conteineres(tmp_path):
    r, sudo = _rodar(tmp_path, "conferir")
    assert r.returncode == 0, r.stderr
    assert sudo == "-n /opt/promover_govconect.sh --conferir"


@pytest.mark.parametrize("pedido", [
    None, "", "bash", "promover", f"promover {SHA} --voltar",
    f"promover {SHA} staging", f"promover {SHA}; id", f"promover {SHA}\nid",
    f"promover  {SHA}", "promover sha-0123456789AB", "promover sha-0123456789a",
    "promover sha-0123456789abc", f"atual; promover {SHA}", "atual --voltar",
    f"promover $(id){SHA}", "conferir --voltar", "conferir; id",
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
    chamadas = [p["run"] for p in job["steps"] if "ssh -i" in p.get("run", "")]
    assert len(chamadas) == 2
    for run in chamadas:
        assert "StrictHostKeyChecking=yes" in run and "BatchMode=yes" in run
        assert "IdentitiesOnly=yes" in run
    assert not any("--voltar" in p.get("run", "") for p in job["steps"])
    assert passos["Apagar a chave"]["if"] == "always()"
    conferir = passos["Conferir o pedido"]["run"]
    assert re.search(r"\^sha-\[0-9a-f\]\{12\}\$", conferir)


# ---------------------------------------------------------------------------
# A conferência do workflow, rodada com um `ssh` falso
# ---------------------------------------------------------------------------
OK = {
    "api": f"ghcr.io/x/govconect-api:{SHA} running healthy 0",
    "worker": f"ghcr.io/x/govconect-worker:{SHA} running - 0",
    "web": f"ghcr.io/x/govconect-web:production-{SHA} running healthy 0",
}


def _conferir(tmp_path: Path, linhas: dict):
    binarios = tmp_path / "bin"
    binarios.mkdir()
    saida = tmp_path / "rodando.txt"
    saida.write_text("".join(f"{s} {v}\n" for s, v in linhas.items()),
                     encoding="utf-8", newline="\n")
    for nome, corpo in (("ssh", f'[ "${{@: -1}}" = conferir ] && cat "{saida.as_posix()}"'),
                        ("sleep", "true")):
        f = binarios / nome
        f.write_text(f"#!/usr/bin/env bash\n{corpo}\n", encoding="utf-8", newline="\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    [job] = _wf()["jobs"].values()
    [passo] = [p for p in job["steps"] if p["name"] == "Conferir o que está rodando"]
    resumo = tmp_path / "resumo.md"
    env = {**os.environ, "PATH": f"{binarios.as_posix()}{os.pathsep}{os.environ['PATH']}",
           "VERSAO": SHA, "ALVO": "promotor@vps", "GITHUB_STEP_SUMMARY": str(resumo)}
    return subprocess.run([BASH, "-e", "-c", passo["run"]], env=env, capture_output=True,
                          encoding="utf-8", stdin=subprocess.DEVNULL, timeout=30)


def test_conferencia_passa_com_os_tres_rodando(tmp_path):
    r = _conferir(tmp_path, OK)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("servico, linha", [
    ("worker", f"ghcr.io/x/govconect-worker:{SHA} restarting - 3"),
    ("worker", f"ghcr.io/x/govconect-worker:{SHA} running - 2"),
    ("worker", f"ghcr.io/x/govconect-worker:{SHA} exited - 0"),
    ("worker", "ghcr.io/x/govconect-worker:sha-ffffffffffff running - 0"),
    ("worker", "ausente - - -"),
    ("web", f"ghcr.io/x/govconect-web:production-{SHA} running unhealthy 0"),
    ("api", f"ghcr.io/x/govconect-api:{SHA} running starting 0"),
    ("web", f"ghcr.io/x/govconect-web:staging-{SHA} running healthy 0"),
    ("api", f"ghcr.io/x/outro-govconect-api:{SHA} running healthy 0"),
])
def test_conferencia_reprova_servico_que_nao_esta_de_pe(tmp_path, servico, linha):
    r = _conferir(tmp_path, {**OK, servico: linha})
    assert r.returncode == 1, r.stdout
    assert f"::error::{servico}:" in r.stdout


def test_conferencia_reprova_servico_que_sumiu_da_saida(tmp_path):
    r = _conferir(tmp_path, {k: v for k, v in OK.items() if k != "worker"})
    assert r.returncode == 1
