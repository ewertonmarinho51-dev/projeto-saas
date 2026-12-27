"""
Referências do produto certo que a comparação retinha (cotação de 383 itens,
27/12/2026): 41 itens parados em "Revisar similaridade". Descrições reais. Cada
regra traz o que passa a valer e o que tem de continuar de fora.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import atributos, equivalencia

FORA = (equivalencia.SIMILAR, equivalencia.INCOMPATIVEL)


def _decisao(item, fonte, unidade="UNIDADE", unidade_fonte=None):
    unidade_fonte = unidade_fonte or unidade
    classe = equivalencia.classificar(item, fonte, unidade_item=unidade,
                                      unidade_fonte=unidade_fonte,
                                      semelhanca=Decimal("0.5"))
    return classe, atributos.conflito(item, fonte, unidade_item=unidade,
                                      unidade_fonte=unidade_fonte)


def _vale(item, fonte, unidade="UNIDADE") -> bool:
    classe, conflito = _decisao(item, fonte, unidade)
    return conflito is None and (classe is None or classe.classe not in FORA)


def _outro_produto(item, fonte, unidade="UNIDADE") -> bool:
    classe, conflito = _decisao(item, fonte, unidade)
    return (conflito is not None and conflito.tipo == atributos.CONTRADIZ) or (
        classe is not None and classe.classe == equivalencia.INCOMPATIVEL)


VERGALHAO_8 = "AÇO CA-50, 8,0 MM, VERGALHÃO DE 12M"
VERGALHAO_12_OU_16 = "AÇO CA-50, 12,5 MM OU 16,0 MM, VERGALHÃO DE 12M"
JOELHO_LATAO = ('JOELHO PVC, SOLDÁVEL, COM BUCHA DE LATÃO, 90 GRAUS, 20 MM S 1/2", '
                "PARA ÁGUA FRIA")
TELHA = "TELHA RESIDENCIAL 2.44XL.10 6MM"
MADERITE = "MADERITE RESINADO, 6MM, FOLHA 1.10M X 2,20M"
BLOQUETE = "BLOQUETE/PISO INTERTRAVADO DE CONCRETO - MODELO ONDA/16 FACES 10CM 35MPA"
DISJUNTO = "DISJUNTO TERMOMAGNÉTICO PARA TRILHO DIN (IEC), BIPOLAR, 6 ATÉ 32 A"
BIPOLAR = ('INTERRUPTOR BIPOLAR SIMPLES 10A. 250V, CONJUNTO MONTADO PARA EMBUTIR 4"X2" '
           "(PLACA + SUPORTE + MODULO)")
ESMALTE = "TINTA ESMALTE BASE ÁGUA PREMIUM ACETINADO (BALDE COM 18 LITROS)"
CAIXA_DAGUA = "CAIXA D'AGUA EM POLIETILENO 500 LITROS, COM TAMPA"
DPS = ("DISPOSITIVO DPS CLASSE II, 1 POLO, TENSÃO MÁXIMA DE 275 V, CORRENTE MÁXIMA DE "
       "*40* KA (TIPO AC)")


def _interruptor(tipo: str, secoes: int) -> str:
    return (f"Interruptor tipo: {tipo}, quantidade seções: {secoes}, características "
            'adicionais: conjugado com placa 4" x 2", aplicação: caixa 4 x 2 pol, tipo '
            "acionamento: tecla simples horizontal, acabamento: com placa e parafuso, "
            "posição relativa: embutir, tensão nominal: 250, corrente nominal: 10, "
            "material: termoplástico auto-extinguível, formato: retangular")


@pytest.mark.parametrize("item, fonte, unidade", [
    (VERGALHAO_8, "VERGALHÃO\nVergalhão em aço CA- 50 5/16. Vara com 12m.", "UNIDADE"),
    (JOELHO_LATAO, "JOELHO PVC, SOLDAVEL, COM BUCHA DE LATÃO, 90 GRAUS 20MM X 1/2, PARA "
                   "AGUA FRIA PREDIAL.", "UNIDADE"),
    (JOELHO_LATAO, "JOELHO COM 90° GRAUS. SOLDÁVEL E ROSCÁVEL, COM BUCHA DE LATÃO. APLICAÇÃO: "
                   "ÁGUA FRIA. MATERIAL: PVC. COR: AZUL 20X1/2", "UNIDADE"),
    (TELHA, "TELHA DE FIBROCIMENTO 6MM (2,44 X 1,10)", "UNIDADE"),
    (TELHA, "Telha comprimento: 240, espessura: 6, largura: 110, material: fibrocimento, "
            "tipo: ondulada TELHA FIBROCIMENTO 6MM 2,44 METRO", "UNIDADE"),
    (MADERITE, "CHAPA/PAINEL DE MADEIRA COMPENSADA RESINADA (MADEIRITE RESINADO ROSA) PARA "
               "FORMA DE CONCRETO, DE 2200 X 1100MM, ESPESSURA 6MM", "UNIDADE"),
    (MADERITE, "MADEIRITE RESINADO MR (COLA BRANCA) 110CMX6MMX2,2M. CHAPA DE COMPENSADO "
               "RESINADO MULTI-LAMINADO DE PINUS", "UNIDADE"),
    (BLOQUETE, "BLOCO DE CONCRETO INTERTRAVADOS TIPO 16 FACES FABRICADOS COM CONCRETO "
               "USINADO FCK 35MPA 22x11 10cm", "METRO QUADRADO"),
    ("ARAME COZIDO", "ARAME, MATERIAL FERRO, BITOLA 18, APLICAÇÃO CONSTRUÇÃO CIVIL, "
                     "CARACTERÍSTICASADICIONAIS RECOZIDO", "QUILOGRAMA"),
    (DISJUNTO, "DISJUNTOR BIPOLAR 25A. TIPO DE DISJUNTOR: BIPOLAR. CORRENTE NOMINAL: 25A "
               "(AMPERES). CURVA C. INSTALAÇÃO: MONTAGEM EM TRILHO DIN, COMPATÍVEL COM "
               "QUADROS DE DISTRIBUIÇÃO ELÉTRICA. NÚMERO DE POLOS: 2", "UNIDADE"),
    (BIPOLAR, _interruptor("bipolar  simples", 1), "UNIDADE"),
    (ESMALTE, "Tinta Acrílica TINTA ESMALTE BASE AGUA PREMIUM ACETINADO EMBALAGEM 18LTS; "
              "COR: BRANCO", "UNIDADE"),
    ("DILUENTE AGUARRÁS 5 LT", "SOLVENTE DILUENTE À BASE DE AGUARRÁS - EMBALAGEM 5 LITROS",
     "UNIDADE"),
    (DPS, "PROTETOR CONTRA SURTO DE TENSAO, TENSAO NOMINAL:275 V, CORRENTE MAXIMA "
          "SURTO:40 KA, MODELO:DPS 1P", "UNIDADE"),
])
def test_o_produto_pedido_concorre(item, fonte, unidade):
    assert _vale(item, fonte, unidade), _decisao(item, fonte, unidade)


@pytest.mark.parametrize("item, fonte, unidade", [
    # bitola em fração lida: agora a errada é recusada, não "não informada"
    (VERGALHAO_8, "VERGALHÃO\nVergalhão em aço CA- 50 5/8. Vara com 12m.", "UNIDADE"),
    (VERGALHAO_12_OU_16, "VERGALHÃO\nVergalhão em aço CA- 50 3/8. Vara com 12m.", "UNIDADE"),
    (JOELHO_LATAO, "JOELHO PVC, SOLDAVEL, COM BUCHA DE LATAO, 90 GRAUS, 25 MM X 3/4, PARA "
                   "AGUA FRIA PREDIAL", "UNIDADE"),
    # comprimento, largura e espessura da telha
    (TELHA, "TELHA ONDULADA 1,10 X 1,83 X 6MM [6313]", "UNIDADE"),
    (TELHA, "TELHA RESIDENCIAL 3.66XL.10 6MM", "UNIDADE"),
    (TELHA, "Telha comprimento: 244, espessura: 5, largura: 110, material: cimento "
            "amianto, tipo: ondulada TELHA ONDULADA (B) 6MM 1.53X", "UNIDADE"),
    # piso de 6 e de 8 cm não é o de 10 cm, ainda que a largura seja 10 cm
    (BLOQUETE, "Bloco intertravado de concreto (paver), modelo onda, 16 faces, medindo 20 cm "
               "x 10 cm x 8 cm (comprimento x largura x espessura), 35 MPa", "METRO QUADRADO"),
    (BLOQUETE, "Bloco de Concreto, Comprimento:20 Cm, Largura:10 Cm, Altura:6 Cm, "
               "Tipo:intertravado Em Cimento, 35Mpa Piso Intertravado 6 cm (Paver)",
     "METRO QUADRADO"),
    ("ARAME COZIDO", "Arame bitola: 1,47, material: cobre recozido", "QUILOGRAMA"),
    (DISJUNTO, "DISJUNTOR TERMOMAGNETICO PARA TRILHO DIN (IEC), BIPOLAR, 40 A", "UNIDADE"),
    (DISJUNTO, "DISJUNTOR UNIPOLAR 25A. TIPO DE DISJUNTOR: UNIPOLAR. MONTAGEM EM TRILHO DIN",
     "UNIDADE"),
    (BIPOLAR, _interruptor("bipolar  simples", 2), "UNIDADE"),
    ('INTERRUPTOR SIMPLES 10A, 250V, CONJUNTO MONTADO PARA EMBUTIR 4"X 2" (PLACA + SUPORTE '
     "+ MODULO)", _interruptor("paralelo_(three-way)", 2), "UNIDADE"),
    (CAIXA_DAGUA, "Tampa caixa d’água\nTampa para caixa d’água, em polietileno, para caixa "
                  "de 500 litros", "UNIDADE"),
    (DPS, "PROTETOR CONTRA SURTO DE TENSAO, TENSAO NOMINAL:275 V, CORRENTE MAXIMA "
          "SURTO:20 KA, MODELO:DPS 1P", "UNIDADE"),
])
def test_o_outro_produto_e_recusado(item, fonte, unidade):
    assert _outro_produto(item, fonte, unidade), _decisao(item, fonte, unidade)


@pytest.mark.parametrize("item, fonte, unidade", [
    # sem a prova escrita, continua com o servidor
    ("ARAME COZIDO", "Arame aplicação: produção, bitola: 1,05, material: aço carbono",
     "QUILOGRAMA"),
    (MADERITE, "Maderite para forma 6mm 1,10 x 2,20m cola fenólica.", "UNIDADE"),
    (DPS, "DISJUNTOR MONOFASICO E MONOPOLAR 40 A DIN TENSAO NOMINAL 220 VCA", "UNIDADE"),
    (TELHA, "TELHA DE FIBROCIMENTO ONDULADA 2,44 X 1,10", "UNIDADE"),
    (BLOQUETE, "Forma Pre - Fabricada tipo: bloco de concreto, modelo: blocos de concreto "
               "intertravados 16 faces 10cm 35MPA", "METRO QUADRADO"),
    ("COMPENSADO DE PARICÁ 10MM 1,60M X 2,20M (FOLHA)",
     "COMPENSADO MADEIRA, MATERIAL VIROLA NAVAL, COMPRIMENTO 2,20 M, LARGURA 1,60 M, "
     "ESPESSURA 10 MM", "UNIDADE"),
    # quantidade na caixa continua exigindo prova
    ("PILHA ALCALINA AA", "PILHA ALCALINA AA, CAIXA COM 4 UNIDADES", "UNIDADE"),
    (CAIXA_DAGUA, "CAIXA D'AGUA POLIETILENO 500 LITROS COM TAMPA, EMBALAGEM COM 2", "UNIDADE"),
])
def test_sem_prova_continua_em_revisao(item, fonte, unidade):
    assert not _vale(item, fonte, unidade)
    assert not _outro_produto(item, fonte, unidade), _decisao(item, fonte, unidade)


@pytest.mark.parametrize("fonte, bitola", [
    ("AÇO - Aço CA-50 16,0 MM, Vergalhão (Barra 12M)", "16 mm"),
    ("VERGALHÃO\nVergalhão em aço CA- 50 1/2. Vara com 12m.", "12,5 mm")])
def test_item_com_duas_bitolas_nao_mistura_precos(fonte, bitola):
    """"12,5 OU 16" são duas barras de preços diferentes: a cesta não faz a
    média delas; o motivo diz ao servidor o que falta definir."""
    classe, _ = _decisao(VERGALHAO_12_OU_16, fonte)
    assert classe.classe == equivalencia.SIMILAR
    assert "o item aceita 12,5 mm ou 16 mm" in classe.faltam[0]
    assert classe.faltam[0].endswith(f"esta é de {bitola}")


def test_sem_ou_no_item_o_motivo_e_a_bitola_que_falta():
    classe, _ = _decisao("AÇO CA-50, 12,5 MM E 16,0 MM, VERGALHÃO DE 12M",
                         "AÇO - Aço CA-50 16,0 MM, Vergalhão (Barra 12M)")
    assert classe.faltam == ("bitola do aço 12,5 mm",)


@pytest.mark.parametrize("item, fonte", [
    # as três da revisão do PR: medida em metros é da telha, não da borracha;
    # largura escrita como largura não é espessura
    ("BORRACHA BRANCA 4,00 X 2,00", "BORRACHA BRANCA 40 X 20 MM"),
    ("TELHA CERAMICA COMPRIMENTO 40 CM LARGURA 15 CM", "TELHA CERAMICA 40 X 15 CM"),
    ("TELHA CERAMICA COM 40 CM DE COMPRIMENTO E 15 CM DE LARGURA",
     "TELHA CERAMICA 40 X 15 CM")])
def test_a_medida_nova_nao_inventa_exigencia(item, fonte):
    assert atributos.conflito(item, fonte, unidade_item="UNIDADE",
                              unidade_fonte="UNIDADE") is None


def test_arame_nao_recozido_nao_prova_o_cozido():
    _, conflito = _decisao("ARAME COZIDO", "ARAME DE ACO NAO RECOZIDO", "QUILOGRAMA")
    assert conflito is not None and conflito.tipo == atributos.AUSENTE


def test_bucha_de_nylon_segue_pelo_tamanho():
    assert equivalencia.atributos("BUCHA DE NYLON SEM ABA S5")["tamanho"] == {"S5"}
    assert "tamanho" not in equivalencia.atributos("JOELHO COM BUCHA DE LATÃO 20 MM S 1/2\"")
