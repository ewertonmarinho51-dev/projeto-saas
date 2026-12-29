"""O V2 oficial põe a comparabilidade antes da escala, sem olhar preço.

Regressão de 26/12/2026: nos 210 itens do caso real, a ordem técnica sem a
nota de comparabilidade trocava o produto pedido por um só parecido
(envelope 229x324 no lugar do 114x229) porque a quantidade comprada era mais
próxima. Sem rede e sem banco.
"""
from datetime import date
from decimal import Decimal

from src.precos import estatistica, sombra
from src.precos.matching import Comparabilidade
from src.precos.modelo import Fonte, NaturezaValor, Referencia

FONTE = Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial")


def _ref(i, preco="10", *, quantidade="100", orgao=None):
    return Referencia(
        fonte=FONTE, id_externo=f"r{i:03d}", bruto={"orgao_cnpj": orgao or f"O{i}"},
        descricao_original="ENVELOPE", unidade_original="UN",
        valor_unitario_original=Decimal(preco), valor_unitario_normalizado=Decimal(preco),
        quantidade_original=Decimal(quantidade),
        natureza_valor=NaturezaValor.PRATICADO, data_compra=date(2026, 6, 1))


def _cesta(pares, **kw):
    return estatistica.selecionar_cesta(
        [(r, Comparabilidade(Decimal(nota))) for r, nota in pares],
        teto=5, motor_v2=True, quantidade_item=Decimal("100"), **kw)


def _ids(cesta):
    return sorted(r.id_externo for r in cesta.selecionadas)


def test_mais_parecida_vence_a_de_quantidade_mais_proxima():
    parecidas = [(_ref(i, quantidade="100"), "0.70") for i in range(5)]
    exatas = [(_ref(i, quantidade="90000"), "0.95") for i in range(5, 10)]
    assert _ids(_cesta(parecidas + exatas)) == [f"r{i:03d}" for i in range(5, 10)]


def test_diferenca_menor_que_um_ponto_nao_decide():
    longe = [(_ref(i, quantidade="90000"), "0.904") for i in range(5)]
    perto = [(_ref(i, quantidade="100"), "0.901") for i in range(5, 10)]
    assert _ids(_cesta(longe + perto)) == [f"r{i:03d}" for i in range(5, 10)]


def test_o_preco_nao_muda_a_escolha():
    notas = ["0.95", "0.9", "0.85", "0.8", "0.75", "0.72", "0.7", "0.68"]
    precos = ["10", "9", "11", "10", "12", "1", "2", "999"]
    escolhas = {tuple(_ids(_cesta([(_ref(i, precos[(i + g) % 8]), n)
                                   for i, n in enumerate(notas)]))) for g in range(8)}
    assert len(escolhas) == 1


def test_reservas_seguem_a_mesma_ordem():
    cesta = _cesta([(_ref(i), str(Decimal("0.99") - Decimal(i) / 100)) for i in range(9)])
    assert [r.id_externo for r in cesta.excedentes] == ["r005", "r006", "r007", "r008"]


def test_diagnostico_e_oficial_escolhem_igual():
    pares = [(_ref(i, quantidade=str(100 * (i + 1))), Comparabilidade(Decimal(n)))
             for i, n in enumerate(["0.7", "0.95", "0.8", "0.9", "0.75", "0.85", "0.99"])]
    ids = sombra.diagnosticar(pares, quantidade_item=Decimal("100"))["selecao"]["ids"]
    cesta = estatistica.selecionar_cesta(pares, teto=5, motor_v2=True,
                                         quantidade_item=Decimal("100"))
    assert sorted(map(sombra.chave_canonica, cesta.selecionadas)) == ids
