"""Itens cotados sem preço furam a fila do importador (sem rede)."""
from __future__ import annotations

import urllib.parse
from datetime import date, timedelta

import pytest

from src.precos import pncp_integral as pi
from src.precos import pncp_prioridade as pp

CAMPANHA = "c"


def _controle(n):
    return f"01612508000103-1-{n:06d}/2026"


def _hit(n, **extra):
    ontem = (date.today() - timedelta(days=60)).isoformat()
    return {"numero_controle_pncp": _controle(n), "modalidade_licitacao_id": "6",
            "tem_resultado": True, "cancelado": False, "uf": "PA", "ano": "2026",
            "numero_sequencial": str(n), "orgao_cnpj": "01612508000103",
            "usuario_nome": "BLL", "data_publicacao_pncp": ontem,
            "data_atualizacao_pncp": ontem, **extra}


class Armazem:
    def __init__(self, itens):
        self.itens, self.termos = itens, {}

    def itens_sem_preco(self, dias):
        return self.itens

    def registrar_termos(self, termos):
        for t in termos:
            self.termos.setdefault(t, {"nucleo": t, "falhas": 0, "proxima_busca": ""})

    def termos_vencidos(self, nucleos):
        agora = pi._agora().isoformat()
        return [self.termos[n] for n in nucleos if self.termos[n]["proxima_busca"] <= agora]

    def salvar_termo(self, termo, **campos):
        self.termos[termo].update(campos)


class Http:
    def __init__(self, paginas):
        self.paginas, self.pedidos = paginas, []

    def json(self, url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.pedidos.append((q["q"], int(q["pagina"])))
        resposta = self.paginas(q["q"], int(q["pagina"]))
        if isinstance(resposta, Exception):
            raise resposta
        return {"items": resposta}


def _pista(itens, paginas, fila=None, **extra):
    return pp.ItensSemPreco(fila=fila or pi.FilaEmMemoria(), armazem=Armazem(itens),
                            http=Http(paginas), campanha=CAMPANHA, dono="d", **extra)


def _tarefa(n, **campos):
    return {"campanha": CAMPANHA, "fonte": pp.FONTE, "particao": _controle(n),
            "faixa": "historico", "prioridade": 900, "checkpoint": {}, **campos}


@pytest.mark.parametrize("descricao,termo", [
    ("JOELHO PVC, SOLDÁVEL, 90 GRAUS, 85MM, COR MARROM", "joelho pvc soldavel 85"),
    ("SERROTE 26 POL", "serrote 26"),
    ("BUCHA DE NYLON SEM ABA S4", "bucha nylon s4"),
    ("LIXA P/MADEIRA HB004602775 180", "lixa madeira"),
    ("CABO DE COBRE, FLEXÍVEL, SEÇÃO NOMINAL 16 MM2", "cabo cobre flexivel 16"),
    ("", ""), ("123", ""),
])
def test_termo_nomeia_o_item_e_a_medida(descricao, termo):
    assert pp.termo_de_busca(descricao) == termo


def test_termo_nao_leva_documento_nem_email():
    termo = pp.termo_de_busca("Serviço para 12345678901 fulano@orgao.gov.br reforma")
    assert "12345678901" not in termo and "@" not in termo and "fulano" not in termo


def test_contratacao_do_item_sem_preco_passa_na_frente():
    fila = pi.FilaEmMemoria()
    fila.criar([_tarefa(99, prioridade=0, faixa="recente"),
                _tarefa(98, prioridade=pi.PRIORIDADE_URGENTE), _tarefa(1)])
    pista = _pista([("SERROTE 26 POL", "2026-01-01T00:00:00+00:00")],
                   lambda q, p: [_hit(1), _hit(2)], fila)
    assert pista.passo() == 1
    primeiras = {t["particao"] for t in fila.reservar("d", [pp.FONTE], 2, 60)}
    assert primeiras == {_controle(1), _controle(2)}
    nova = next(t for t in fila.tarefas if t["particao"] == _controle(2))
    cabecalho = nova["checkpoint"]["cabecalho"]
    assert (cabecalho["orgaoEntidade"]["cnpj"], cabecalho["anoCompra"],
            cabecalho["sequencialCompra"]) == ("01612508000103", 2026, 2)
    assert pista.passo() == 0                       # buscado: só volta amanhã


def test_ja_lida_nao_volta_e_a_alterada_depois_da_leitura_volta():
    fila = pi.FilaEmMemoria()
    lida = pi._agora().isoformat()
    ck = {"lido_em": lida, "conferido_em": lida}
    fila.criar([_tarefa(1, checkpoint=ck, estado="concluida"),
                _tarefa(2, checkpoint=ck, estado="concluida")])
    amanha = (date.today() + timedelta(days=1)).isoformat()
    pista = _pista([("SERROTE 26 POL", "")],
                   lambda q, p: [_hit(1), _hit(2, data_atualizacao_pncp=amanha)], fila)
    pista.passo()
    estados = {t["particao"]: t["estado"] for t in fila.tarefas}
    assert estados == {_controle(1): "concluida", _controle(2): "pendente"}


def test_cotacao_em_execucao_vem_antes_da_antiga():
    agora = pi._agora().isoformat()
    pista = _pista([("SERROTE 26 POL", agora), ("BETONEIRA 600L", "2026-01-01T00:00:00+00:00")],
                   lambda q, p: [_hit(1 if "serrote" in q else 2)])
    pista.passo()
    assert pista.http.pedidos[0][0] == "serrote 26"
    pista.passo()
    prioridades = {t["particao"]: t["prioridade"] for t in pista.fila.tarefas}
    assert prioridades == {_controle(1): pp.PRIORIDADE_AGORA, _controle(2): pp.PRIORIDADE_ITEM}


def test_pagina_toda_lida_leva_a_proxima():
    fila = pi.FilaEmMemoria()
    lida = pi._agora().isoformat()
    fila.criar([_tarefa(n, checkpoint={"lido_em": lida, "conferido_em": lida},
                        estado="concluida") for n in range(1, 51)])
    pista = _pista([("SERROTE", "")], lambda q, p: (
        [_hit(n) for n in range(1, 51)] if p == 1 else [_hit(60)]), fila)
    pista.passo()
    assert pista.http.pedidos == [("serrote", 1), ("serrote", 2)]
    assert any(t["particao"] == _controle(60) for t in fila.tarefas)


def test_poucas_achadas_repete_sem_a_medida():
    pista = _pista([("SERROTE 26 POL", "")], lambda q, p: [_hit(1)] if "26" in q else [_hit(2)])
    pista.passo()
    assert [q for q, _ in pista.http.pedidos] == ["serrote 26", "serrote"]


def test_conexao_derrubada_volta_em_minutos_e_nao_marca_buscado():
    pista = _pista([("SERROTE 26 POL", "")], lambda q, p: pi.FalhaTransitoria("rede"))
    pista.passo()
    termo = pista.armazem.termos["serrote 26"]
    assert termo["falhas"] == 1 and "buscado_em" not in termo
    espera = pi._instante(termo["proxima_busca"]) - pi._agora()
    assert timedelta(minutes=1) < espera <= timedelta(minutes=2)


def test_falha_no_banco_nao_mata_a_pista():
    pista = _pista([], lambda q, p: [])
    pista.armazem.itens_sem_preco = lambda dias: 1 / 0
    pista.rodar(uma_vez=True)


def test_pausa_regulador_e_lider_param_a_busca():
    itens = [("SERROTE 26 POL", "")]
    fila = pi.FilaEmMemoria()
    fila.ctl["pausado"] = True
    assert _pista(itens, lambda q, p: [_hit(1)], fila).passo() == 0

    class Pausado:
        def executores(self, host=None):
            return 0
    assert _pista(itens, lambda q, p: [_hit(1)], regulador=Pausado()).passo() == 0
    fila = pi.FilaEmMemoria()
    fila.liderar("outro", 600)
    assert _pista(itens, lambda q, p: [_hit(1)], fila).passo() == 0


def test_so_pregao_com_resultado_e_fora_do_comprasgov():
    pista = _pista([("SERROTE", "")], lambda q, p: [
        _hit(1, modalidade_licitacao_id="8"), _hit(2, tem_resultado=False),
        _hit(3, usuario_nome=pi.PLATAFORMA), _hit(4, cancelado=True), _hit(5)])
    pista.passo()
    assert [t["particao"] for t in pista.fila.tarefas] == [_controle(5)]


def test_limitador_da_busca_e_separado_do_das_contratacoes():
    a = pp.montar(pi.FilaEmMemoria(), None, campanha="c", dono="d")
    b = pp.montar(pi.FilaEmMemoria(), None, campanha="c", dono="d")
    assert a.http.limitador is not b.http.limitador


class _Consulta:
    """Registra a cadeia de chamadas do cliente do banco."""

    def __init__(self):
        self.feitas = []

    def __getattr__(self, nome):
        def chamar(*a, **k):
            self.feitas.append((nome, a))
            return self
        return chamar

    data = [{"id": 1}]


def test_banco_adiantar_nao_toca_em_execucao_nem_falha():
    c = _Consulta()
    assert pi.FilaSupabase(c).adiantar("c", pp.FONTE, ["x"], -10) == 1
    assert ("in_", ("estado", ["pendente", "parcial", "concluida"])) in c.feitas
    assert ("eq", ("campanha", "c")) in c.feitas and ("eq", ("fonte", pp.FONTE)) in c.feitas


def test_banco_ignora_cotacao_arquivada():
    from src.precos.pncp_indice_servico import ArmazemSupabase
    c = _Consulta()
    ArmazemSupabase(c).itens_sem_preco(30)
    assert ("neq", ("pesquisas_preco.estado", "archived")) in c.feitas


def _linha(**extra):
    return {"valorUnitarioHomologado": 36.55, "quantidadeHomologada": 68,
            "valorTotalHomologado": 2485.4,
            "situacaoCompraItemResultadoNome": "Informado", **extra}


@pytest.mark.parametrize("extra,vale", [
    ({"dataCancelamento": "0001-01-01T00:00:00"}, True),
    ({"dataCancelamento": None}, True),
    ({"dataCancelamento": "2026-07-29T10:00:00"}, False),
    ({"dataCancelamento": "0001-01-01T00:00:00",
      "situacaoCompraItemResultadoNome": "Cancelado"}, False),
])
def test_data_vazia_nao_e_cancelamento(extra, vale):
    from src.precos import origem
    assert origem.decidir_resultado_pncp({}, _linha(**extra)).admissivel is vale


def test_leitura_que_a_versao_antiga_perdeu_e_refeita_uma_vez():
    fila = pi.FilaEmMemoria()
    lida = pi._agora().isoformat()
    antiga = {"lido_em": lida, "conferido_em": lida, "versao": "2026-12-03.pncp-integral.7"}
    fila.criar([
        _tarefa(1, estado="concluida", checkpoint=antiga, totais={"recebidos": 284, "resultados": 0}),
        _tarefa(2, estado="concluida", checkpoint=antiga, totais={"recebidos": 9, "resultados": 9}),
        _tarefa(3, estado="concluida", checkpoint={**antiga, "versao": pi.VERSAO},
                totais={"recebidos": 9, "resultados": 0})])
    pista = _pista([("SERROTE", "")], lambda q, p: [_hit(1), _hit(2), _hit(3)], fila)
    pista.passo()
    assert [t["particao"] for t in fila.tarefas if t["estado"] == "pendente"] == [_controle(1)]
