"""Barreira por atributo: polegada, ângulo, cada medida do nome e a largura da
fita — referências de outro produto que a auditoria da cotação de 383 itens
(`docs/auditoria/2026-12-31-cotacao-383-itens.md`, §7) achou nas cestas.

A mesma `atributos.conflito` decide na busca (`estatistica._contradita`) e na
emissão (`cesta.contradicoes_na_cesta`). Cada contradição tem ao lado a
equivalência comercial que NÃO pode virar contradição.
"""

from types import SimpleNamespace

import pytest

from src.precos import atributos, estatistica
from src.precos.atributos import CONTRADIZ

DISCO_9 = 'DISCO DE DESBASTE 9"'
JOELHO_90 = "JOELHO SOLDAVEL 90 GRAUS 50 MM"
TUBO_32 = "TUBO PVC SOLDAVEL 32 MM 6 M"
FITA_25 = "FITA ADESIVA 25 MM X 50 M"


def _achado(item, ref):
    a = atributos.conflito(item, ref)
    return a and (a.tipo, a.atributo, a.motivo)


# ------------------------------------------------------------- contradições
@pytest.mark.parametrize("item, ref, atributo, na_fonte, no_item", [
    # §7, item 130: o disco de 7" estava na cesta do de 9"
    (DISCO_9, 'DISCO DE DESBASTE 7"', "medida", '7"', '9"'),
    (DISCO_9, "Disco de desbaste 7 polegadas para esmerilhadeira", "medida", '7"', '9"'),
    ('BROCA DE AÇO RÁPIDO 1/4"', 'BROCA ACO RAPIDO 5/16"', "medida", '5/16"', '1/4"'),
    ('JOELHO PVC ROSCÁVEL 1.1/2"', 'JOELHO PVC ROSCAVEL 1"', "medida", '1"', '1 1/2"'),
    # §7, item 230: o joelho de 45° na cesta do de 90°
    (JOELHO_90, "JOELHO SOLDAVEL 45 GRAUS 50 MM", "ângulo", "45°", "90°"),
    (JOELHO_90, "Joelho 45° soldável 50mm", "ângulo", "45°", "90°"),
    ("CURVA PVC 90º 40 MM", "CURVA PVC 45º 40 MM", "ângulo", "45°", "90°"),
    # §7, item 377: o 6 m conferia e ninguém olhava os 32 × 25 mm
    (TUBO_32, "TUBO PVC SOLDAVEL 25 MM 6 M", "medida", "25 mm", "32 mm"),
    (TUBO_32, "TUBO PVC SOLDÁVEL 6 METROS 40MM", "medida", "40 mm", "32 mm"),
    ("TUBO PVC SOLDAVEL 32 MM 6 M", "TUBO PVC SOLDAVEL 32 MM 3 M", "medida", "3 m", "6 m"),
    ("LUVA DE CORRER SOLDAVEL 40 MM", "LUVA DE CORRER SOLDAVEL 20 MM", "medida", "20 mm", "40 mm"),
    # a rosca de 3/4" (19 mm) não confirma o adaptador de 20 mm quando a fonte
    # diz o diâmetro soldável em mm (revisão do PR #315)
    ("ADAPTADOR PVC SOLDAVEL 20 MM", 'ADAPTADOR PVC SOLDAVEL 25 MM X 3/4"', "medida", "25 mm", "20 mm"),
    # a fita de 48 mm não é a de 25 mm
    (FITA_25, "FITA ADESIVA 48MM X 50M", "largura", "48 mm", "25 mm"),
    (FITA_25, "FITA ADESIVA 25MM X 10M", "comprimento", "10 m", "50 m"),
])
def test_outra_medida_ou_angulo_contradiz(item, ref, atributo, na_fonte, no_item):
    achado = _achado(item, ref)
    assert achado is not None and achado[:2] == (CONTRADIZ, atributo), achado
    assert na_fonte in achado[2] and no_item in achado[2], achado[2]


# ---------------------------------------------- equivalências que continuam
@pytest.mark.parametrize("item, ref", [
    # vergalhão: mm × polegada (NBR 7480), com e sem aspas
    ("VERGALHÃO CA-50 10 MM", 'VERGALHAO CA-50 3/8" BARRA 12M'),
    ("VERGALHÃO CA-50 8 MM", "Vergalhão em aço CA- 50 5/16. Vara com 12m."),
    ("VERGALHÃO CA-50 6,3 MM", 'VERGALHAO CA-50 1/4" BARRA 12M'),
    # polegada inteira: o disco de 180 mm é o de 7" (177,8 mm)
    ("DISCO DE CORTE 180 MM", 'DISCO DE CORTE 7" PARA ESMERILHADEIRA'),
    # fita de 25 mm é vendida como 24 mm
    ("FITA CREPE 25 MM X 50 M", "FITA CREPE 24MM X 50M"),
    ("FITA ADESIVA 48 MM X 50 M", "FITA ADESIVA 48MM X 50M TRANSPARENTE"),
    # protetor e disjuntor
    ("PROTETOR AURICULAR TIPO PLUG, ATENUAÇÃO ACIMA DE 21 DB",
     "PROTETOR AURICULAR TIPO PLUG SILICONE ATENUACAO ACIMA DE 22 DB"),
    ("DISJUNTOR DIN MONOPOLAR 6 A 32 A", "DISJUNTOR DIN MONOPOLAR 20 A CURVA C"),
    ("DISJUNTOR DIN MONOPOLAR 6 A 32 A", "DISJUNTOR DIN MONOPOLAR 30 A CURVA C"),
    # a mesma medida escrita de outro jeito
    (DISCO_9, 'DISCO DESBASTE 9" X 1/4" X 7/8"'),
    (DISCO_9, 'DISCO DE DESBASTE 7" E 9"'),
    (JOELHO_90, "JOELHO 90° SOLDAVEL 50MM"),
    (JOELHO_90, "JOELHO SOLDAVEL 90 GRAUS 50 MM TEMPERATURA MAXIMA 45 °C"),
    (TUBO_32, "TUBO PVC SOLDAVEL 32MM 6 METROS"),
    (TUBO_32, "TUBO PVC SOLDÁVEL 32 MM X 6 M, ESPESSURA 2,1 MM"),
])
def test_equivalencia_comercial_nao_contradiz(item, ref):
    assert _achado(item, ref) is None


@pytest.mark.parametrize("item, ref", [
    # bitola nominal do PVC: 25 mm é o 3/4" do comércio, não 19,05 mm
    ("TUBO PVC SOLDAVEL 25 MM 6 M", 'TUBO PVC SOLDAVEL 3/4" 6 M'),
    ('TUBO PVC SOLDAVEL 3/4" 6 M', "TUBO PVC SOLDAVEL 25 MM 6 M"),
    # "CA-50 3/8"": o 50 é a categoria do aço, não 50 3/8"
    ('VERGALHÃO CA-50 3/8"', 'VERGALHAO 3/8" CA50 12 M'),
    # fração sem aspas na fonte não contradiz: "1/2" também é meio quilo
    ('DISCO DE DESBASTE 9"', "DISCO DE DESBASTE 1/2 KG"),
    # "920 GRAUS" (erro de digitação real) não é ângulo; temperatura também não
    ("JOELHO SOLDAVEL 920 GRAUS 50 MM", "JOELHO SOLDAVEL 90 GRAUS 50 MM"),
    ("TINTA RESISTENTE A 600 GRAUS CELSIUS", "TINTA RESISTENTE A 300 GRAUS CELSIUS"),
    ("COLA RESISTENTE A 90 °C", "COLA RESISTENTE A 60 °C"),
])
def test_leitura_que_nao_decide(item, ref):
    achado = _achado(item, ref)
    assert achado is None or achado[0] != CONTRADIZ, achado


def test_fonte_calada_sobre_a_segunda_medida_nao_contradiz():
    # o diâmetro confere e a fonte não diz o comprimento: nada a contradizer
    assert _achado(TUBO_32, "TUBO PVC SOLDAVEL 32 MM MARROM") is None


# ----------------------------------------------------- o caminho da busca
def _referencia(descricao):
    return SimpleNamespace(descricao_original=descricao, unidade_normalizada="UNIDADE",
                           unidade_original="UN", valor_unitario_original=None,
                           valor_unitario_normalizado=None)


@pytest.mark.parametrize("item, ref, esperado", [
    (DISCO_9, 'DISCO DE DESBASTE 7"', True),
    (JOELHO_90, "JOELHO SOLDAVEL 45 GRAUS 50 MM", True),
    (TUBO_32, "TUBO PVC SOLDAVEL 25 MM 6 M", True),
    (FITA_25, "FITA ADESIVA 48MM X 50M", True),
    ("FITA CREPE 25 MM X 50 M", "FITA CREPE 24MM X 50M", False),
    ("VERGALHÃO CA-50 10 MM", 'VERGALHAO CA-50 3/8" BARRA 12M', False),
])
def test_busca_tira_da_disputa_a_referencia_contraditada(item, ref, esperado):
    assert estatistica._contradita(_referencia(ref), None, item) is esperado  # noqa: SLF001
