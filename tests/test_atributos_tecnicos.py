"""Ângulo, corrente, polos, composição e afins — redações REAIS da cotação
de 383 itens em produção (26/12/2026), em que preço de outro produto entrou
na cesta com CV abaixo de 25%."""

from decimal import Decimal

import pytest

from src.precos import atributos_tecnicos, equivalencia as eqv

JOELHO = "JOELHO PVC, SOLDÁVEL, 90 GRAUS, 20 MM, COR MARROM, PARA ÁGUA FRIA PREDIAL"
DPS = "DISPOSITIVO DPS CLASSE II, 1 POLO, TENSÃO MÁXIMA DE 175 V, CORRENTE MÁXIMA DE *{}* KA (TIPO AC)"
CONJ = '10A, 250V, CONJUNTO MONTADO PARA EMBUTIR 4" X 2" (PLACA + SUPORTE + MÓDULOS)'
QUADRO = ("QUADRO DE DISTRIBUIÇÃO COM BARRAMENTO TRIFÁSICO, DE EMBUTIR, EM CHAPA DE "
          "ACO GALVANIZADO, PARA {} DISJUNTORES DIN, 100 A")


def _classe(item, fonte):
    # o motor sempre informa a semelhança da redação (`matching.comparar`)
    achada = eqv.classificar(item, fonte, unidade_item="UNIDADE", unidade_fonte="UN",
                             semelhanca=Decimal("0.5"))
    return achada.classe if achada else None


@pytest.mark.parametrize("item, fonte", [
    # ângulo
    (JOELHO, "JOELHO, PVC SOLDAVEL, 45 GRAUS, 20 MM, COR MARROM, PARA AGUA FRIA PREDIAL"),
    ("JOELHO PVC, SOLDÁVEL, PB, 90GRAUS, DN 100MM, PARA ESGOTO PREDIAL",
     "JOELHO 45GR DE PVC RIGIDO P ESGOTO PREDIAL 100MM"),
    # corrente: valor × valor, valor × faixa, faixa × faixa
    ("DISJUNTOR TERMOMAGNÉTICO PARA TRILHO DIN (IEC), TRIPOLAR, 10 ATÉ 50A",
     "DISJUNTOR TERMOMAGNETICO PARA TRILHO DIN (IEC), TRIPOLAR, 63 A"),
    ("DISJUNTOR TERMOMAGNÉTICO PARA TRILHO DIN (IEC) MONOPOLAR, 63A",
     "DISJUNTOR MONOFÁSICO 16A TIPO DIN DISJUNTOR TERMOMAGNETICO PARA TRILHO DIN (IEC), MONOPOLAR, 6 - 32 A"),
    ("DISJUNTOR TIPO NEMA, BIPOLAR 60 ATE 100A, TENSÃO MÁXIMA 415V",
     "DISJUNTOR TIPO NEMA, BIPOLAR 10 ATE 50 A, TENSAO MAXIMA 415 V"),
    ("AUTOMÁTICO DE BOIA SUPERIOR/INFERIOR.15 A/250V",
     "CHAVE BOIA AUTOMATICA SUP/INF 25A, CORRENTE NOMINAL DE 25A EM 250V"),
    # polos
    ("DISJUNTOR TIPO NEMA, TRIPOLAR 10 ATE 50A, TENSÃO MÁXIMA DE 415V",
     "Disjuntor tipo nema bipolar de 10 ate 50A tensao maxima 415V"),
    ("DISJUNTOR DIN BIPOLAR 40A", "DISJUNTOR DIN 40A, Número Pólos:3"),
    # corrente de surto
    (DPS.format(90), DPS.format(20)),
    # composição do interruptor
    ("INTERRUPTOR SIMPLES " + CONJ, "INTERRUPTORES SIMPLES (3 MODULOS) " + CONJ),
    ("INTERRUPTOR SIMPLES + TOMADA 2P+T " + CONJ,
     "INTERRUPTOR SIMPLES + INTERRUPTOR PARALELO + TOMADA 2P+T " + CONJ),
    # o título repete a primeira seção; o conjunto é o que vem ligado por "+"
    ("INTERRUPTOR SIMPLES " + CONJ,
     "INTERRUPTOR SIMPLES - INTERRUPTOR SIMPLES + TOMADA 2P+T " + CONJ),
    ("TOMADA 2P+T 10A, 250V",
     "CONJUNTO DE UM (1) INTERRUPTOR SIMPLES, CORRENTE 10A, TENSÃO 250V, (10A-250V) E UMA (1) "
     "TOMADA PADRÃO, TRÊS (3) POLOS, CORRENTE 10A"),
    # módulo × conjunto; embutir × sobrepor
    ("INTERRUPTOR INTERMEDIÁRIO 10A, 250V (APENAS MODULO)", "INTERRUPTOR INTERMEDIARIO " + CONJ),
    ('INTERRUPTOR SIMPLES 10A, 250V, CONJUNTO MONTADO PARA SOBREPOR 4" X 2" (CAIXA + MODULO)',
     "INTERRUPTOR SIMPLES " + CONJ),
    # motor
    ("BOMBA SUBMERSÍVEL, ELÉTRICA, TRIFÁSICA, POTENCIA 3,75 HP",
     "BOMBA SUBMERSIVEL, ELETRICA, TRIFASICA, POTENCIA 0,99 HP"),
    # quadro
    (QUADRO.format(24), QUADRO.format(18)),
    # diâmetro soldável × rosca
    ('JOELHO PVC, SOLDÁVEL, COM BUCHA DE LATÃO, 90 GRAUS, 32MM X 3/4", PARA ÁGUA FRIA',
     'JOELHO PVC, SOLDAVEL, COM BUCHA DE LATAO, 90 GRAUS, 25 MM X 3/4", PARA AGUA FRIA'),
    # a vírgula colada escondia a polegada
    ('ADAPTADOR PVC, ROSCAVEL, COM FLANGES E ANEL DE VEDACAO,1" PARA CAIXA D\'AGUA',
     'ADAPTADOR PVC, ROSCAVEL, COM FLANGES E ANEL DE VEDACAO, 1/2", PARA CAIXA D\'AGUA'),
    ("PREGO DE AÇO POLIDO COM CABEÇA 17X27", "PREGO DE ACO POLIDO COM CABECA 18 X 24"),
])
def test_produto_de_outro_atributo_e_incompativel(item, fonte):
    assert _classe(item, fonte) == eqv.INCOMPATIVEL


@pytest.mark.parametrize("item, fonte", [
    (JOELHO, "JOELHO 90º SOLDÁVEL DE PVC DE 20MM, MARROM, PRESSÃO À TEMPERATURA DE 45ºC"),
    ("JOELHO PVC, SOLDÁVEL, PB, 90GRAUS, DN 100MM, PARA ESGOTO PREDIAL",
     "Joelho PVC Soldável 90G PB p/ Esgoto Predial DN 100MM"),
    ("DISJUNTOR DIN MONOPOLAR, 6 ATÉ 32A", "DISJUNTOR DIN MONOPOLAR, corrente nominal: 10, curva C"),
    ("DISJUNTOR DIN MONOPOLAR, 6 ATÉ 32A", "DISJUNTOR DIN MONOPOLAR 6 32A"),
    ("DISJUNTOR DIN TRIPOLAR 16A", "DISJUNTOR DIN TRIPOLAR, 10 - 50 A, INTERRUPÇÃO 6.000A"),
    ("DISJUNTOR DIN TRIPOLAR 63A", "DISJUNTOR TRIFÁSICO 3P 63A DIN"),
    (DPS.format(20), "DISPOSITIVO DPS CLASSE II, 1 POLO, TENSAO 175 V, CORRENTE MAXIMA DE 20 KA"),
    ("INTERRUPTOR SIMPLES + TOMADA 2P+T " + CONJ,
     "INTERRUPTOR SIMPLES - INTERRUPTOR SIMPLES + TOMADA 2P+T " + CONJ),
    ("INTERRUPTOR PARALELO " + CONJ,
     "Interruptor características adicionais: módulo INTERRUPTOR PARALELO " + CONJ),
    ("INTERRUPTOR SIMPLES 10A, 250V (APENAS MODULO)", "MÓDULO DE INTERRUPTOR SIMPLES 10A - 250V"),
    ("TOMADAS (2 MÓDULOS) 2P+T " + CONJ, 'TOMADA 2(2P+T 10A), 250V, CONJUNTO MONTADO PARA EMBUTIR 4" X 2"'),
    ("BOMBA SUBMERSÍVEL TRIFÁSICA, POTENCIA 3 HP", "BOMBA SUBMERSIVEL TRIFASICA 3 CV"),
    (QUADRO.format(24), QUADRO.format(24)),
])
def test_mesmo_atributo_com_outra_redacao_continua_elegivel(item, fonte):
    assert eqv.elegivel_automatica(_classe(item, fonte))


@pytest.mark.parametrize("item, fonte", [
    (JOELHO, "JOELHO PVC SOLDAVEL 20 MM MARROM AGUA FRIA"),
    (DPS.format(20), "DISPOSITIVO DPS CLASSE II, 1 POLO, TENSÃO MÁXIMA DE 175 V, CORRENTE MÁXIMA"),
    ("DISJUNTOR DIN MONOPOLAR 63A", "DISJUNTOR DIN MONOPOLAR CURVA C"),
])
def test_fonte_que_nao_diz_o_atributo_vai_para_revisao(item, fonte):
    assert _classe(item, fonte) == eqv.SIMILAR


@pytest.mark.parametrize("texto", [
    "PRUMO DE PAREDE EM ACO 700 A 750 G",
    "COMPACTADOR DE SOLO, PESO 125 A 150 KG, LARG. TRABALHO 400 A 450 MM",
    "PAPEL SULFITE A4 75 G/M2, PACOTE COM 500 FOLHAS",
    "BOMBA COM POTENCIA MINIMA DE 5 CV",
    "LUMINARIA COM INTERRUPTOR SIMPLES",
])
def test_nao_inventa_atributo_fora_da_familia(texto):
    assert atributos_tecnicos.ler(texto) == {}


def test_valor_declarado_pela_fonte_vence_a_faixa_do_catalogo():
    item = "DISJUNTOR DIN MONOPOLAR 10A"
    assert _classe(item, "DISJUNTOR 16A - DISJUNTOR DIN MONOPOLAR, 6 - 32 A") == eqv.INCOMPATIVEL


def test_motivo_diz_os_dois_valores():
    achada = eqv.classificar("DISJUNTOR DIN MONOPOLAR 63A", "DISJUNTOR DIN MONOPOLAR 6 A 32A")
    assert "corrente 6–32 A na fonte, 63 A no item" in achada.explicacao
