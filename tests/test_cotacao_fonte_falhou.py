"""
Pendente cuja última busca teve fonte em FALHA volta para a fila, e a trilha
da pesquisa é lida inteira (15/12/2026).

Na cotação de 383 itens, 97 dos 251 pendentes tinham a última busca com uma
fonte fora do ar (92 com o índice do PNCP em tempo esgotado, de antes do
#256) e estavam gravados como "sem referência" ou "revisar CV" — que não
voltam sozinhos. E a trilha já passava de mil buscas, o teto do PostgREST.
"""

from __future__ import annotations

from src.precos import execucao
from src.precos import repositorio as repo

PENDENTE = {"estado": "incomplete", "preco_estimado": None}
COM_PRECO = {"estado": "review", "preco_estimado": "10",
             "estatisticas": {"barreira_cv": {"aprovada": True}}}


def _ultima(desfecho, **desfechos):
    return {"modo": "automatico", "desfecho": desfecho, "assinatura": "a",
            "desfechos": desfechos}


def test_pendente_com_fonte_em_falha_volta_mesmo_com_a_mesma_assinatura():
    ultima = _ultima("sem_referencia_compativel", pncp="failure", bps="success_empty")
    assert execucao.reavaliar_pendencia(PENDENTE, ultima, "a")
    assert execucao.reavaliar_pendencia(
        PENDENTE, _ultima("revisar_cv", pncp="failure"), "a")


def test_sem_falha_nada_muda():
    ultima = _ultima("sem_referencia_compativel", pncp="success_empty",
                     compras_gov_itens="success_with_prices")
    assert not execucao.reavaliar_pendencia(PENDENTE, ultima, "a")
    assert not execucao.reavaliar_pendencia(PENDENTE, {**ultima, "desfechos": None}, "a")
    assert not execucao.reavaliar_pendencia(PENDENTE, {**ultima, "desfechos": "failure"}, "a")


def test_item_com_preco_ou_concluido_nao_volta_por_falha_antiga():
    ultima = _ultima("revisar_atipico", pncp="failure")
    assert not execucao.reavaliar_pendencia(COM_PRECO, ultima, "a")
    assert not execucao.reavaliar_pendencia({**COM_PRECO, "estado": "complete"}, ultima, "a")


def test_trilha_da_pesquisa_e_lida_em_paginas_ate_o_fim(monkeypatch):
    from tests.test_ciencia_emissao import _cotacao

    _, pesquisa, iid = _cotacao(monkeypatch, ("20.00", "22.00", "24.00"))
    pid = str(pesquisa["id"])
    antes = len(repo.buscas_da_pesquisa(pid))
    for n in range(5):
        repo.registrar_evento(pid, "busca_concluida", item_id=iid, automatico=True,
                              descricao="busca", payload={
                                  "modo": "automatico", "desfecho": "revisar_cv",
                                  "desfechos": {"pncp": "failure"} if n == 4 else {}},
                              idempotency_key=f"prova-pagina-{n}")
    linhas = repo.buscas_da_pesquisa(pid, pagina=2)
    assert len(linhas) == antes + 5                  # 3 páginas, nada cortado
    assert len(repo.buscas_da_pesquisa(pid, limite=3, pagina=2)) == 3
    assert any(l.get("desfechos") == {"pncp": "failure"} for l in linhas)
