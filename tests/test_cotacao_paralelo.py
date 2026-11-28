"""
Paralelo no lote e no Jev (28/11/2026).

* os itens de um passo do lote correm AO MESMO TEMPO, no contexto da
  requisição (o JWT mora num contextvar), e o resultado sai na ordem da
  planilha; a falha de um item não derruba os outros;
* as consultas ambíguas do Jev de um item correm em paralelo, e o teto de
  consultas da COTAÇÃO vale também entre itens paralelos (reserva em voo);
* o orçamento de IA do lote não estoura com threads;
* o Compras.gov tem teto de chamadas simultâneas no processo.
"""

from __future__ import annotations

import threading
import time

from src.precos import compras_gov, cotacoes, expansao, seletor
from src.streamlit_opcional import _SUBSTITUTO as st  # o estado da API/worker
from src.streamlit_opcional import sessao_da_requisicao
from tests.test_cotacoes_g4_seletor import COTACAO, ITEM, _Repo, _jev, _linhas


def test_itens_do_passo_correm_juntos_no_contexto_da_requisicao_e_na_ordem():
    barreira = threading.Barrier(3, timeout=5)
    tokens = []

    def item(i):
        barreira.wait()                      # só passa se os 3 estão juntos
        tokens.append(st.session_state.get("supabase_access_token"))
        return f"r-{i['id']}"

    with sessao_da_requisicao("token-do-lote", "tenant"):
        saida = cotacoes._itens_em_paralelo(item, [{"id": n} for n in "abc"], 3)  # noqa: SLF001
    assert saida == ["r-a", "r-b", "r-c"]
    assert tokens == ["token-do-lote"] * 3


def test_paralelo_1_e_serie_como_antes():
    ordem = []
    cotacoes._itens_em_paralelo(lambda i: ordem.append(i["id"]),  # noqa: SLF001
                                [{"id": n} for n in "abc"], 1)
    assert ordem == ["a", "b", "c"]


def test_token_trocado_no_meio_vale_para_as_threads_do_passo():
    from src.streamlit_opcional import trocar_token

    vistos = []
    with sessao_da_requisicao("antigo", "tenant"):
        trocar_token("renovado")
        cotacoes._itens_em_paralelo(  # noqa: SLF001
            lambda i: vistos.append(st.session_state.get("supabase_access_token")),
            [{"id": n} for n in "ab"], 2)
    assert vistos == ["renovado", "renovado"]


def test_jev_consulta_os_ambiguos_em_paralelo_e_mantem_a_ordem(monkeypatch):
    monkeypatch.setattr(seletor, "JEV_EM_PARALELO", 2)
    consultar, chamadas = _jev()
    juntos = threading.Barrier(2, timeout=5)

    def lento(cid, iid, rid, repo=None):
        juntos.wait()                       # as duas ambíguas ao mesmo tempo
        return consultar(cid, iid, rid, repo=repo)

    p = seletor.propor(COTACAO, ITEM, _linhas(), _Repo(), consultar=lento,
                       ia_habilitada=True)
    assert sorted(chamadas) == ["id-amb1", "id-amb2"]
    origens = {a.referencia_id: a.origem for a in p.analises}
    assert origens["id-amb1"] == origens["id-amb2"] == "jev"
    assert [a.referencia_id for a in p.analises][:3] == ["id-alta", "id-amb1", "id-amb2"]
    assert p.chamadas_ia == 2


def test_teto_da_cotacao_conta_as_consultas_em_voo_de_outros_itens(monkeypatch):
    monkeypatch.setattr(seletor, "MAX_CONSULTAS_POR_COTACAO", 3)
    em_voo = threading.Event()
    soltar = threading.Event()
    consultar, chamadas = _jev()

    def segura(cid, iid, rid, repo=None):
        em_voo.set()
        soltar.wait(5)
        return consultar(cid, iid, rid, repo=repo)

    # item A reserva 2 e fica em voo; o item B só tem 1 vaga no teto de 3
    a = threading.Thread(target=seletor.propor, args=(COTACAO, ITEM, _linhas(), _Repo()),
                         kwargs={"consultar": segura, "ia_habilitada": True})
    a.start()
    assert em_voo.wait(5)
    while seletor._EM_VOO.get("cot-1", 0) < 2:  # noqa: SLF001
        time.sleep(0.01)
    item_b = {**ITEM, "id": "item-2"}
    p_b = seletor.propor(COTACAO, item_b, _linhas(), _Repo(), consultar=consultar,
                         ia_habilitada=True)
    soltar.set()
    a.join(5)
    assert p_b.chamadas_ia == 1 and p_b.bloqueadas_por_orcamento == 1
    assert len(chamadas) == 3                      # nunca passou do teto
    assert seletor._EM_VOO.get("cot-1", 0) == 0     # noqa: SLF001 — reservas soltas


def test_orcamento_de_ia_do_lote_nao_estoura_com_threads():
    orcamento = expansao.Orcamento(50)
    concedidos = []

    def gastar():
        for _ in range(40):
            if orcamento.consumir():
                concedidos.append(1)

    threads = [threading.Thread(target=gastar) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(concedidos) == 50 and orcamento.usados == 50


def test_compras_gov_tem_teto_de_chamadas_simultaneas(monkeypatch):
    monkeypatch.setattr(compras_gov, "_VAGAS", threading.BoundedSemaphore(2))
    ativas, pico, trava = [0], [0], threading.Lock()

    def abrir(url):
        with trava:
            ativas[0] += 1
            pico[0] = max(pico[0], ativas[0])
        time.sleep(0.05)
        with trava:
            ativas[0] -= 1
        return "{}"

    fonte = compras_gov.ComprasGovAdapter(abrir_url=abrir)
    from src.precos.fontes import ResultadoBusca

    threads = [threading.Thread(target=fonte._obter, args=(f"/x{n}", {}, ResultadoBusca(  # noqa: SLF001
        fonte=fonte.fonte))) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert pico[0] == 2


def test_indice_do_pncp_tem_teto_de_consultas_simultaneas_no_processo(monkeypatch):
    from src.precos import repositorio

    monkeypatch.setattr(repositorio, "_VAGAS_INDICE_PNCP", threading.BoundedSemaphore(2))
    ativas, pico, trava = [0], [0], threading.Lock()

    class _Rpc:
        def execute(self):
            with trava:
                ativas[0] += 1
                pico[0] = max(pico[0], ativas[0])
            time.sleep(0.05)
            with trava:
                ativas[0] -= 1
            return type("R", (), {"data": []})()

    class _Cliente:
        def rpc(self, nome, parametros):
            return _Rpc()

    monkeypatch.setattr(repositorio, "_cliente", lambda: _Cliente())
    threads = [threading.Thread(target=repositorio.buscar_indice_pncp, args=(["cabo"],))
               for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert pico[0] == 2
