"""
Importador durante a cotação (27/12/2026): com contratações dos itens sem preço
na fila e o banco folgado, a pista delas ganha executores e ritmo; o resto segue
na regra antiga (1 executor, 30%). Sob pressão, tudo volta à regra antiga.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.precos import pncp_integral as pi

LOTE = "dadosabertos.compras.gov.br"


def _fila(prioridades=(-20, -20, -10), cotacoes=1):
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": f"p{i}",
                 "faixa": "urgente", "prioridade": p, "checkpoint": {}}
                for i, p in enumerate(prioridades)])
    fila.ajustar_controle(cotacoes_ativas=cotacoes, req_por_s=6)
    return fila


def _reg(fila, *, extras=4, concorrencia=16, cpu=None, **kw):
    relogio = [0.0]
    reg = pi.Regulador(fila, concorrencia=concorrencia, reavaliar_s=30,
                       executores_na_cotacao=extras, relogio=lambda: relogio[0],
                       agora=lambda: datetime(2026, 12, 27, 15, tzinfo=timezone.utc),
                       adaptativo=pi.Adaptativo(), ritmo=pi.RitmoAdaptativo(),
                       cpu=cpu, incorporadas=lambda: 0, **kw)
    reg.modo()
    relogio[0] += 31                    # o adaptativo já tem nível (metade do teto)
    return reg, relogio


def _antiga(reg):
    return (reg.executores(pi.HOST_PNCP, contratacoes=True) == 1
            and reg.fator_de_ritmo(pi.HOST_PNCP) == 0.3)


def test_item_sem_preco_na_fila_acelera_so_a_pista_das_contratacoes():
    reg, _ = _reg(_fila())
    assert reg.modo() == pi.MODO_COTACAO
    assert reg.executores(pi.HOST_PNCP, contratacoes=True) == 4
    assert reg.fator_de_ritmo(pi.HOST_PNCP) == pytest.approx(0.7)
    # descoberta (mesmo host) e Compras.gov: a regra de antes
    assert reg.executores(pi.HOST_PNCP) == 1
    assert reg.executores(LOTE) == 1 and reg.fator_de_ritmo(LOTE) == 0.3
    assert "itens_sem_preco" in reg.estado()["motivos"]


@pytest.mark.parametrize("prioridades", [(), (-1, 5, 100)])
def test_sem_item_na_fila_vale_a_regra_antiga(prioridades):
    reg, _ = _reg(_fila(prioridades))
    assert _antiga(reg)


def test_tarefa_adiada_por_falha_nao_segura_os_executores():
    fila = _fila((-20,))
    fila.tarefas[0]["proxima_em"] = pi._agora() + timedelta(minutes=10)
    assert _antiga(_reg(fila)[0])


def test_as_ultimas_em_leitura_mantem_o_ritmo_sem_novos_executores():
    fila = _fila((-20,))
    fila.reservar("p", ["pncp_contratacao"], 1, 600)
    reg, _ = _reg(fila)
    assert reg.executores(pi.HOST_PNCP, contratacoes=True) == 1
    assert reg.fator_de_ritmo(pi.HOST_PNCP) == pytest.approx(0.7)


def test_sem_cotacao_nada_muda():
    reg, _ = _reg(_fila(cotacoes=0))
    assert reg.modo() == pi.MODO_DIA
    assert reg.executores(pi.HOST_PNCP, contratacoes=True) == reg.executores() == 8
    assert reg.fator_de_ritmo(pi.HOST_PNCP) == 1.0


def test_desligado_volta_a_regra_antiga():
    assert _antiga(_reg(_fila(), extras=1)[0])


def test_teto_do_controle_continua_mandando():
    fila = _fila()
    fila.ajustar_controle(concorrencia=2)
    assert _reg(fila)[0].executores(pi.HOST_PNCP, contratacoes=True) == 2


def test_sinal_de_pressao_do_banco_volta_a_regra_antiga():
    reg, _ = _reg(_fila(), sinais=[lambda: (pi.PRESSAO, "consultas_longas 3")])
    assert _antiga(reg)


def test_pressao_que_surge_com_o_importador_acelerado_freia():
    sinal = []
    reg, relogio = _reg(_fila(), sinais=[lambda: sinal[0] if sinal else None])
    assert reg.executores(pi.HOST_PNCP, contratacoes=True) == 4
    sinal.append((pi.PRESSAO, "conexoes 55/60"))
    relogio[0] += 31
    assert _antiga(reg)


def test_gravacao_lenta_volta_a_regra_antiga_e_depois_acelera():
    reg, relogio = _reg(_fila())
    reg.registrar_gravacao(9.0)
    assert _antiga(reg)
    relogio[0] += 601
    assert reg.executores(pi.HOST_PNCP, contratacoes=True) == 4


def test_um_timeout_de_gravacao_volta_a_regra_antiga():
    reg, _ = _reg(_fila())
    reg.registrar_falha_gravacao("57014: canceling statement due to statement timeout")
    assert _antiga(reg)


def test_cpu_cheia_volta_a_regra_antiga():
    reg, _ = _reg(_fila(), cpu=lambda: 0.95)
    assert _antiga(reg)


def test_cpu_decide_ja_na_primeira_avaliacao():
    """Subiu no meio de uma cotação com a CPU cheia: não acelera nem 30 s."""
    reg = pi.Regulador(_fila(), concorrencia=16, executores_na_cotacao=4,
                       adaptativo=pi.Adaptativo(), ritmo=pi.RitmoAdaptativo(),
                       cpu=lambda: 0.95)
    assert _antiga(reg)


def test_sem_a_primeira_medida_de_cpu_espera():
    leituras = iter([None, 0.2, 0.2])
    reg = pi.Regulador(_fila(), concorrencia=16, executores_na_cotacao=4, reavaliar_s=0,
                       adaptativo=pi.Adaptativo(), ritmo=pi.RitmoAdaptativo(),
                       cpu=lambda: next(leituras))
    assert reg.modo() == pi.MODO_COTACAO and reg._itens == (0, 0)
    reg.modo()
    assert reg._itens == (3, 0)


def test_429_do_pncp_ainda_freia():
    reg, relogio = _reg(_fila())
    reg.registrar_http("429", pi.HOST_PNCP)
    relogio[0] += 31
    assert reg.fator_de_ritmo(pi.HOST_PNCP) == pytest.approx(0.7 * 0.7)


def test_fila_que_nao_responde_a_contagem_nao_para_nem_acelera():
    fila = _fila()

    def quebrada():
        raise RuntimeError("PGRST")
    fila.itens_na_fila = quebrada
    assert _antiga(_reg(fila)[0])


def _pistas(fila, reg, monkeypatch, concorrencia=6):
    lidas = []
    monkeypatch.setattr(pi, "executar", lambda t, **_: lidas.append(t))
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p", campanha=None,
                                req_por_s_lote=2, concorrencia=concorrencia, regulador=reg)
    return servicos, lidas


def test_quatro_executores_leem_uma_prioritaria_cada(monkeypatch):
    """Uma por vez e sem a fatia da atualização (que é a 1ª reserva)."""
    fila = _fila((5_000_000, *[-20] * 5, 0))
    reg, _ = _reg(fila)
    servicos, lidas = _pistas(fila, reg, monkeypatch)
    pista = [s for s in servicos if s.fontes == ["pncp_contratacao"]]
    assert [s.passo() for s in pista] == [1, 1, 1, 1, 0, 0]
    assert [t["prioridade"] for t in lidas] == [-20] * 4
    limitador = pista[0].pncp.http.limitador
    assert 1 / limitador.intervalo(pi.HOST_PNCP) == pytest.approx(6 * 0.7)
    # a descoberta, no mesmo host, não ganha executor nem derruba o ritmo
    descoberta = [s for s in servicos if s.fontes == ["pncp_descoberta"]]
    fila.criar([{"campanha": "c", "fonte": "pncp_descoberta", "particao": f"d{i}",
                 "faixa": "recente", "prioridade": 0, "checkpoint": {}} for i in range(4)])
    for s in descoberta:
        s.dormir = lambda _s: None
    assert [s.passo() for s in descoberta] == [1, 0, 0, 0]
    assert 1 / limitador.intervalo(pi.HOST_PNCP) == pytest.approx(6 * 0.7)


def test_contagem_no_banco_filtra_como_a_reserva():
    chamadas = []

    class Consulta:
        data = [{"estado": "pendente"}, {"estado": "em_execucao"}, {"estado": "parcial"}]

        def __getattr__(self, nome):
            def f(*a, **_):
                chamadas.append((nome, *a))
                return self
            return f

    fila = pi.FilaSupabase.__new__(pi.FilaSupabase)
    fila._c = Consulta()
    assert fila.itens_na_fila() == (2, 1)
    assert ("eq", "fonte", "pncp_contratacao") in chamadas
    assert ("lte", "prioridade", -10) in chamadas
    assert any(c[:2] == ("lte", "proxima_em") for c in chamadas)
    assert ("limit", 200) in chamadas
