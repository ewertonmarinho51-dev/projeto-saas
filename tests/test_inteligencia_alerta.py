"""
Modo de observação da camada de inteligência (#280, flag
`precos_inteligencia_alerta`): depois da cesta final, o que a fonte
CONTRADIZ em referência NA cesta vai para a trilha — e nada mais muda.
"""

from __future__ import annotations

import copy

from src import db, governanca
from src.precos import cotacoes
from src.precos import repositorio as repo
from tests.cotacoes_apoio import ligar_banco_falso
from tests.test_cotacoes_g2_servico import CTX, ITEM  # noqa: I001
from tests.test_cotacoes_g2_servico import _fonte
from tests.test_cotacoes_teto5_cv import _busca

ITEM_PAPEL = {"descricao": "PAPEL SULFITE A4 75G", "unidade": "RESMA"}


def _linha(ident, descricao, status="selected", unidade="RESMA"):
    return {"id": ident, "status": status, "descricao_original": descricao,
            "unidade_original": unidade}


def test_alerta_so_o_que_a_fonte_contradiz_e_so_na_cesta():
    linhas = [_linha("a", "PAPEL SULFITE A4 75G"),
              _linha("b", "PAPEL SULFITE A4 90G"),
              _linha("c", "PAPEL SULFITE A3 75G", status="warning"),
              _linha("d", "CANETA ESFEROGRÁFICA AZUL", status="candidate"),
              _linha("e", "PAPEL A4 BRANCO")]          # não informa: não é alerta
    r = cotacoes.alertas_da_inteligencia(ITEM_PAPEL, linhas)
    assert r["modo"] == "observacao" and r["na_cesta"] == 4 and r["falhas"] == 0
    assert {a["referencia"]: a["atributo"] for a in r["alertas"]} == {"b": "massa", "c": "formato"}
    assert all(a["texto"] for a in r["alertas"])


def test_observar_nao_toca_nas_linhas():
    linhas = [_linha("b", "PAPEL SULFITE A4 90G"), _linha("a", "PAPEL SULFITE A4 75G")]
    antes = copy.deepcopy(linhas)
    cotacoes.alertas_da_inteligencia(ITEM_PAPEL, linhas)
    assert linhas == antes


def test_erro_da_camada_vira_contagem_e_nao_para(monkeypatch):
    from src.precos.inteligencia import relevancia

    def explode(*_a, **_k):
        raise RuntimeError("camada fora")

    monkeypatch.setattr(relevancia, "veto", explode)
    r = cotacoes.alertas_da_inteligencia(ITEM_PAPEL, [_linha("a", "PAPEL SULFITE A4 75G")])
    assert r["falhas"] == 1 and r["alertas"] == []


def _rodar(monkeypatch, *, alerta: bool):
    ligar_banco_falso(monkeypatch)
    ligadas = {governanca.FLAG_TETO_AUTOMATICO}
    if alerta:
        ligadas.add(governanca.FLAG_INTELIGENCIA_ALERTA)
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in ligadas)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Alerta"})
    cid = str(c["id"])
    iid = str(cotacoes.salvar_item(CTX, cid, dict(ITEM))["id"])
    r = cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico", fontes=[_fonte()])
    cesta = sorted((l["id_externo"], l["status"]) for l in repo.listar_referencias(iid))
    item = repo.obter_item(iid)
    return r, cesta, (item["preco_estimado"], item["estado"]), _busca(cid, iid)


def test_com_a_flag_a_cesta_e_o_preco_sao_os_mesmos_e_a_trilha_ganha_o_alerta(monkeypatch):
    r0, cesta0, preco0, [ev0] = _rodar(monkeypatch, alerta=False)
    r1, cesta1, preco1, [ev1] = _rodar(monkeypatch, alerta=True)
    assert cesta1 == cesta0 and preco1 == preco0 and r1.consideradas == r0.consideradas
    assert "inteligencia" not in ev0
    obs = ev1["inteligencia"]
    assert obs["modo"] == "observacao" and obs["na_cesta"] == r1.consideradas > 0
    assert obs["versao"] == cotacoes.VERSAO_ALERTA_INTELIGENCIA


def test_flag_nasce_desligada_e_fora_do_modo_automatico_nao_roda(monkeypatch):
    assert governanca.FLAG_INTELIGENCIA_ALERTA == "precos_inteligencia_alerta"
    ligar_banco_falso(monkeypatch)
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome == governanca.FLAG_INTELIGENCIA_ALERTA)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Manual"})
    cid = str(c["id"])
    iid = str(cotacoes.salvar_item(CTX, cid, dict(ITEM))["id"])
    cotacoes.pesquisar_item(CTX, cid, iid, modo="manual", fontes=[_fonte()])
    assert all("inteligencia" not in e for e in _busca(cid, iid))
