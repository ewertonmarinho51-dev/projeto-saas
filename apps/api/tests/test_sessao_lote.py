"""
Sessão própria do lote (ADR-012): a cotação continua com o navegador
fechado, a sessão do usuário vencida e falha recuperável no caminho.

Causa provada em produção (27/11/2026, cotação de 383 itens): os lotes
morriam com 22–34 itens porque o worker usava o token de 1 h do usuário.
Aqui se prova cada peça da correção sem rede: a abertura da sessão (só da
própria conta), a renovação gravada antes do uso, a fatia com continuação,
a trava de um executor só, a falha recuperável que não encerra o lote e o
zelador que devolve à fila o lote parado.
"""

import base64
import json
import time

import httpx
import pytest

from govconect_api import coleta, coleta_worker, sessao_lote
from govconect_api.admin_auth import AdminDoAuth, ErroAdminAuth
from govconect_api.sessao_lote import (AuthPublico, CofreMemoria, Credencial,
                                       SessaoEncerrada)
from src import streamlit_opcional
from src.precos import cotacoes

from apoio_jwt import TENANT_A, USUARIO_A
from test_coleta import JOB, P, _job, banco, dominio, emissor  # noqa: F401 — fixtures


def _token(exp_em: float, sub: str = USUARIO_A) -> str:
    carga = base64.urlsafe_b64encode(json.dumps({"exp": exp_em, "sub": sub}).encode()
                                     ).decode().rstrip("=")
    return f"cabecalho.{carga}.assinatura"


class AuthFalso(AuthPublico):
    def __init__(self, *, recusar=False, fora=False, validade=3600, agora=time.time):
        super().__init__("https://exemplo.supabase.co", "publica")
        self.renovacoes, self.encerradas = [], []
        self.recusar, self.fora, self.validade, self.agora = recusar, fora, validade, agora

    def renovar(self, refresh_token):
        self.renovacoes.append(refresh_token)
        if self.fora:
            raise sessao_lote.RenovacaoIndisponivel("fora")
        if self.recusar:
            raise SessaoEncerrada("revogada")
        n = len(self.renovacoes)
        return {"access_token": _token(self.agora() + self.validade) + f"-{n}",
                "refresh_token": f"renovacao-{n}"}

    def encerrar(self, access_token):
        self.encerradas.append(access_token)


def _cofre_com_sessao(exp_em: float, **extra) -> CofreMemoria:
    cofre = CofreMemoria()
    sessao_lote.guardar_sessao_nova(cofre, JOB, {"access_token": _token(exp_em),
                                                 "refresh_token": "renovacao-0"},
                                    secretaria_id=extra.get("secretaria_id"))
    return cofre


# ---------------------------------------------------------------------------
# Credencial: renova antes de vencer e grava o par novo ANTES de usar
# ---------------------------------------------------------------------------
def test_credencial_renova_perto_de_vencer_e_grava_o_par_novo_com_os_extras():
    cofre = _cofre_com_sessao(time.time() + 60, secretaria_id="sec-1")
    auth = AuthFalso()
    cred = Credencial(JOB, "token-do-aviso", cofre=cofre, auth=auth)
    assert cred.propria
    novo = cred.token()
    assert auth.renovacoes == ["renovacao-0"]
    guardado = cofre.ler(JOB)
    assert guardado["access_token"] == novo and guardado["refresh_token"] == "renovacao-1"
    assert guardado["secretaria_id"] == "sec-1"     # o zelador ainda remonta o aviso
    # longe de vencer: não renova de novo
    assert cred.token() == novo and len(auth.renovacoes) == 1


def test_credencial_longe_de_vencer_nao_chama_o_auth():
    cofre = _cofre_com_sessao(time.time() + 3000)
    auth = AuthFalso()
    Credencial(JOB, "x", cofre=cofre, auth=auth).token()
    assert auth.renovacoes == []


def test_renovacao_recusada_encerra_a_sessao_do_lote():
    cred = Credencial(JOB, "x", cofre=_cofre_com_sessao(time.time() + 10),
                      auth=AuthFalso(recusar=True))
    with pytest.raises(SessaoEncerrada):
        cred.token()


def test_prazo_maximo_da_sessao_do_lote_vale():
    cofre = _cofre_com_sessao(time.time() + 10)
    relogio = [time.time() + sessao_lote.DURACAO_MAXIMA_S + 1]
    cred = Credencial(JOB, "x", cofre=cofre, auth=AuthFalso(), agora=lambda: relogio[0])
    with pytest.raises(SessaoEncerrada):
        cred.token()


def test_sem_cofre_e_o_token_fixo_do_pedido():
    cred = Credencial(JOB, "token-do-pedido")
    assert not cred.propria and cred.token() == "token-do-pedido"


def test_encerrar_faz_logout_e_apaga_o_cofre():
    cofre = _cofre_com_sessao(time.time() + 3000)
    auth = AuthFalso()
    cred = Credencial(JOB, "x", cofre=cofre, auth=auth)
    cred.encerrar()
    assert len(auth.encerradas) == 1 and cofre.ler(JOB) is None


# ---------------------------------------------------------------------------
# Admin do Auth: sessão só da PRÓPRIA conta, link nunca sai do método
# ---------------------------------------------------------------------------
def _admin(rotas):
    vistos = []

    def tratar(req: httpx.Request):
        vistos.append(req)
        for (metodo, fim), resposta in rotas.items():
            if req.method == metodo and req.url.path.endswith(fim):
                return resposta()
        return httpx.Response(404, json={})

    return AdminDoAuth("https://exemplo.supabase.co", "sb_secret_teste",
                       transporte=httpx.MockTransport(tratar)), vistos


def _rotas(id_da_sessao=USUARIO_A):
    return {
        ("GET", f"/admin/users/{USUARIO_A}"): lambda: httpx.Response(
            200, json={"id": USUARIO_A, "email": "conta-do-lote@example.invalid"}),
        ("POST", "/admin/generate_link"): lambda: httpx.Response(
            200, json={"hashed_token": "hash-do-link", "action_link": "https://x/verify?t=1"}),
        ("POST", "/auth/v1/verify"): lambda: httpx.Response(
            200, json={"access_token": "acesso-do-lote", "refresh_token": "renovacao-do-lote",
                       "user": {"id": id_da_sessao}}),
    }


def test_admin_abre_sessao_da_propria_conta_sem_mandar_a_chave_de_servidor_ao_verify():
    admin, vistos = _admin(_rotas())
    par = admin.sessao_do_lote(USUARIO_A, "chave-publicavel")
    assert par == {"access_token": "acesso-do-lote", "refresh_token": "renovacao-do-lote"}
    verify = next(r for r in vistos if r.url.path.endswith("/verify"))
    assert verify.headers["apikey"] == "chave-publicavel"
    assert "sb_secret" not in json.dumps(dict(verify.headers))
    assert json.loads(verify.content) == {"type": "magiclink", "token_hash": "hash-do-link"}


def test_admin_recusa_sessao_que_nao_e_da_conta_pedida():
    admin, _ = _admin(_rotas(id_da_sessao="outra-conta"))
    with pytest.raises(ErroAdminAuth):
        admin.sessao_do_lote(USUARIO_A, "chave-publicavel")


# ---------------------------------------------------------------------------
# Worker: token renovado no meio do lote, sem SESSION_EXPIRED
# ---------------------------------------------------------------------------
def _processar(banco, **kw):  # noqa: F811
    kw.setdefault("dormir", lambda s: None)
    return coleta.processar_job(job_id=JOB, token="token-do-aviso", tenant_id=TENANT_A,
                                auth_user_id=USUARIO_A, secretaria_id=None,
                                rest=banco.cliente(), fontes=[], **kw)


def test_lote_com_sessao_propria_renova_o_token_no_meio_e_o_dominio_usa_o_novo(banco, dominio, monkeypatch):  # noqa: F811
    # O token do cofre está bom na largada e vence entre o 1º e o 2º item.
    # No código antigo, o lote parava (SESSION_EXPIRED) ou o item seguinte
    # ia com o token morto e virava "banco fora" (produção, 27/11/2026).
    relogio = [1_000_000.0]
    vistos = []
    original = cotacoes.pesquisar_em_lote

    def espiar(*a, **kw):
        vistos.append(streamlit_opcional.st.session_state.get("supabase_access_token"))
        saida = original(*a, **kw)
        relogio[0] += 200          # cada item leva 200 s
        return saida

    monkeypatch.setattr(cotacoes, "pesquisar_em_lote", espiar)
    banco.responder("GET", "api_jobs", 200, [_job()])
    cofre = CofreMemoria()
    sessao_lote.guardar_sessao_nova(cofre, JOB, {"access_token": _token(relogio[0] + 400),
                                                 "refresh_token": "renovacao-0"},
                                    agora=lambda: relogio[0])
    auth = AuthFalso(agora=lambda: relogio[0])
    cred = Credencial(JOB, "token-do-aviso", cofre=cofre, auth=auth, agora=lambda: relogio[0])
    assert _processar(banco, credencial=cred, agora=lambda: relogio[0]) == "succeeded"
    assert not any(c.get("erro_codigo") == "SESSION_EXPIRED"
                   for c in (banco.corpo(x) for x in banco.chamadas if x.method == "PATCH"))
    assert auth.renovacoes == ["renovacao-0"]
    assert not vistos[0].endswith("-1")            # 1º item: token da largada
    assert vistos[-1].endswith("-1")               # depois: o token RENOVADO


def test_fatia_acabou_devolve_continuar_com_o_progresso_gravado(banco, dominio):  # noqa: F811
    banco.responder("GET", "api_jobs", 200, [_job()])
    cred = Credencial(JOB, "x", cofre=_cofre_com_sessao(time.time() + 3600), auth=AuthFalso())
    relogio = iter([0.0, 0.0, 10.0, 100.0, 100.0, 100.0])
    estado = _processar(banco, credencial=cred, fatia_s=50, agora=lambda: next(relogio, 100.0))
    assert estado == coleta.CONTINUAR
    corpos = [banco.corpo(c) for c in banco.chamadas if c.method == "PATCH"]
    assert corpos[-1]["feitos"] >= 1 and "estado" not in corpos[-1]   # segue running
    assert dominio["chamadas"] < 3


def test_retomada_pela_continuacao_nao_refaz_o_que_foi_feito(banco, dominio):  # noqa: F811
    feito = {"itens": {"i1": "pronto_para_revisao"}, "tentativas": {"i1": 1}}
    banco.responder("GET", "api_jobs", 200, [_job(estado="running", iniciado_em="2026-11-28T10:00:00+00:00",
                                                  parametros={"modo": "manual", "item_ids": ["i1", "i2", "i3"]},
                                                  resultado=feito)])
    cred = Credencial(JOB, "x", cofre=_cofre_com_sessao(time.time() + 3600), auth=AuthFalso())
    assert _processar(banco, credencial=cred) == "succeeded"
    assert "i1" in dominio["vistos"][0]
    primeiro = banco.corpo(next(c for c in banco.chamadas if c.method == "PATCH"))
    assert primeiro["iniciado_em"] == "2026-11-28T10:00:00+00:00"   # a duração é do lote


# ---------------------------------------------------------------------------
# Execução no worker: trava, falha recuperável, fim
# ---------------------------------------------------------------------------
def _executar(banco, cofre, auth, **kw):  # noqa: F811
    continuacoes = []
    kw.setdefault("dormir", lambda s: None)
    estado = coleta_worker.executar_coleta(
        job_id=JOB, token="token-do-aviso", tenant_id=TENANT_A, auth_user_id=USUARIO_A,
        secretaria_id=None, rest=banco.cliente(), cofre=cofre, auth=auth,
        continuar=continuacoes.append, dono="executor-1", fontes=[], **kw)
    return estado, continuacoes


def test_segundo_executor_do_mesmo_job_sai_sem_tocar_em_nada(banco, dominio):  # noqa: F811
    cofre = _cofre_com_sessao(time.time() + 3600)
    assert cofre.travar(JOB, "outro-executor", 180)
    estado, _ = _executar(banco, cofre, AuthFalso())
    assert estado == "ocupado" and banco.chamadas == [] and dominio["chamadas"] == 0


def test_lote_concluido_encerra_a_sessao_e_solta_a_trava(banco, dominio):  # noqa: F811
    banco.responder("GET", "api_jobs", 200, [_job()])
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()
    estado, _ = _executar(banco, cofre, auth)
    assert estado == "succeeded"
    assert len(auth.encerradas) == 1 and cofre.ler(JOB) is None and not cofre.travado(JOB)


def test_banco_fora_no_meio_nao_encerra_o_lote_volta_a_fila_com_espera(banco, dominio):  # noqa: F811
    from src import db

    banco.responder("GET", "api_jobs", 200, [_job()])
    dominio["erro"] = db.ErroBanco("conexão recusada")
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()
    with pytest.raises(coleta_worker.Reenfileirar) as pedido:
        _executar(banco, cofre, auth)
    assert pedido.value.espera == coleta_worker.ESPERAS_TRANSITORIAS[0]
    falhas = [banco.corpo(c) for c in banco.chamadas if c.method == "PATCH"
              and banco.corpo(c).get("estado") == "failed"]
    assert falhas == []                      # o lote NÃO falhou
    assert cofre.ler(JOB) is not None and not auth.encerradas   # a sessão segue
    assert not cofre.travado(JOB)


def test_falha_recuperavel_longa_fica_com_o_zelador_sem_marcar_falha(banco, dominio):  # noqa: F811
    from src import db

    banco.responder("GET", "api_jobs", 200, [_job()])
    dominio["erro"] = db.ErroBanco("fora")
    cofre = _cofre_com_sessao(time.time() + 3600)
    estado, _ = _executar(banco, cofre, AuthFalso(),
                          tentativa_transitoria=len(coleta_worker.ESPERAS_TRANSITORIAS))
    assert estado == coleta.CONTINUAR and cofre.ler(JOB) is not None


def test_sessao_revogada_para_o_lote_com_codigo_proprio(banco, dominio):  # noqa: F811
    banco.responder("GET", "api_jobs", 200, [_job()])
    cofre = _cofre_com_sessao(time.time() + 10)     # vai precisar renovar
    estado, _ = _executar(banco, cofre, AuthFalso(recusar=True))
    assert estado == "failed"
    assert cofre.ler(JOB) is None


def test_fatia_acabou_poe_a_continuacao_na_fila(banco, dominio):  # noqa: F811
    banco.responder("GET", "api_jobs", 200, [_job()])
    cofre = _cofre_com_sessao(time.time() + 3600)
    relogio = iter([0.0, 0.0, 0.0, 999.0])
    estado, continuacoes = _executar(banco, cofre, AuthFalso(), fatia_s=50,
                                     agora=lambda: next(relogio, 999.0))
    assert estado == coleta.CONTINUAR and len(continuacoes) == 1
    assert cofre.ler(JOB) is not None and not cofre.travado(JOB)


@pytest.mark.parametrize("espera,corrido,cede", [
    (True, 999.0, True),       # um relatório na fila: o lote cede a vez
    (False, 999.0, False),     # ninguém espera: segue até o fim
    (True, 30.0, False),       # mal começou: ainda não
])
def test_lote_grande_cede_a_vez_a_quem_espera_na_fila(banco, dominio, espera, corrido, cede):  # noqa: F811
    banco.responder("GET", "api_jobs", 200, [_job()])
    cofre = _cofre_com_sessao(time.time() + 3600)
    cofre.espera = espera
    relogio = iter([0.0, 0.0, 0.0])
    estado, continuacoes = _executar(banco, cofre, AuthFalso(), agora=lambda: next(relogio, corrido))
    assert (estado == coleta.CONTINUAR) is cede and len(continuacoes) == int(cede)


def test_fonte_adiada_sobrevive_a_troca_de_vez():
    ordem = ["i1", "i2", "i3"]
    feitos = {"i1": "pronto_para_revisao", "i2": "revisar_cv"}
    gravado = coleta.registro_do_lote(feitos, {"i1": 1}, ordem, {"i2"})
    assert gravado["progresso"] == "Pc."
    assert coleta.desfechos_do_registro(gravado, ordem) == (feitos, {"i1": 1})
    assert coleta.adiados_do_registro(gravado, ordem) == {"i2"}
    assert coleta.adiados_do_registro({"progresso": "P.?"}, ordem) == set()


def test_prazo_do_lote_nao_sobra_para_a_proxima_tarefa(banco, dominio, monkeypatch):  # noqa: F811
    from src.precos import compras_gov

    monkeypatch.setattr(coleta, "_flag_lida", lambda _f: True)
    banco.responder("GET", "api_jobs", 200, [_job(parametros={
        "modo": "automatico", "item_ids": ["i1", "i2", "i3"]})])
    antes = compras_gov.PRAZO_NO_LOTE.get()
    cred = Credencial(JOB, "x", cofre=_cofre_com_sessao(time.time() + 3600), auth=AuthFalso())
    relogio = iter([0.0, 0.0])
    assert _processar(banco, credencial=cred, fatia_s=50,
                      agora=lambda: next(relogio, 100.0)) == coleta.CONTINUAR
    assert compras_gov.PRAZO_NO_LOTE.get() == antes


# ---------------------------------------------------------------------------
# Zelador
# ---------------------------------------------------------------------------
def _zelar(banco, cofre, auth, agora=None):  # noqa: F811
    devolvidos = []
    coleta_worker.zelar(cofre=cofre, auth=auth, rest=banco.cliente(),
                        reenfileirar=lambda job, tok: devolvidos.append((job["id"], tok)),
                        agora=agora or time.time)
    return devolvidos


def test_zelador_devolve_a_fila_o_lote_parado_sem_executor_uma_vez(banco):  # noqa: F811
    cofre = _cofre_com_sessao(time.time() + 3600)
    parado = _job(estado="running", atualizado_em="2026-11-28T10:00:00+00:00",
                  tenant_id=TENANT_A, auth_user_id=USUARIO_A)
    banco.responder("GET", "api_jobs", 200, [parado])
    banco.responder("GET", "api_jobs", 200, [parado])
    assert [j for j, _ in _zelar(banco, cofre, AuthFalso())] == [JOB]
    assert _zelar(banco, cofre, AuthFalso()) == []      # não empilha avisos


def test_zelador_nao_mexe_em_lote_vivo_nem_em_lote_com_executor(banco):  # noqa: F811
    cofre = _cofre_com_sessao(time.time() + 3600)
    agora = time.time()
    vivo = _job(estado="running", atualizado_em=time.strftime(
        "%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(agora - 30)))
    banco.responder("GET", "api_jobs", 200, [vivo])
    assert _zelar(banco, cofre, AuthFalso()) == []
    cofre.travar(JOB, "executor", 180)
    assert _zelar(banco, cofre, AuthFalso()) == []


def test_zelador_encerra_a_sessao_de_lote_terminado(banco):  # noqa: F811
    cofre, auth = _cofre_com_sessao(time.time() + 3600), AuthFalso()
    banco.responder("GET", "api_jobs", 200, [_job(estado="succeeded")])
    assert _zelar(banco, cofre, auth) == []
    assert cofre.ler(JOB) is None and auth.encerradas


# ---------------------------------------------------------------------------
# API: o pedido do lote abre a sessão própria
# ---------------------------------------------------------------------------
class AdminFalso:
    def __init__(self, quebrar=False):
        self.pedidos, self.quebrar = [], quebrar

    def sessao_do_lote(self, uid, chave_publica):
        self.pedidos.append(uid)
        if self.quebrar:
            raise ErroAdminAuth("fora")
        return {"access_token": _token(time.time() + 3600), "refresh_token": "renovacao-0"}


def _api_com_sessao(emissor, banco, fila, admin, cofre):  # noqa: F811
    from test_coleta import _api

    cliente = _api(emissor, banco, fila)
    cliente.app.state.admin_sessao_lote = admin
    cliente.app.state.cofre_lote = cofre
    return cliente


def test_pedido_de_lote_abre_sessao_propria_e_a_fila_leva_o_token_do_job(emissor, banco):  # noqa: F811
    from test_coleta import URL, FilaFalsa, _h

    banco.responder("GET", "api_jobs", 200, [])
    banco.responder("POST", "api_jobs", 201, [_job(parametros={"modo": "automatico",
                                                               "sessao_propria": True})])
    fila, admin, cofre = FilaFalsa(), AdminFalso(), CofreMemoria()
    r = _api_com_sessao(emissor, banco, fila, admin, cofre).post(
        URL, headers=_h(emissor), json={"modo": "automatico"})
    assert r.status_code == 202, r.text
    assert r.json()["continua_sem_navegador"] is True
    gravado = banco.corpo(next(c for c in banco.chamadas if c.method == "POST"))
    assert gravado["parametros"]["sessao_propria"] is True
    assert admin.pedidos == [USUARIO_A]                 # a conta do token verificado
    (aviso,) = fila.avisos
    assert aviso["token"] == cofre.ler(JOB)["access_token"]
    assert aviso["validade_s"] == sessao_lote.DURACAO_MAXIMA_S


def test_sem_admin_do_auth_o_lote_roda_como_antes(emissor, banco):  # noqa: F811
    from test_coleta import URL, FilaFalsa, _h

    banco.responder("GET", "api_jobs", 200, [])
    banco.responder("POST", "api_jobs", 201, [_job()])
    fila = FilaFalsa()
    r = _api_com_sessao(emissor, banco, fila, AdminFalso(quebrar=True), CofreMemoria()).post(
        URL, headers=_h(emissor), json={"modo": "automatico"})
    assert r.status_code == 202
    gravado = banco.corpo(next(c for c in banco.chamadas if c.method == "POST"))
    assert "sessao_propria" not in gravado["parametros"]
    assert r.json()["continua_sem_navegador"] is False
    assert "validade_s" not in fila.avisos[0]       # o aviso de sempre
