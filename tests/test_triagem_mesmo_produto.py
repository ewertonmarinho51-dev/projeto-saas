"""
A triagem de preço só compara o MESMO produto.

Item 377 da cotação de 383 itens em produção (27/12/2026), tubo de PVC de
32 mm: 155 referências, a maioria luva, joelho e cap "PARA TUBO SOLDÁVEL".
A equivalência já as deixava fora da cesta (`similar`), mas só DEPOIS da
triagem estatística. A mediana delas (R$ 8,60) mandou para revisão os tubos
certos, de R$ 25 a R$ 45, e o item ficou sem preço.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from src.precos import busca, estatistica
from src.precos.fontes import ResultadoBusca
from src.precos.modelo import Fonte, NaturezaValor, Referencia, StatusReferencia
from src.precos.perfil import obter as obter_perfil
from src.precos.saneamento import POLITICA_PADRAO

FONTE = Fonte(id="compras_gov_precos", nome="Compras.gov.br", tipo="sistema_oficial")
TEXTO = "TUBO PVC, SOLDÁVEL, DE 32MM, ÁGUA FRIA (NBR-5648)"
TUBO = "TUBO PVC, SOLDÁVEL, 32MM, ÁGUA FRIA, BARRA DE 6 METROS"
LUVA = "LUVA SOLDÁVEL PARA TUBO PVC, ÁGUA FRIA, 32MM"
TUBOS = ("25.00", "27.00", "31.00", "32.05", "39.00")
LUVAS = ("0.85", "0.90", "1.00", "1.45", "1.74", "1.95", "2.59", "3.72",
         "3.99", "4.74", "4.85", "5.43", "7.49")


class _Fonte:
    fonte = FONTE

    def pesquisar(self, consulta) -> ResultadoBusca:
        linhas = [(LUVA, p) for p in LUVAS] + [(TUBO, p) for p in TUBOS]
        return ResultadoBusca(fonte=FONTE, referencias=[
            Referencia(fonte=FONTE, id_externo=f"{texto[:4]}{i}", bruto={"i": i},
                       descricao_original=texto, unidade_original="UN",
                       quantidade_original=D("10"),
                       valor_unitario_original=D(preco),
                       natureza_valor=NaturezaValor.PRATICADO,
                       orgao=f"ORGAO {i}", ni_fornecedor=f"F{i}", uf="PA",
                       data_compra=date.today() - timedelta(days=10 + i),
                       referencia_externa=f"C{i}")
            for i, (texto, preco) in enumerate(linhas)])


@pytest.fixture
def cesta():
    item = {"id": "it", "numero": 377, "descricao": TEXTO, "unidade": "UNIDADE",
            "quantidade": "100"}
    coleta = busca.coletar(item, [_Fonte()], filtros={})
    return estatistica.selecionar_cesta(
        coleta.referencias, obter_perfil("in_65_2021"), D("0"), teto=5,
        saneamento=POLITICA_PADRAO, texto_item=TEXTO)


def test_luvas_nao_formam_a_mediana_que_julga_os_tubos(cesta):
    assert sorted(r.valor_unitario_original for r in cesta.selecionadas) == \
        sorted(D(p) for p in TUBOS)
    assert len(cesta.triagem.avaliacoes) == len(TUBOS)


def test_a_barrada_fica_para_o_servidor_com_o_motivo_do_produto(cesta):
    assert len(cesta.barradas_atributo) == len(LUVAS)
    for ref in cesta.barradas_atributo:
        assert ref.status == StatusReferencia.REVISAO_MANUAL
        assert ref in cesta.retidas
        assert len(ref.motivos) == 1 and "inclusão manual" in ref.motivos[0]
