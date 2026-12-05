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


class _TempoEsgotado(Exception):
    pass


def _com_falhas(respostas, **kw):
    """rpc que segue `respostas`: exceção é levantada, dict é devolvido."""
    pedidos, esperas, eventos = [], [], []

    def rpc(nome, params):
        pedidos.append((params["p_depois_de"], params["p_limite"]))
        r = respostas.pop(0) if respostas else _lote(None, lidas=0, normalizadas=0)
        if isinstance(r, Exception):
            raise r
        return [r]
    n = Normalizador(rpc=rpc, controle=lambda: {"bruto_normalizado": True},
                     banco_bytes=lambda: 6 * GB, dormir=esperas.append,
                     log=eventos.append, **kw)
    return n, pedidos, esperas, eventos


def test_tempo_esgotado_nao_mata_reduz_o_lote_e_tenta_do_mesmo_ponto():
    # 05/12/2026: um lote de 1.000 estourou o tempo e o processo morreu.
    n, pedidos, esperas, eventos = _com_falhas(
        [_lote("b", lidas=8), _TempoEsgotado("57014"), _lote("d", lidas=4),
         _lote("e", lidas=1)], lote=8, lote_min=2)
    resumo = n.rodar()
    assert resumo["motivo"] == "fim_da_tabela" and resumo["ultimo"] == "e"
    assert pedidos == [("", 8), ("b", 8), ("b", 4), ("d", 4)]
    assert esperas[1] == 30.0
    assert any(e["evento"] == "normalizar_falha" for e in eventos)


def test_falhas_seguidas_esperam_mais_e_param_no_limite():
    n, pedidos, esperas, _ = _com_falhas([_TempoEsgotado("x")] * 5, lote=8, lote_min=2,
                                         falhas_max=4, espera_falha_max_s=100)
    resumo = n.rodar()
    assert resumo["motivo"] == "falhas_seguidas" and resumo["ultimo"] == ""
    assert esperas == [30.0, 60.0, 100.0, 100.0]
    assert [p[1] for p in pedidos] == [8, 4, 2, 2, 2]      # nunca abaixo do mínimo


def test_lote_reduzido_volta_a_crescer_depois_de_20_bons():
    bons = [_lote(f"x{i:02d}", lidas=4) for i in range(20)]
    n, pedidos, _, _ = _com_falhas([_TempoEsgotado("x"), *bons, _lote("z", lidas=1)],
                                   lote=8, lote_min=2)
    n.rodar()
    assert pedidos[1][1] == 4 and pedidos[20][1] == 4 and pedidos[21][1] == 8
