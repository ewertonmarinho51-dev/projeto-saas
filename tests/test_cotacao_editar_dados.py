"""
Data-base e responsável editáveis depois da criação: com trilha (quem, de quê
para quê) ou nada feito. Banco falso, sem rede.
"""

from __future__ import annotations

from datetime import date

import pytest

from src import db
from src.precos import cotacoes
from src.precos import repositorio as repo
from tests.cotacoes_apoio import ligar_banco_falso

CTX = cotacoes.Contexto(auth_user_id="u1")
HOJE = date(2026, 12, 27)


@pytest.fixture
def cotacao(monkeypatch):
    ligar_banco_falso(monkeypatch)
    monkeypatch.setattr(cotacoes, "hoje_da_execucao", lambda: HOJE)
    return str(cotacoes.criar_cotacao(CTX, {
        "nome": "Obra", "data_base": date(2026, 11, 3), "responsavel": "Ana"})["id"])


def _eventos(cid):
    return [e for e in repo.listar_eventos(cid) if e["tipo"] == "cabecalho_editado"]


def test_edita_e_registra_quem_e_de_que_para_que(cotacao):
    cotacoes.editar_dados(CTX, cotacao, data_base=HOJE, responsavel="  Bia   Souza ")
    linha = repo.obter_pesquisa(cotacao)
    assert (linha["data_base"], linha["responsavel"]) == ("2026-12-27", "Bia Souza")
    [evento] = _eventos(cotacao)
    assert evento["ator"] == "u1"
    assert evento["payload"] == {
        "antes": {"data_base": "2026-11-03", "responsavel": "Ana"},
        "depois": {"data_base": "2026-12-27", "responsavel": "Bia Souza"}}
    assert "Data-base: 2026-11-03 → 2026-12-27" in evento["descricao"]


def test_so_o_que_mudou_entra_na_trilha_e_salvar_igual_nao_registra(cotacao):
    cotacoes.editar_dados(CTX, cotacao, data_base=date(2026, 11, 3), responsavel="Ana")
    assert _eventos(cotacao) == []
    cotacoes.editar_dados(CTX, cotacao, data_base=date(2026, 11, 3), responsavel="")
    [evento] = _eventos(cotacao)
    assert evento["payload"] == {"antes": {"responsavel": "Ana"}, "depois": {"responsavel": ""}}


def test_sem_trilha_a_edicao_e_desfeita(cotacao, monkeypatch):
    monkeypatch.setattr(repo, "registrar_evento", lambda *a, **k: None)
    with pytest.raises(db.ErroBanco, match="histórico"):
        cotacoes.editar_dados(CTX, cotacao, data_base=HOJE, responsavel="Bia")
    linha = repo.obter_pesquisa(cotacao)
    assert (linha["data_base"], linha["responsavel"]) == ("2026-11-03", "Ana")


@pytest.mark.parametrize("campos, motivo", [
    ({"data_base": date(2026, 12, 28), "responsavel": "Ana"}, "futura"),
    ({"data_base": HOJE, "responsavel": "x" * 201}, "200"),
])
def test_recusa_data_futura_e_nome_longo(cotacao, campos, motivo):
    with pytest.raises(cotacoes.ErroCotacao, match=motivo):
        cotacoes.editar_dados(CTX, cotacao, **campos)
    assert repo.obter_pesquisa(cotacao)["data_base"] == "2026-11-03"


def test_arquivada_nao_se_edita(cotacao):
    cotacoes.arquivar(CTX, cotacao)
    with pytest.raises(cotacoes.CotacaoImutavel):
        cotacoes.editar_dados(CTX, cotacao, data_base=HOJE, responsavel="Bia")


def test_copia_nasce_com_a_data_base_de_hoje_e_o_mesmo_responsavel(cotacao):
    copia = repo.obter_pesquisa(str(cotacoes.duplicar(CTX, cotacao)["id"]))
    assert (copia["data_base"], copia["responsavel"]) == ("2026-12-27", "Ana")
