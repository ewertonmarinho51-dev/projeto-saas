"""
Sessão própria do lote (ADR-012) contra o GoTrue e o PostgREST REAIS.

A suposição mais arriscada da correção é o contrato do Auth: o link mágico
gerado pela Admin API vira sessão pelo `verify`, a sessão renova pelo
`refresh_token`, o RLS vê o MESMO usuário, a saída do navegador (`local`)
não derruba o lote e a troca de senha (`global`) derruba. Aqui isso roda
de verdade, sem dublê.
"""

from __future__ import annotations

import base64
import json
import time
import uuid

import httpx
import pytest

from govconect_api.admin_auth import AdminDoAuth
from govconect_api.sessao_lote import (AuthPublico, CofreMemoria, Credencial,
                                       SessaoEncerrada, guardar_sessao_nova)


def _carga(token: str) -> dict:
    parte = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(parte + "=" * (-len(parte) % 4)))


def _entrar(pilha, conta) -> dict:
    r = httpx.post(f"{pilha.url}/auth/v1/token", params={"grant_type": "password"},
                   headers={"apikey": pilha.anon},
                   json={"email": conta.email, "password": conta.senha})
    r.raise_for_status()
    return r.json()


@pytest.fixture
def admin(pilha):
    a = AdminDoAuth(pilha.url, pilha.servidor, legado_de_teste=True)
    yield a
    a.fechar()


def test_sessao_do_lote_e_da_propria_conta_e_o_rls_ve_o_mesmo_usuario(pilha, admin):
    conta = pilha.contas["a1"]
    par = admin.sessao_do_lote(conta.auth_user_id, pilha.anon)
    carga = _carga(par["access_token"])
    assert carga["sub"] == conta.auth_user_id
    assert carga["app_metadata"]["tenant_id"] == conta.tenant_id
    # PostgREST aceita o token e aplica o RLS da conta (vê só o seu tenant)
    r = httpx.get(f"{pilha.url}/rest/v1/api_jobs", params={"select": "tenant_id", "limit": "50"},
                  headers={"apikey": pilha.anon, "Authorization": f"Bearer {par['access_token']}"})
    assert r.status_code == 200
    assert {l["tenant_id"] for l in r.json()} <= {conta.tenant_id}
    AuthPublico(pilha.url, pilha.anon).encerrar(par["access_token"])


def test_renova_e_grava_o_par_novo_no_cofre(pilha, admin):
    conta = pilha.contas["a1"]
    cofre, job = CofreMemoria(), str(uuid.uuid4())
    guardar_sessao_nova(cofre, job, admin.sessao_do_lote(conta.auth_user_id, pilha.anon))
    antes = cofre.ler(job)
    cred = Credencial(job, "", cofre=cofre, auth=AuthPublico(pilha.url, pilha.anon))
    novo = cred.token(forcar=True)
    depois = cofre.ler(job)
    assert novo == depois["access_token"] and depois["refresh_token"] != antes["refresh_token"]
    assert _carga(novo)["sub"] == conta.auth_user_id
    # e renova de novo com o par gravado (a cadeia de renovação funciona)
    assert cred.token(forcar=True) != novo
    cred.encerrar()


def test_sair_do_navegador_nao_derruba_o_lote(pilha, admin):
    conta = pilha.contas["a1"]
    cofre, job = CofreMemoria(), str(uuid.uuid4())
    guardar_sessao_nova(cofre, job, admin.sessao_do_lote(conta.auth_user_id, pilha.anon))
    navegador = _entrar(pilha, conta)
    # o botão "Sair" do Gov Conect: signOut({scope: "local"})
    r = httpx.post(f"{pilha.url}/auth/v1/logout", params={"scope": "local"},
                   headers={"apikey": pilha.anon,
                            "Authorization": f"Bearer {navegador['access_token']}"})
    assert r.status_code in (200, 204)
    cred = Credencial(job, "", cofre=cofre, auth=AuthPublico(pilha.url, pilha.anon))
    assert _carga(cred.token(forcar=True))["sub"] == conta.auth_user_id
    cred.encerrar()


def test_encerrar_todas_as_sessoes_derruba_tambem_a_do_lote(pilha, admin):
    conta = pilha.contas["a1_lote"]
    cofre, job = CofreMemoria(), str(uuid.uuid4())
    guardar_sessao_nova(cofre, job, admin.sessao_do_lote(conta.auth_user_id, pilha.anon))
    navegador = _entrar(pilha, conta)
    # trocar a senha: signOut({scope: "global"})
    httpx.post(f"{pilha.url}/auth/v1/logout", params={"scope": "global"},
               headers={"apikey": pilha.anon,
                        "Authorization": f"Bearer {navegador['access_token']}"}).raise_for_status()
    cred = Credencial(job, "", cofre=cofre, auth=AuthPublico(pilha.url, pilha.anon))
    with pytest.raises(SessaoEncerrada):
        cred.token(forcar=True)


def test_fim_do_lote_encerra_a_sessao_no_auth(pilha, admin):
    conta = pilha.contas["a1"]
    cofre, job = CofreMemoria(), str(uuid.uuid4())
    par = admin.sessao_do_lote(conta.auth_user_id, pilha.anon)
    guardar_sessao_nova(cofre, job, par)
    Credencial(job, "", cofre=cofre, auth=AuthPublico(pilha.url, pilha.anon)).encerrar()
    time.sleep(0.5)
    with pytest.raises(SessaoEncerrada):
        AuthPublico(pilha.url, pilha.anon).renovar(par["refresh_token"])
