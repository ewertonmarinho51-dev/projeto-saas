"""
Trocas de produto que chegavam ao preço (cotação de 383 itens, 28/12/2026):
joelho de água fria no de esgoto (R$ 60 contra R$ 6), ponta e bolsa no de duas
bolsas, cabo rígido no flexível, lona de 75 e 200 micra na de 150 e tinta na
massa acrílica. Descrições reais das cestas.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import equivalencia

ESGOTO_75 = "JOELHO PVC, SOLDÁVEL, PB, 90 GRAUS, DN 75MM, PARA ESGOTO PREDIAL"
ESGOTO_BB = "JOELHO PVC, SOLDÁVEL, BB, 90 GRAUS, DN 40MM, PARA ESGOTO PREDIAL"
ESGOTO_PB = "JOELHO PVC, SOLDÁVEL, PB, 90 GRAUS, DN 40MM, PARA ESGOTO PREDIAL"
AGUA_40 = "JOELHO PVC, SOLDÁVEL, 90 GRAUS, 40MM, COR MARROM, PARA ÁGUA FRIA PREDIAL"
CABO = ("CABO DE COBRE, FLEXÍVEL, CLASSE 4 OU 5, ISOLAÇÃO EM PVC/A, ANTICHAMA BWF-B, "
        "1 CONDUTOR, 450/750 V, SEÇÃO NOMINAL 16 MM2")
LONA_150 = "LONA PLÁSTICA PESADA PRETA, E = 150 MICRA"
LONA_200 = "LONA PLÁSTICA EXTRA FORTE PRETA, E = 200 MICRA"
MASSA = "MASSA ACRÍLICA PARA SUPERFÍCIES INTERNAS E EXTERNAS (BALDE 18LT)"
TINTA = ("TINTA ACRÍLICA SEMIBRILHO LINHA PREMIUM 18L. TINTA ACRÍLICA SEMIBRILHO DE ALTA "
         "COBERTURA, RENDIMENTO NÃO INFERIOR A 270M2/LATA 18L/POR DEMÃO EM SUPERFÍCIES EM "
         "REBOCO, REPINTURA E MASSA.")


def _classe(item, fonte):
    return equivalencia.classificar(item, fonte, unidade_item="UNIDADE",
                                    unidade_fonte="UNIDADE", semelhanca=Decimal("0.5"))


@pytest.mark.parametrize("item, fonte, motivo", [
    (ESGOTO_75, "JOELHO MATERIA PRIMA PVC TIPO SOLDAVEL MEDIDAS 75MM ANGULO 90 GRAUS COR "
                "MARROM APLICACAO REDE DE AGUA FRIA", "rede água"),
    (ESGOTO_75, "JOELHO - MATERIA-PRIMA: PVC; DIAMETRO: 75MM; TIPO: SOLDAVEL; ANGULO: 90 "
                "GRAUS; APLICACAO: AGUA;", "rede água"),
    (ESGOTO_75, "JOELHO 90 GRAUS, PVC, SOLDAVEL, DN 75MM, INSTALADO EM PRUMA DE AGUA",
     "rede água"),
    (ESGOTO_75, "Joelho 90 graus de PVC rígido soldável; bitola de 75MM; na cor branca; para "
                "ser utilizado em instalação predial de água fria.", "rede água"),
    # marrom é a linha de água, ainda que o texto diga "e esgoto"
    (ESGOTO_BB, "Conexão Hidráulica, material em PVC cloreto de polivinila, cor marrom, joelho "
                "90°, fixação soldável, bitola lado soldável:40mm, para rede hidráulica e "
                "esgoto.", "rede água"),
    (AGUA_40, "JOELHO PVC, SOLDAVEL, 90 GRAUS, 40 MM, COR MARROM CLARO, LINHA ESGOTO", None),
    (AGUA_40, "JOELHO PVC, SOLDAVEL, 90 GRAUS, DN 40 MM, PARA ESGOTO PREDIAL", "rede esgoto"),
    (AGUA_40, "JOELHO PVC SOLDAVEL 90 GRAUS 40 MM PARA REDE DE AGUA PLUVIAL", "rede esgoto"),
    (ESGOTO_BB, "JOELHO PVC, SOLDAVEL, PB, 90 GRAUS, DN 40 MM, PARA ESGOTO PREDIAL",
     "encaixe ponta e bolsa"),
    (ESGOTO_PB, "JOELHO PVC, SOLDAVEL, BB, 90 GRAUS, SEM ANEL, DN 40 MM, PARA ESGOTO PREDIAL "
                "SECUNDARIO", "encaixe duas bolsas"),
    (CABO, "CABO DE COBRE, RIGIDO, CLASSE 2, ISOLACAO EM PVC/A, ANTICHAMA BWF-B, 1 CONDUTOR, "
           "450/750 V, SECAO NOMINAL 16 MM2", "condutor rígido"),
    (CABO, "CABO DE COBRE, CLASSE 2, ISOLACAO EM PVC/A, 1 CONDUTOR, 450/750 V, 16 MM2",
     "condutor rígido"),
    (CABO, "CABO MULTIPLEX QUADRIPLEX 3 FASES X 1 NEUTRO 16 MM², FLEXIVEL, ISOLADO, 750 V, "
           "1 CONDUTOR NEUTRO",
     "condutores 4 condutor"),
    (CABO, "CABO DE COBRE MULTIPLEX 16 MM2, ISOLADO, 750 V", "condutores 2 ou mais"),
    (CABO, "CABO DE COBRE MULTIPLEX, 1 CONDUTOR NEUTRO, 16 MM2, ISOLADO, 750 V",
     "condutores 2 ou mais"),
    (LONA_150, "LONA PLASTICA PRETA 0,20 MM", "espessura 200 micra"),
    (LONA_150, "Lona Plástica espessura: 0,20, largura: 4, cor: preta, aplicação: proteção "
               "pisos e outros materiais em reformas.", "espessura 200 micra"),
    (LONA_150, "Lona plástica preta, 75 micras, com 6m de largura x 100 metros de comprimento",
     "espessura 75 micra"),
    (LONA_150, "LONA PLÁSTICA, ESPESSURA 0,8 MM, LARGURA 4 M, COR PRETA", "espessura 800 micra"),
    (LONA_150, "Lona Plástica espessura: 200, largura: 8, comprimento: 50, cor: preta",
     "espessura 200 micra"),
    (ESGOTO_75, "JOELHO PVC SOLDAVEL 90 GRAUS 75 MM CONFORME NBR 5648", "rede água"),
])
def test_a_troca_de_produto_nao_vira_preco(item, fonte, motivo):
    classe = _classe(item, fonte)
    if motivo is None:                 # marrom no item de água: é o pedido
        assert classe.classe != equivalencia.INCOMPATIVEL, classe.explicacao
        return
    assert classe.classe == equivalencia.INCOMPATIVEL, classe.explicacao
    assert any(motivo in d for d in classe.divergem), classe.divergem


@pytest.mark.parametrize("item, fonte", [
    (ESGOTO_75, "JOELHO 90 GRAUS; MATERIA-PRIMA: PVC; DIAMETRO: 75MM; TIPO: SOLDAVEL; "
                "APLICACAO: ESGOTO;"),
    # a rede de esgoto também se prova pela série, pela norma e pela cor ocre
    (ESGOTO_75, "JOELHO PVC SOLDAVEL 90 GRAUS DN 75MM SERIE NORMAL"),
    (ESGOTO_75, "JOELHO PVC SOLDAVEL 90 GRAUS DN 75MM NBR 5688"),
    ("LUVA DE CORRER PVC, JE, DN 150MM, PARA REDE COLETORA DE ESGOTO (NBR 10569)",
     "LUVA CORRER PVC OCRE JE DN 150MM"),
    # quem não diz a rede vale no item de água; quem não diz o encaixe, nos dois
    (AGUA_40, "JOELHO PVC SOLDAVEL 90 GRAUS 40 MM"),
    (ESGOTO_BB, "JOELHO PVC, SOLDAVEL, 90 GRAUS, DN 40 MM, PARA ESGOTO PREDIAL"),
    (ESGOTO_BB, "JOELHO PVC, SOLDAVEL, BOLSA E BOLSA, 90 GRAUS, DN 40 MM, PARA ESGOTO"),
    (ESGOTO_PB, "JOELHO PVC, SOLDAVEL, PONTA E BOLSA, 90 GRAUS, DN 40 MM, PARA ESGOTO"),
    # "hidráulica e esgoto" sem cor serve às duas redes
    (AGUA_40, "JOELHO PVC SOLDAVEL 90 GRAUS 40 MM PARA REDE HIDRAULICA E ESGOTO"),
    # água pluvial não é água fria
    ("CAP PVC, SERIE R, DN 100MM, PARA ESGOTO OU ÁGUAS PLUVIAIS PREDIAIS",
     "CAP PVC SERIE R DN 100MM PARA REDE DE AGUAS PLUVIAIS"),
    (CABO, "CABO DE COBRE FLEXIVEL, ENCORDOAMENTO CLASSE 5, ISOLACAO EM PVC, 1 CONDUTOR, "
           "450/750 V, 16 MM2"),
    (CABO, "CABO DE COBRE, ISOLACAO EM PVC ANTICHAMA, 1 CONDUTOR, CLASSE 1 KV, 450/750 V, "
           "16 MM2"),
    (LONA_150, "LONA PLASTICA PESADA PRETA, E = 150 MICRA - 4X1 MT"),
    (LONA_150, "LONA PLASTICA PRETA 0,15 MM"),
    ("CABO DE COBRE QUADRIPLEX 4 CONDUTORES 16 MM2 750 V",
     "CABO DE COBRE MULTIPLEX 4 CONDUTORES 16 MM2 750 V"),
    (LONA_200, "Lona Plástica espessura: 0,20, largura: 4, cor: preta, aplicação: proteção "
               "pisos"),
    (LONA_200, "Lona Plástica espessura: 200, largura: 8, comprimento: 50, cor: preta e branca"),
    (MASSA, "0006164 - MASSA ACRILICA 18LT. Especificacao: facil de aplicar, para receber "
            "tinta"),
])
def test_o_produto_certo_continua_valendo(item, fonte):
    classe = _classe(item, fonte)
    assert classe.classe in (equivalencia.EQUIVALENTE, equivalencia.MESMO_ITEM), \
        classe.explicacao


def test_item_de_esgoto_exige_que_a_fonte_diga_a_rede():
    """Só joelhos de água omitiam a rede: 17,34 e 23,80 contra 2,15."""
    classe = _classe(ESGOTO_BB, "JOELHO 90 GRAUS, PVC, SOLDÁVEL, DN 40MM")
    assert classe.classe == equivalencia.SIMILAR
    assert any("rede esgoto" in f for f in classe.faltam)


@pytest.mark.parametrize("item, fonte", [
    (MASSA, TINTA), (MASSA, "AQUISICAO DE " + TINTA),
    ("TINTA ACRÍLICA FOSCA BRANCA 18L", "MASSA ACRILICA 18L SOB TINTA ACRILICA BRANCA"),
])
def test_tinta_nao_e_massa_mesmo_citando_a_massa(item, fonte):
    classe = _classe(item, fonte)
    assert classe.classe in (equivalencia.SIMILAR, equivalencia.INCOMPATIVEL)
    assert "que o produto é" in classe.explicacao


def test_rede_so_se_le_em_peca_hidraulica():
    for texto in ("LUVA DE COURO MARROM TAMANHO 40 MM", "TUBO COLETOR DE AMOSTRA 40 MM"):
        assert "rede" not in equivalencia.atributos(texto)


def test_espessura_da_lona_de_unidade_incerta_nao_e_lida():
    assert "micragem" not in equivalencia.atributos("LONA PRETA ESPESSURA: 8, LARGURA: 4")


def test_lona_sem_espessura_vai_para_a_revisao():
    classe = _classe(LONA_150, "LONA PLASTICA, COR DE UM LADO PRETA E OUTRO LADO BRANCO, 4 M "
                               "de largura")
    assert classe.classe == equivalencia.SIMILAR
    assert any("espessura 150 micra" in f for f in classe.faltam)
