"""
QA-12 (jornada do servidor, 12/2026): o servidor grava o item, só a
resposta se perde, e o servidor clica de novo — ficavam DOIS itens iguais.

Com a chave de idempotência, repetir devolve o item que ela já incluiu.
A chave mora no evento de inclusão da trilha, que tem índice único por
pesquisa (0021). Banco falso das provas de preços; nenhuma rede.
"""

from __future__ import annotations

from src.precos import cotacoes
from src.precos import repositorio as repo
from tests.cotacoes_apoio import ligar_banco_falso

CTX = cotacoes.Contexto(auth_user_id="u1")
ITEM = {"descricao": "CANETA ESFEROGRAFICA AZUL", "unidade": "UN", "quantidade": "5"}


def _cotacao(monkeypatch) -> str:
    ligar_banco_falso(monkeypatch)
    return str(cotacoes.criar_cotacao(CTX, {"nome": "Expediente"}, idempotency_key="k-cot-1")["id"])


def test_repetir_a_mesma_chave_devolve_o_mesmo_item_e_nao_grava_outro(monkeypatch):
    cid = _cotacao(monkeypatch)
    primeiro = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0001")
    repetido = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0001")
    assert str(repetido["id"]) == str(primeiro["id"])
    assert repetido.get("_repetido") is True and not primeiro.get("_repetido")
    assert len(repo.listar_itens(cid)) == 1


def test_chaves_diferentes_incluem_itens_diferentes(monkeypatch):
    cid = _cotacao(monkeypatch)
    a = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0001")
    b = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0002")
    assert str(a["id"]) != str(b["id"])
    assert len(repo.listar_itens(cid)) == 2


def test_sem_chave_o_comportamento_de_antes(monkeypatch):
    """Streamlit e quem não manda a chave: cada pedido inclui um item."""
    cid = _cotacao(monkeypatch)
    cotacoes.salvar_item(CTX, cid, ITEM)
    cotacoes.salvar_item(CTX, cid, ITEM)
    assert len(repo.listar_itens(cid)) == 2


def test_a_chave_fica_no_evento_de_inclusao(monkeypatch):
    cid = _cotacao(monkeypatch)
    item = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0001")
    assert repo.item_da_chave(cid, "item:u1:chave-0001") == str(item["id"])
    assert repo.item_da_chave(cid, "item:u1:outra-chave") is None
    assert repo.item_da_chave(cid, "") is None


def test_a_chave_nao_vale_em_outra_cotacao(monkeypatch):
    cid = _cotacao(monkeypatch)
    outra = str(cotacoes.criar_cotacao(CTX, {"nome": "Limpeza"}, idempotency_key="k-cot-2")["id"])
    a = cotacoes.salvar_item(CTX, cid, ITEM, idempotency_key="item:u1:chave-0001")
    b = cotacoes.salvar_item(CTX, outra, ITEM, idempotency_key="item:u1:chave-0001")
    assert str(a["id"]) != str(b["id"])
