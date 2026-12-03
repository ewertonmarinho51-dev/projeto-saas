"""O condutor da normalização do bruto (0061): lotes, pausa, parada segura."""
from __future__ import annotations

from src.precos.normalizar_bruto import Normalizador

GB = 2**30


def _normalizador(lotes, *, controle=None, bytes_=None, latencias=None, **kw):
    chamadas, esperas, eventos = [], [], []
    relogio = [0.0]
    lat = iter(latencias or [])

    def rpc(nome, params):
        chamadas.append(params["p_depois_de"])
        relogio[0] += next(lat, 0.1)
        return [lotes.pop(0)] if lotes else [{"ultimo": None, "lidas": 0, "normalizadas": 0,
                                              "divergentes": 0}]
    n = Normalizador(rpc=rpc, controle=controle or (lambda: {"bruto_normalizado": True}),
                     banco_bytes=bytes_ or (lambda: 6 * GB), lote=2, dormir=esperas.append,
                     relogio=lambda: relogio[0], log=eventos.append, **kw)
    return n, chamadas, esperas, eventos


def _lote(ultimo, lidas=2, normalizadas=2, divergentes=0):
    return {"ultimo": ultimo, "lidas": lidas, "normalizadas": normalizadas,
            "divergentes": divergentes}


def test_percorre_pela_chave_ate_o_fim_da_tabela():
    n, chamadas, esperas, _ = _normalizador([_lote("b"), _lote("d"), _lote("e", lidas=1, normalizadas=1)])
    resumo = n.rodar()
    assert chamadas == ["", "b", "d"]                 # cada lote começa onde o outro parou
    assert resumo["motivo"] == "fim_da_tabela" and resumo["normalizadas"] == 5
    assert esperas == [2.0, 2.0]


def test_divergencia_para_e_diz_onde():
    n, chamadas, _, _ = _normalizador([_lote("b"), _lote("d", divergentes=1), _lote("f")])
    resumo = n.rodar()
    assert resumo["motivo"] == "divergencia" and resumo["ultimo"] == "b"
    assert chamadas == ["", "b"]                      # não segue depois da divergência


def test_banco_que_cresce_demais_para():
    tamanhos = iter([6 * GB, 6 * GB, 6.7 * GB])
    n, chamadas, _, _ = _normalizador([_lote("b"), _lote("d")],
                                      bytes_=lambda: int(next(tamanhos)))
    resumo = n.rodar()
    assert resumo["motivo"].startswith("banco cresceu") and chamadas == [""]


def test_chave_desligada_nao_faz_nada():
    n, chamadas, _, _ = _normalizador([_lote("b")], controle=lambda: {"bruto_normalizado": False})
    assert n.rodar()["motivo"] == "chave_desligada" and chamadas == []


def test_pausa_do_controle_espera_e_retoma():
    estados = iter([{"pausado": True, "bruto_normalizado": True}])
    n, chamadas, esperas, _ = _normalizador(
        [_lote("b", lidas=1)], controle=lambda: next(estados, {"bruto_normalizado": True}))
    assert n.rodar()["motivo"] == "fim_da_tabela"
    assert esperas[0] == 60 and chamadas == [""]


def test_banco_lento_dobra_a_espera():
    n, _, esperas, _ = _normalizador([_lote("b"), _lote("d"), _lote("e", lidas=0)],
                                     latencias=[3.0, 3.0, 0.1])
    n.rodar()
    assert esperas == [4.0, 8.0]
