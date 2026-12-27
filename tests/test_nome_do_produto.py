"""Atributo igual só prova equivalência do MESMO produto (27/12/2026).
Textos reais das cestas de produção."""

from decimal import Decimal

import pytest

from src.precos import cotacoes
from src.precos import equivalencia as eqv
from src.precos import nome_do_produto as nome


def _classe(item, fonte, semelhanca="0.5", **k):
    achada = eqv.classificar(item, fonte, convertida=True,
                             semelhanca=Decimal(semelhanca), **k)
    return achada.classe if achada else None


FORRO = ("FORRO DE PVC LISO, BRANCO, RÉGUA DE 20CM, ESPESSURA DE 8MM A 10MM, "
         "COMPRIMENTO 6M (SEM COLOCAÇÃO)")
MASSA = "MASSA ACRÍLICA PARA SUPERFÍCIES INTERNAS E EXTERNAS (BALDE 18LT)"
TUBO = "TUBO PVC, SOLDÁVEL, DE 32MM, ÁGUA FRIA (NBR-5648)"
CAP = "CAP PVC, SOLDÁVEL, 20MM, PARA ÁGUA FRIA PREDIAL"
RODA = "RODA FORRO EM PVC, PARA FORRO DE PVC, COMPRIMENTO 6M"
MESA = ("Forro Mesa material: linho, formato: retangular, comprimento: 46, "
        "largura: 36, cor: branca, características adicionais: jogo americano")


@pytest.mark.parametrize("fonte", [
    MESA, "FORRO DE MESA EM PVC, COR BRANCA", "FORRO PARA MESA BRANCO"])
def test_forro_de_mesa_nao_e_forro_de_pvc(fonte):
    assert _classe(FORRO, fonte) == eqv.INCOMPATIVEL
    assert "forro de mesa" in cotacoes._impedimento_de_inclusao(  # noqa: SLF001
        {"descricao_original": fonte}, {"descricao": FORRO})


def test_forro_de_mesa_pedido_continua_aceito():
    assert _classe("FORRO DE MESA BRANCO", MESA) == eqv.EQUIVALENTE


@pytest.mark.parametrize("item, fonte", [
    (MASSA, "TINTA ACRÍLICA EXTERNA 18 LITROS. INDICADO PARA PINTURA DE SUPERFÍCIES EXTERNAS "
            "E INTERNAS DE REBOCO, MASSA ACRÍLICA, TEXTURAS, CONCRETO E SUPERFÍCIES INTERNAS "
            "DE MASSA CORRIDA E GESSO."),
    (TUBO, "LUVA DE CORRER PARA TUBO SOLDAVEL PVC 32MM PARA AGUA FRIA PREDIAL NBR 5648"),
    (TUBO, "JOELHO DE PVC SOLDÁVEL PARA ÁGUA 45 DN 32MM. JOELHO DE PVC RÍGIDO 45º PARA TUBO "
           "SOLDÁVEL DN 32MM, COR MARROM"),
    (TUBO, "ADESIVO PLÁSTICO PARA TUBOS E CONEXÕES 32MM"),
    (CAP, "Luva Pvc LUVA PVC SOLDÁVEL MARROM 20MM PARA TUBULAÇÃO DE ÁGUA FRIA PREDIAL"),
    (FORRO, 'Acabamento material: pvc, comprimento: 6, cor: branco, emenda tipo: "h" '
            "EMENDA DE PVC RÍGIDO PARA FORRO; COR: BRANCO"),
    (RODA, "Forro Teto material: pvc, comprimento: 6 m, características adicionais: emenda "
           "para forro pvc, tipo: h, aplicação: forro teto"),
    ("TAMPA DE PLÁSTICO 500 ML", "POTE PLÁSTICO 500 ML COM TAMPA"),
    ("PORTA CANETA ACRÍLICO AZUL", "CANETA ESFEROGRÁFICA AZUL"),
    ("COMPUTADOR 220 V", "MICROSCÓPIO COMPUTADORIZADO 220 V"),
    ("GRAMPO 26/6 COBREADO AZUL", "GRAMPEADOR 26/6 AZUL"),
])
def test_produto_so_citado_ou_ausente_vai_para_revisao(item, fonte):
    achada = eqv.classificar(item, fonte, convertida=True, semelhanca=Decimal("0.5"))
    assert achada.classe == eqv.SIMILAR
    assert "que o produto é" in achada.explicacao


@pytest.mark.parametrize("item, fonte", [
    (FORRO, "Bloco De Concreto, Tipo:Guia Construída Em Concreto Armado FORRO DE PVC, FRISADO, "
            "BRANCO, REGUA DE 20 CM (SEM COLOCACAO)"),       # catálogo errado, produto certo
    (FORRO, "Forro Teto material: pvc, comprimento: 6.000, cor: branca Forro de PVC Branco"),
    (MASSA, "MASSA ACRÍLICA 18L 25KG para nivelamento de superfícies"),
    (TUBO, "TUBO PVC SOLDAVEL 32MM PARA AGUA FRIA"),
    (TUBO, "Tubos de PVC rígido soldável 32 mm"),
    (CAP, "Conexão Hidráulica material: pvc, tipo: cap, tipo fixação: soldável, bitola: 20 MM"),
    ("BATERIA LITHIUM 3V CR2032", "PILHA NAO RECARREGAVEL - Modelo: CR2032 Tensão: 3V"),
    ("DISJUNTO TERMOMAGNÉTICO 32 A", "DISJUNTOR TERMOMAGNETICO 32 A"),
    ("CONTRACAPA PARA ENCADERNAÇÃO A4", "CONTRA CAPA PARA ENCADERNACAO FORMATO A4"),
    ("POUCH PLÁSTICO PARA PLASTIFICAÇÃO A4", "Plástico para plastificação, medidas A4"),
    ("PORTA DE VIDRO TEMPERADO INCOLOR, INSTALADA NO LOCAL",
     "FORNECIMENTO E INSTALAÇÃO DE VIDRO TEMPERADO INCOLOR DESCRIÇÃO: PARA PORTAS"),
    ("BLOQUETE/PISO INTERTRAVADO DE CONCRETO 16 FACES", "PISO DE CONCRETO INTERTRAVADO 16 FACES"),
    ("BACIA SANITÁRIA COM CAIXA ACOPLADA, BRANCA", "Vaso Sanitário material: louça, cor: branca"),
    ("ÓLEO PARA MOTOR DOIS TEMPOS 500ML", "Lubrificante 2T Náutico (500 ml)"),
    ("CAIXA COM 12 LÁPIS PRETO", "LÁPIS PRETO"),              # embalagem não é nome
])
def test_produto_oferecido_com_outra_redacao_continua_valendo(item, fonte):
    assert nome.oferecido(item, fonte)
    assert eqv.elegivel_automatica(_classe(item, fonte))


@pytest.mark.parametrize("item, fonte", [
    (MASSA, "MASSA CORRIDA PVA 18 L"), ("MASSA CORRIDA 25KG", "MASSA ACRÍLICA 25KG"),
    (FORRO, "FORRO DE GESSO BRANCO")])
def test_qualificador_que_muda_o_produto(item, fonte):
    assert _classe(item, fonte) == eqv.INCOMPATIVEL


def test_mesmo_codigo_dispensa_o_nome_e_redacao_distante_segue_com_o_matching():
    fonte = "LUVA PVC SOLDÁVEL 20MM"
    assert _classe(CAP, fonte, mesmo_codigo=True) == eqv.MESMO_ITEM
    assert _classe("TESOURA ESCOLAR", "CONEXÃO HIDRÁULICA", "0") is None


def test_divergencia_de_atributo_continua_prevalecendo():
    assert _classe(TUBO, "LUVA PARA TUBO SOLDÁVEL DE PVC 50MM") == eqv.INCOMPATIVEL


@pytest.mark.parametrize("um, varios", [
    ("MOTOR", "MOTORES"), ("ANEL", "ANÉIS"), ("TUBO", "TUBOS"), ("CONEXÃO", "CONEXÕES"),
    ("LENÇOL", "LENÇÓIS"), ("FUNIL", "FUNIS"), ("BOMBOM", "BOMBONS"), ("GIZ", "GIZES"),
    ("LUMINÁRIA", "LUMINÁRIAS"), ("PÃO", "PÃES"), ("MURAL", "MURAIS"), ("GÁS", "GASES")])
def test_singular_e_plural_sao_o_mesmo_nome(um, varios):
    assert nome.oferecido(f"{um} 220 V", f"{varios} 220 V")
    assert nome.oferecido(f"{varios} 220 V", f"{um} 220 V")


def test_nomes_curtos_parecidos_continuam_diferentes():
    assert not nome.oferecido("PORTA 220 V", "PORTAL 220 V")
    assert not nome.oferecido("LUVA 20 MM", "LUA 20 MM")


def test_tinta_para_pinturas_de_superficies_nao_e_massa():
    """Item 299 em produção, já com a regra: "Pinturas", no plural, escapava."""
    tinta = ("Tinta acrílica premium a base d'água, 18 litros, cor Branco Neve. \n-Para fins: "
             "Pinturas de superfícies de ambientes externos e internos de reboco, massa acrílica, "
             "massa corrida, texturas, concreto. \n-Embalagem: Lata 18 Litros")
    assert not nome.oferecido(MASSA, tinta)
    assert _classe(MASSA, tinta) != eqv.EQUIVALENTE
    assert nome.oferecido("TINTA ACRÍLICA 18L", tinta)


@pytest.mark.parametrize("fonte", [
    "Pintura de paredes internas com tinta acrílica", "SERVIÇO DE PINTURAS EM ALVENARIA"])
def test_pintura_contratada_e_o_proprio_nome(fonte):
    assert nome.oferecido("PINTURA DE PAREDE INTERNA", fonte)


def _tubo(dn, bolsa, extra=""):
    return ("Tubo Pvc Soldável, Aplicação:Hidráulica, Cor:Marrom, "
            f"Diâmetro Nominal:{dn} MM, Comprimento:6 M, Comprimento {extra}Bolsa:{bolsa} MM, "
            "Espessura Paredes:1,70 MM")


@pytest.mark.parametrize("extra", ["", "da "])
def test_bolsa_do_tubo_nao_e_o_diametro_dele(extra):
    """Item 377 em produção: tubo de 25 mm com bolsa de 32 mm, por tubo de 32."""
    assert _classe(TUBO, _tubo(25, 32, extra)) == eqv.INCOMPATIVEL
    assert _classe(TUBO, _tubo(32, 25, extra)) == eqv.EQUIVALENTE
