"""
Conversão extrema depois da barreira por atributo, e por amostra.

Cotação de teste 32b0f368 em produção (22/12/2026), item "GRAMPO PARA
GRAMPEADOR 24/10 CX COM 5000" na unidade: 49 linhas em revisão por
"[conversão extrema]" — caixas de 1.000 e 5.000 divididas até virar
centavos —, entre elas grampos 23/13. A regra N-06 rodava ANTES da bitola,
então o 23/13 saía "conversão a conferir" em vez de "outro produto", e
nada limitava quantas eram gravadas.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

from src import db, governanca
from src.precos import busca, cotacoes, estatistica
from src.precos import repositorio as repo
from src.precos.fontes import ResultadoBusca
from src.precos.modelo import Fonte, NaturezaValor, Referencia, StatusReferencia
from src.precos.perfil import obter as obter_perfil
from src.precos.saneamento import POLITICA_PADRAO
from tests.cotacoes_apoio import ligar_banco_falso
from tests.test_cotacoes_g2_servico import CTX

POL = estatistica.POLITICA_AUTOMATICA
FONTE = Fonte(id="compras_gov_precos", nome="Compras.gov.br — Preços Praticados",
              tipo="sistema_oficial")
TEXTO = "GRAMPO PARA GRAMPEADOR 24/10 CX COM 5000 ESPECIFICAÇÃO: galvanizado"
ITEM = {"id": "it", "numero": 4, "descricao": TEXTO, "unidade": "UNIDADE",
        "quantidade": "5000"}
CERTA = "Grampo para grampeador 24/10 galvanizado"
OUTRA = "Grampo para grampeador 23/13 galvanizado"


class _Fonte:
    fonte = FONTE

    def __init__(self, linhas):
        self._linhas = linhas            # (id, texto, preço, capacidade)

    def pesquisar(self, consulta) -> ResultadoBusca:
        return ResultadoBusca(fonte=FONTE, referencias=[
            Referencia(fonte=FONTE, id_externo=rid, bruto={"i": i},
                       descricao_original=texto,
                       unidade_original="CX" if cap != "1" else "UN",
                       capacidade_embalagem=D(cap),
                       quantidade_original=D("10"),
                       valor_unitario_original=D(preco),
                       natureza_valor=NaturezaValor.PRATICADO,
                       orgao=f"ORGAO {i}", ni_fornecedor=f"F{i}", uf="PA",
                       data_compra=date.today() - timedelta(days=10 + i),
                       referencia_externa=f"C{i}")
            for i, (rid, texto, preco, cap) in enumerate(self._linhas)])


def _escolha(linhas):
    coleta = busca.coletar(ITEM, [_Fonte(linhas)], filtros={})
    # piso 0: o texto curto da fonte não alcança o piso; aqui só a ordem
    # das barreiras está em prova
    return coleta, estatistica.selecionar_cesta(
        coleta.referencias, obter_perfil("in_65_2021"), D("0"), teto=5,
        saneamento=POLITICA_PADRAO, texto_item=TEXTO)


def _por_id(coleta, rid):
    return next(r for r, _ in coleta.referencias if r.id_externo == rid)


def test_outra_bitola_em_caixa_e_outro_produto_nao_conversao():
    coleta, escolha = _escolha([("outra", OUTRA, "17.00", "5000")])
    ref = _por_id(coleta, "outra")
    assert ref.valor_unitario_normalizado is not None, "a conversão existe"
    assert ref.status == StatusReferencia.REJEITADA
    assert ref in escolha.barradas_atributo
    assert ref not in escolha.retidas_conversao
    assert not any("[conversão extrema]" in m for m in ref.motivos)


def test_mesma_bitola_em_caixa_sem_respaldo_segue_para_revisao():
    coleta, escolha = _escolha([("certa", CERTA, "17.00", "5000")])
    ref = _por_id(coleta, "certa")
    assert ref in escolha.retidas_conversao
    assert ref.status == StatusReferencia.REVISAO_MANUAL
    assert any("[conversão extrema]" in m for m in ref.motivos)


def test_outro_produto_nao_respalda_a_conversao():
    """Três 23/13 avulsos a R$ 0,0034 "respaldavam" a caixa de 24/10."""
    pares = [(f"par{i}", OUTRA, "0.0034", "1") for i in range(3)]
    coleta, escolha = _escolha(pares + [("certa", CERTA, "17.00", "5000")])
    ref = _por_id(coleta, "certa")
    assert ref not in escolha.selecionadas
    assert ref in escolha.retidas_conversao
    assert "aqui, nenhuma referência sem conversão" in " ".join(ref.motivos)


def test_conversao_extrema_grava_amostra_e_a_trilha_conta(monkeypatch):
    ligar_banco_falso(monkeypatch)
    ligadas = {governanca.FLAG_TETO_AUTOMATICO, governanca.FLAG_SANEAMENTO_PRE_CESTA}
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in ligadas)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Caixas"})
    item = cotacoes.salvar_item(CTX, str(c["id"]), {
        k: ITEM[k] for k in ("descricao", "unidade", "quantidade")})
    cid, iid = str(c["id"]), str(item["id"])
    caixas = [(f"cx{i}", CERTA, str(17 + i), "5000") for i in range(30)]
    cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico",
                            fontes=[_Fonte(caixas)])
    linhas = repo.listar_referencias(iid)
    assert len([l for l in linhas if l["id_externo"].startswith("cx")]) == \
        POL.barradas_por_desfecho
    [evento] = [e for e in repo.listar_eventos(cid)
                if e["tipo"] == "busca_concluida"]
    assert evento["payload"]["retidas_conversao"] == {
        "total": 30, "gravadas": POL.barradas_por_desfecho}


def test_amostra_de_conversao_e_de_atributo_nao_dividem_vagas():
    _, escolha = _escolha(
        [(f"cx{i}", CERTA, str(17 + i), "5000") for i in range(12)]
        # sem bitola: revisão, o mesmo status das de conversão
        + [(f"ou{i}", "Grampo para grampeador galvanizado", "0.004", "1")
           for i in range(12)])
    gravar = estatistica.retidas_a_gravar(escolha, POL)
    ids = [r.id_externo for r in gravar]
    assert sum(i.startswith("cx") for i in ids) == POL.barradas_por_desfecho
    assert sum(i.startswith("ou") for i in ids) == POL.barradas_por_desfecho


def test_sem_triagem_a_ordem_historica_se_mantem():
    """Flag de saneamento desligada: só a conversão, como antes."""
    coleta = busca.coletar(ITEM, [_Fonte([("outra", OUTRA, "17.00", "5000")])],
                           filtros={})
    escolha = estatistica.selecionar_cesta(
        coleta.referencias, obter_perfil("in_65_2021"), D("0"), teto=5,
        saneamento=None, texto_item=TEXTO)
    ref = _por_id(coleta, "outra")
    assert ref in escolha.retidas_conversao and not escolha.barradas_atributo
