"""PUT /precos/pesquisas/{id}/dados: guarda, contrato e tradução dos erros."""

import pytest

from src import db
from src.precos import cotacoes

from apoio_jwt import USUARIO_A
from test_precos_gestao import BASE, P, _api, _banco, _h, emissor  # noqa: F401

CORPO = {"data_base": "2026-12-27", "responsavel": " Bia "}


@pytest.fixture
def dominio(monkeypatch):
    chamadas = []

    def editar(ctx, pid, **k):
        chamadas.append((ctx.auth_user_id, pid, k))
        return {"id": pid, "data_base": k["data_base"].isoformat(), "responsavel": k["responsavel"]}

    monkeypatch.setattr(cotacoes, "editar_dados", editar)
    return chamadas


def test_dono_edita(emissor, dominio):  # noqa: F811
    r = _api(emissor, _banco()).put(f"{BASE}/dados", headers=_h(emissor), json=CORPO)
    assert r.status_code == 200, r.text
    assert r.json() == {"data_base": "2026-12-27", "responsavel": "Bia"}
    assert dominio[0][:2] == (USUARIO_A, P)


def test_so_dono_ou_admin(emissor, dominio):  # noqa: F811
    r = _api(emissor, _banco(dono="outra")).put(f"{BASE}/dados", headers=_h(emissor), json=CORPO)
    assert r.status_code == 403 and not dominio
    r = _api(emissor, _banco(dono="outra")).put(
        f"{BASE}/dados", headers=_h(emissor, papel="admin"), json=CORPO)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("corpo", [
    {"responsavel": "Bia"}, {"data_base": "27/12/2026"}, {"data_base": "2026-12-27", "nome": "x"},
    {"data_base": "2026-12-27", "responsavel": "x" * 201}])
def test_corpo_invalido_nao_chega_ao_dominio(emissor, dominio, corpo):  # noqa: F811
    r = _api(emissor, _banco()).put(f"{BASE}/dados", headers=_h(emissor), json=corpo)
    assert r.status_code == 422 and not dominio


@pytest.mark.parametrize("erro, status", [
    (cotacoes.CotacaoImutavel("x"), 409), (cotacoes.ErroCotacao("futura"), 422),
    (db.ErroBanco("histórico"), 503)])
def test_recusas_do_dominio(emissor, monkeypatch, erro, status):  # noqa: F811
    def recusa(*a, **k):
        raise erro
    monkeypatch.setattr(cotacoes, "editar_dados", recusa)
    r = _api(emissor, _banco()).put(f"{BASE}/dados", headers=_h(emissor), json=CORPO)
    assert r.status_code == status
