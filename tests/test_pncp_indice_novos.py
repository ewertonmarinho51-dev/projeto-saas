"""
Preço que ENTROU no índice do PNCP depois da última busca do item
(15/12/2026, migração 0065, flag `precos_busca_indice_novos`).

Antes, a "novidade" olhava o top 20 de relevância da base inteira e
conferia a data de coleta depois; e a busca do item voltava ao top 50. Um
preço importado hoje fora dos mais relevantes nunca aparecia.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src import db, governanca
from src.precos import cotacoes
from src.precos import pncp_indice as indice
from src.precos import repositorio as repo
from src.precos.fontes import Consulta, Desfecho
from tests.test_pncp_indice import CIMENTO, _indexar
from tests.test_triagem_fluxo_base import _linha_do_indice, _pendente_com_indice

DESDE = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def armazem():
    return _indexar().armazem


def _so_os_novos(armazem, pedidos):
    """O 'delta' de mentira: devolve só a linha #1#1 do cimento."""
    def novos(termos, *, visivel_desde, **kw):
        pedidos.append((list(termos), visivel_desde))
        return [l for l in armazem.buscar(termos, **kw) if l["id_externo"] == f"{CIMENTO}#1#1"]
    return novos


def test_fonte_soma_o_que_entrou_mesmo_fora_do_top_da_busca_comum(armazem):
    pedidos = []
    nada = indice.PNCPIndice(lambda termos, **kw: [], _so_os_novos(armazem, pedidos))
    # sem o instante (fora do lote automático), nada muda e nada é consultado
    assert nada.pesquisar(Consulta(descricao="Cimento CP 2 F")).referencias == []
    assert pedidos == []
    marca = indice.NOVOS_DESDE.set(DESDE)
    try:
        r = nada.pesquisar(Consulta(descricao="Cimento CP 2 F"))
    finally:
        indice.NOVOS_DESDE.reset(marca)
    assert [ref.id_externo for ref in r.referencias] == [f"{CIMENTO}#1#1"]
    assert pedidos and pedidos[0][1] == DESDE
    assert any("entraram no índice desde a última busca" in o for o in r.ocorrencias)


def test_novo_repetido_nao_duplica_e_falha_do_delta_nao_derruba_a_fonte(armazem):
    pedidos = []
    fonte = indice.PNCPIndice(armazem.buscar, _so_os_novos(armazem, pedidos))
    base = indice.PNCPIndice(armazem.buscar).pesquisar(Consulta(descricao="Cimento CP 2 F"))
    marca = indice.NOVOS_DESDE.set(DESDE)
    try:
        r = fonte.pesquisar(Consulta(descricao="Cimento CP 2 F"))

        def fora(termos, **kw):
            raise RuntimeError("0065 fora")

        r_fora = indice.PNCPIndice(armazem.buscar, fora).pesquisar(
            Consulta(descricao="Cimento CP 2 F"))
    finally:
        indice.NOVOS_DESDE.reset(marca)
    assert sorted(x.id_externo for x in r.referencias) == \
        sorted(x.id_externo for x in base.referencias)          # já estava: não duplica
    assert r_fora.desfecho is not Desfecho.FALHA
    assert len(r_fora.referencias) == len(base.referencias)
    assert any("não puderam ser consultados" in o for o in r_fora.ocorrencias)


def test_novidade_pergunta_o_que_entrou_com_sobreposicao(monkeypatch):
    cid, iid, idx = _pendente_com_indice(monkeypatch)
    pedidos = []

    def novos(termos, *, visivel_desde, **kw):
        pedidos.append(visivel_desde)
        # sem `coletado_em`: o filtro de instante já foi feito no banco
        return [{"descricao": "ANALISADOR BIOQUÍMICO SEMIAUTOMÁTICO", "vigente": True}]

    monkeypatch.setattr(repo, "buscar_indice_pncp_novos", novos)
    monkeypatch.setattr(repo, "buscar_indice_pncp", lambda termos, **kw: [
        _linha_do_indice("ANALISADOR BIOQUÍMICO", "2000-01-01T00:00:00+00:00")])
    monkeypatch.setattr(repo, "busca_dos_novos_ligada", lambda: False)
    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[idx]) == []
    assert pedidos == []                                      # flag OFF: caminho antigo
    monkeypatch.setattr(repo, "busca_dos_novos_ligada", lambda: True)
    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[idx]) == [iid]
    [desde] = pedidos
    ultima = max(e["criado_em"] for e in repo.buscas_da_pesquisa(cid))
    assert desde == cotacoes._instante(ultima) - cotacoes.SOBREPOSICAO_DA_NOVIDADE  # noqa: SLF001


def test_lote_automatico_poe_e_tira_o_instante_por_item(monkeypatch):
    cid, iid, idx = _pendente_com_indice(monkeypatch)
    vistos = []
    original = cotacoes.pesquisar_item

    def espiao(ctx, cotacao_id, item_id, **kw):
        vistos.append(indice.NOVOS_DESDE.get())
        return original(ctx, cotacao_id, item_id, **kw)

    monkeypatch.setattr(cotacoes, "pesquisar_item", espiao)
    monkeypatch.setattr(repo, "busca_dos_novos_ligada", lambda: True)
    from tests.test_cotacoes_g2_servico import CTX

    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", item_ids=[iid], fontes=[idx])
    assert indice.NOVOS_DESDE.get() is None                   # nada vaza do passo
    monkeypatch.setattr(repo, "busca_dos_novos_ligada", lambda: False)
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", item_ids=[iid], fontes=[idx])
    assert vistos[0] is not None and vistos[0] < datetime.now(timezone.utc) - timedelta(minutes=59)
    assert vistos[1] is None
    assert indice.NOVOS_DESDE.get() is None                   # nada vaza do passo


def test_flag_ilegivel_fica_desligada(monkeypatch):
    def quebrada(nome):
        raise db.ErroBanco("flags fora")

    monkeypatch.setattr(db, "flag_ativa", quebrada)
    assert repo.busca_dos_novos_ligada() is False
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome == governanca.FLAG_BUSCA_INDICE_NOVOS)
    assert repo.busca_dos_novos_ligada() is True
