"""
Releitura da contratação do PNCP: volta quem MUDOU depois da última leitura.

22/12/2026, produção: 14.998 releituras em 24 h, 94,5% sem novidade, gastando
91% das chamadas; 18 contratações lidas pela primeira vez.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.precos import pncp_indice
from src.precos import pncp_integral as pi
from tests.test_pncp_integral import PortalPncp, _careacu, _contr_pncp, _pncp

CONTROLE = "17935388000115-1-000108/2026"
DIA_ALTERADAS = "u:6:2026-11-24"


def _agora():
    return datetime.now(timezone.utc)


def _brasilia(quando: datetime) -> str:
    """Como a fonte escreve: horário de Brasília, sem fuso."""
    return quando.astimezone(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S")


def _fila(**checkpoint):
    """Uma contratação esperando daqui a 100 dias e a lista de alteradas."""
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": CONTROLE,
                 "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(
                     _contr_pncp(CONTROLE)), **checkpoint}},
                {"campanha": "c", "fonte": "pncp_descoberta", "particao": DIA_ALTERADAS}])
    fila.tarefas[0]["proxima_em"] = _agora() + timedelta(days=100)
    return fila


def _listar(fila, alterada_em):
    contratacao = {**_contr_pncp(CONTROLE), "dataAtualizacaoGlobal": alterada_em}
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    totais = pi.executar_descoberta(tarefa, fila=fila,
                                    pncp=_pncp(PortalPncp([contratacao], [], {})))
    return totais, fila.tarefas[0]["proxima_em"] <= _agora()


def _ha(**k) -> str:
    return (_agora() - timedelta(**k)).isoformat()


@pytest.mark.parametrize("estado", ["pendente", "concluida"])
def test_ja_relida_depois_da_alteracao_nao_volta(estado):
    """A lista de 24/11 refeita em 22/12: 15 de 15 já tinham sido relidas."""
    fila = _fila(conferido_em=_ha(hours=5))
    fila.tarefas[0]["estado"] = estado
    totais, voltou = _listar(fila, _brasilia(_agora() - timedelta(days=28)))
    assert not voltou and fila.tarefas[0]["estado"] == estado
    assert (totais["reagendadas"], totais["ja_relidas"]) == (0, 1)


@pytest.mark.parametrize("estado", ["pendente", "concluida"])
def test_alterada_depois_da_leitura_volta(estado):
    fila = _fila(conferido_em=_ha(days=3))
    fila.tarefas[0]["estado"] = estado
    totais, voltou = _listar(fila, _brasilia(_agora() - timedelta(days=1)))
    assert voltou and fila.tarefas[0]["estado"] == "pendente"
    assert (totais["reagendadas"], totais["ja_relidas"]) == (1, 0)


def test_data_da_fonte_e_lida_no_horario_de_brasilia():
    """Alterada 1 h depois da leitura; tomada como UTC, pareceria 2 h antes."""
    fila = _fila(conferido_em=_ha(hours=10))
    assert _listar(fila, _brasilia(_agora() - timedelta(hours=9, minutes=30)))[1]
    # e a folga de 2 h cobre o atraso de réplica
    fila = _fila(conferido_em=_ha(hours=10))
    assert _listar(fila, _brasilia(_agora() - timedelta(hours=11)))[1]
    fila = _fila(conferido_em=_ha(hours=10))
    assert not _listar(fila, _brasilia(_agora() - timedelta(hours=13)))[1]


@pytest.mark.parametrize("alterada_em", [None, "", "sem data"])
def test_sem_data_na_fonte_rele(alterada_em):
    assert _listar(_fila(conferido_em=_ha(hours=1)), alterada_em)[1]


def test_nunca_lida_segue_como_antes():
    assert _listar(_fila(), _brasilia(_agora() - timedelta(days=28)))[1]


def test_leitura_anterior_a_esta_versao_tem_um_dia_de_folga():
    """`lido_em` é o FIM da leitura, que pode ter sido retomada."""
    assert _listar(_fila(lido_em=_ha(hours=1)), _brasilia(_agora() - timedelta(hours=20)))[1]
    assert not _listar(_fila(lido_em=_ha(hours=1)), _brasilia(_agora() - timedelta(hours=30)))[1]


def _ler(fila):
    itens, resultados = _careacu()
    fila.tarefas[0]["proxima_em"] = _agora()
    tarefa = fila.reservar("w", ["pncp_contratacao"], 1, 60)[0]
    return pi.executar(tarefa, lote=None, armazem=pncp_indice.ArmazemEmMemoria(), fila=fila,
                       pncp=_pncp(PortalPncp([], itens, resultados)))


def test_o_relogio_so_traz_de_volta_para_conferencia():
    fila = _fila()
    antes = _agora()
    assert _ler(fila) == "pendente"        # há item sem homologação
    t = fila.tarefas[0]
    assert t["proxima_em"] - antes >= pi.CONFERENCIA_DA_CONTRATACAO
    assert antes <= datetime.fromisoformat(t["checkpoint"]["conferido_em"]) <= _agora()
    assert "leitura_desde" not in t["checkpoint"]


def test_leitura_retomada_vale_desde_o_inicio_dela():
    inicio = _ha(hours=9)
    fila = _fila(item_feito_ate=1, leitura_desde=inicio)
    _ler(fila)
    assert fila.tarefas[0]["checkpoint"]["conferido_em"] == inicio
    # marcador velho sem retomada em curso não vale
    fila = _fila(leitura_desde=inicio)
    _ler(fila)
    assert fila.tarefas[0]["checkpoint"]["conferido_em"] > inicio


def test_retomada_gravada_antes_do_marcador_recomeca_do_primeiro_item():
    """
    Ponto da revisão do PR #269: `item_feito_ate` sem `leitura_desde` ganhava a
    hora da RETOMADA como início, e a mudança num item já passado, anterior a
    ela, era calada como `ja_relida`. Agora todos os itens são relidos.
    """
    itens, resultados = _careacu()
    ultimo = max(resultados)
    fila = _fila(item_feito_ate=ultimo)
    fila.tarefas[0]["proxima_em"] = _agora()
    portal = PortalPncp([], itens, resultados)
    armazem = pncp_indice.ArmazemEmMemoria()
    antes = _agora()
    pi.executar(fila.reservar("w", ["pncp_contratacao"], 1, 60)[0], lote=None,
                armazem=armazem, fila=fila, pncp=_pncp(portal))
    assert any(f"/itens/{ultimo}/resultados" in u for u in portal.urls)
    assert armazem.resultados              # o preço do item já passado foi conferido
    assert datetime.fromisoformat(fila.tarefas[0]["checkpoint"]["conferido_em"]) >= antes
    assert "item_feito_ate" not in fila.tarefas[0]["checkpoint"]


def test_retomada_antiga_que_cai_de_novo_nao_certifica_e_guarda_o_inicio():
    """Caindo outra vez, a próxima tentativa já é uma retomada com marcador."""
    itens, resultados = _careacu()
    itens.append({**itens[1], "numeroItem": 3})
    portal = PortalPncp([], itens, resultados)

    def abrir(url):
        if "/itens/3/resultados" in url:
            return 429, {"Retry-After": "0"}, b""
        return portal(url)

    fila = _fila(item_feito_ate=2)
    fila.tarefas[0]["proxima_em"] = _agora()
    pi.executar(fila.reservar("w", ["pncp_contratacao"], 1, 60)[0], lote=None,
                armazem=pncp_indice.ArmazemEmMemoria(), fila=fila, pncp=_pncp(abrir))
    ck = fila.tarefas[0]["checkpoint"]
    assert any("/itens/2/resultados" in u for u in portal.urls)
    assert "conferido_em" not in ck
    assert ck["item_feito_ate"] == 2 and ck["leitura_desde"]
    # sem certificado, mudança ocorrida antes da retomada volta para a fila
    totais, voltou = _listar(fila, _brasilia(_agora() - timedelta(hours=3)))
    assert voltou and totais["ja_relidas"] == 0


def test_a_fila_do_supabase_devolve_so_as_lidas():
    pedidos = []

    class Consulta:
        def __getattr__(self, nome):
            return lambda *a, **k: (pedidos.append((nome, a)), self)[1]

        def execute(self):
            linhas = [{"particao": "a", "conferido_em": "2026-12-20T10:00:00+00:00",
                       "lido_em": "2026-12-20T10:05:00+00:00"},
                      {"particao": "b", "conferido_em": None,
                       "lido_em": "2026-12-20T10:00:00+00:00"},
                      {"particao": "c", "conferido_em": None, "lido_em": None}]
            return type("R", (), {"data": linhas if len(pedidos) < 8 else []})()

    fila = object.__new__(next(c for c in vars(pi).values() if isinstance(c, type)
                               and "recentes" in vars(c) and "lidas" in vars(c)))
    fila._c = Consulta()
    lidas = fila.lidas("camp", "pncp_contratacao", [f"p{n}" for n in range(150)])
    assert lidas == {"a": datetime(2026, 12, 20, 8, tzinfo=timezone.utc),
                     "b": datetime(2026, 12, 19, 10, tzinfo=timezone.utc)}
    assert [len(a[1]) for nome, a in pedidos if nome == "in_"] == [100, 50]
