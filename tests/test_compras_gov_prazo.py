"""
Compras.gov com prazo por item na passada principal do lote (14/12/2026).

A consulta ao vivo levou 52 de 61 s da busca de um item em produção. Com a
flag, o worker põe um prazo; o que não couber fica ADIADO e volta, sem
prazo, na rodada de recuperação do mesmo lote. Sem prazo, nada muda.
"""

from __future__ import annotations

import time

from src.precos import compras_gov, execucao
from src.precos.fontes import Consulta, Desfecho, ResultadoBusca


def _fonte_lenta(espera_s: float):
    def abrir(url):
        time.sleep(espera_s)
        return "{}"

    fonte = compras_gov.ComprasGovAdapter(abrir_url=abrir)

    def dez_chamadas(consulta):
        resultado = ResultadoBusca(fonte=fonte.fonte)
        for n in range(10):
            fonte._obter(f"/x{n}", {}, resultado)  # noqa: SLF001
        return resultado

    fonte._pesquisar = dez_chamadas  # noqa: SLF001
    return fonte


def test_sem_prazo_nada_muda():
    resultado = _fonte_lenta(0.01).pesquisar(Consulta(descricao="cimento"))
    assert resultado.chamadas == 10 and not resultado.adiada
    assert resultado.desfecho is not Desfecho.FALHA


def test_prazo_esgotado_adia_a_fonte_e_para_de_chamar():
    marca = compras_gov.PRAZO_NO_LOTE.set(0.2)
    try:
        resultado = _fonte_lenta(0.08).pesquisar(Consulta(descricao="cimento"))
    finally:
        compras_gov.PRAZO_NO_LOTE.reset(marca)
    assert resultado.adiada and resultado.desfecho is Desfecho.FALHA
    assert 2 <= resultado.chamadas <= 4                  # parou no prazo, não nas 10
    assert any("rodada de recuperação" in o for o in resultado.ocorrencias)
    # o prazo é da chamada: não sobra para a próxima busca da thread
    assert compras_gov._restante() is None  # noqa: SLF001


def test_item_adiado_volta_mesmo_com_preco_proposto_e_concluido_nao():
    item = {"estado": "review", "preco_estimado": "10",
            "estatisticas": {"barreira_cv": {"aprovada": True}}}
    ultima = {"modo": "automatico", "desfecho": "revisar_cv", "assinatura": "a",
              "adiadas": ["compras_gov_itens"]}
    assert execucao.reavaliar_pendencia(item, ultima, "a")
    assert not execucao.reavaliar_pendencia({**item, "estado": "complete"}, ultima, "a")
    # sem fonte adiada, o critério de antes (mesma assinatura = não volta)
    assert not execucao.reavaliar_pendencia(item, {**ultima, "adiadas": None}, "a")
