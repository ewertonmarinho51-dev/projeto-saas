"""
Barreira genérica de especificação: tipo, medida, número, contagem e embalagem.

Casos REAIS da cotação de 210 itens (19/12/2026): os falsos estavam na cesta
gravada em produção; os válidos também, e têm de continuar lá.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import atributos
from src.precos.modelo import Fonte, Referencia

CONTRADIZ, AUSENTE = atributos.CONTRADIZ, atributos.AUSENTE
COLCHETE = "COLCHETE BAILARINA N° {} ESPECIFICAÇÃO: Em chapa metálica latonada"
PASTA_L = "PASTA EM L ESPECIFICAÇÃO: transparente, formato A4 ou ofício"
CAT_100 = "PASTA CATÁLOGO 100 ENVS ESPECIFICAÇÃO: formato A4 ou ofício"
QUADRO = "QUADRO BRANCO MAGNÉTICO MOLDURA ALUMÍNIO 120 X 90CM ESPECIFICAÇÃO:"
BLOCO = "BLOCO AUTOADESIVO 76X76 ESPECIFICAÇÃO: Bloco de notas autoadesivas"
POUCH = "POUCH PLÁSTICO PARA PLASTIFICAÇÃO A3 - 303X426 0,05MM. ESPECIFICAÇÃO:"
BARBANTE = "BARBANTE CRU - 8 FIOS. ESPECIFICAÇÃO: Barbante cru, torcido em 8 fios."


@pytest.mark.parametrize("item, ref, tipo, atributo", [
    # produto
    ("TESOURA ESCOLAR ESPECIFICAÇÃO: em lâmina de aço inox, com cabo plástico",
     "Conexão Hidráulica material: pvc - cloreto de polivinila, tipo: tê 90°",
     AUSENTE, "produto"),
    ("FITA ZEBRADA. ESPECIFICAÇÃO: na cor laranja 70mm x 200m",
     "TUBO PARA COLETA DE AMOSTRA BIOLÓGICA, MATERIAL PLÁSTICO, VOLUME 1 ML",
     AUSENTE, "produto"),
    ("PINCEL ATOMICO - CORES CX 12X1 ESPECIFICAÇÃO:",
     "TINTA PARA PINCEL ATÔMICO CORES VARIADAS – 12X1", CONTRADIZ, "produto"),
    ("PASTA CATÁLOGO TIPO YES. ESPECIFICAÇÃO: Com 50 folhas",
     "PLASTICO PARA PASTA CATALOGO TAMANHO A4, COM 4 FUROS", CONTRADIZ, "produto"),
    # tipo e uso
    ("BORRACHA PONTEIRA (UND)",
     "BORRACHA AMORTECEDOR, REFERÊNCIA FABRICANTE CXC04130, APLICAÇÃO GM/SPIN LT",
     CONTRADIZ, "uso"),
    ("DIVISÓRIA PARA FICHÁRIO",
     "Divisória material: chapa dura fibra madeira prensada", AUSENTE, "tipo"),
    ("TELA DE NYLON FINA ESPECIFICAÇÃO:",
     "Tela material: polietileno, largura: 3, aplicação: sombreamento", AUSENTE, "tipo"),
    (PASTA_L, "PASTA CATALOGO na cor preta, com 50 envelopes", CONTRADIZ, "tipo"),
    ("PASTA ENVELOPE COM BOTÃO. ESPECIFICAÇÃO: Transparente",
     "PASTA SANFONADA A4 COM 31 DIVISÓRIAS, FECHAMENTO COM BOTÃO", CONTRADIZ, "tipo"),
    ("COLA BRANCA (KG) ESPECIFICAÇÃO:",
     "COLA, COMPOSIÇÃO SILICONE, APLICAÇÃO PISTOLA QUENTE", CONTRADIZ, "tipo"),
    ("COLA ISOPOR 1KG ESPECIFICAÇÃO:", "BASTÃO DE COLA QUENTE GROSSA 1KG",
     CONTRADIZ, "tipo"),
    ("PILHA ALCALINA AA ESPECIFICAÇÃO: embalagem com 2 unidades",
     "PILHA RECARREGAVEL, TAMANHO PILHA PEQUENA, MODELO AA", CONTRADIZ, "tipo"),
    ("PILHA ALCALINA AAA ESPECIFICAÇÃO: embalagem com 2 unidades",
     "Pilha tamanho: pequena, modelo: aa, sistema eletroquímico: alcalina",
     CONTRADIZ, "modelo"),
    ("LIVRO ATA 50FLS ESPECIFICAÇÃO:", "Livro De Ponto, Quantidade Folhas:50",
     CONTRADIZ, "tipo"),
    ("LANTERNA DE MÃO PEQUENA - PILHA 3A ESPECIFICAÇÃO:",
     "Lanterna Capacete alimentação: pilha aaa", CONTRADIZ, "uso"),
    ("FITA ADESIVA 19X50 ESPECIFICAÇÃO: transparente, em filme plástico",
     "FITA ADESIVA CREPE HOSPITALAR 19X50", CONTRADIZ, "uso"),
    # medida
    ("ESTILETE LARGO 18MM. ESPECIFICAÇÃO: Retrátil",
     "Estilete com lâmina retrátil de 9 mm, corpo plástico", CONTRADIZ, "medida"),
    ("ESTILETE LARGO 18MM. ESPECIFICAÇÃO: Retrátil",
     "Estilete tipo: largo, material corpo: emborrachado", AUSENTE, "medida"),
    ("RÉGUA 50CM: ESPECIFICAÇÃO: em plástico resistente",
     "RÉGUA PLÁSTICA RESISTENTE, COMPRIMENTO DE 30 CM", CONTRADIZ, "medida"),
    ("ENVELOPE SACO KRAFT 260X360 ESPECIFICAÇÃO: gramatura compatível",
     "ENVELOPE SACO TAMANHO MÉDIO MEDINDO APROXIMADAMENTE 24X34CM", CONTRADIZ, "medida"),
    (QUADRO, "Quadro Branco material: mdf, comprimento: 150, largura: 120",
     CONTRADIZ, "medida"),
    # o mesmo 76 não serve aos dois lados
    (BLOCO, "BLOCO DE NOTAS AUTOADESIVAS, 76 MM X 102 MM, adesivo no lado de 76 mm",
     CONTRADIZ, "medida"),
    (BLOCO, "Bloco Recado autoadesivo, largura: 76, comprimento: 102",
     CONTRADIZ, "medida"),
    # com a unidade escrita, o campo não pode contar duas vezes
    (BLOCO, "Bloco autoadesivo, largura: 76 mm, comprimento: 102 mm",
     CONTRADIZ, "medida"),
    (BLOCO, "Bloco autoadesivo, largura: 76 mm, comprimento: 102 mm. Largura: 76 mm",
     CONTRADIZ, "medida"),
    (POUCH, "PLASTICO PARA PLASTIFICACAO; TAMANHO A3 (303X426MM); 125 MICRAS",
     CONTRADIZ, "espessura"),
    # número
    (COLCHETE.format(6), "COLCHETE METÁLICO N° 07, TIPO BAILARINA. CAIXA COM 72",
     CONTRADIZ, "numeração"),
    ("LAPIS PRETO Nº 02 ESPECIFICAÇÃO:", "LÁPIS PRETO 4B CAIXA COM 12 LÁPIS",
     AUSENTE, "numeração"),
    # contagem
    (CAT_100, "PASTA CATÁLODO COM 50 AENVELOPES Pasta catálogo c/ 50 envelopes",
     CONTRADIZ, "envelopes"),
    ("PASTA SANFONADA 12 DIV. ESPECIFICAÇÃO: formato A4",
     "PASTA SANFONADA A4 COM 31 DIVISÓRIAS", CONTRADIZ, "divisórias"),
    ("CADERNO CAPA DURA C/ 12 MAT. ESPECIFICAÇÃO:",
     "Caderno capa dura 10 mat 140fls", CONTRADIZ, "matérias"),
    (BARBANTE, "BARBANTE, 100% algodão cru, 6 fios. Rolo de 1Kg", CONTRADIZ, "fios"),
    ("PAPEL CONTACT CORES DIVERSAS - ROLO COM 25MT ESPECIFICAÇÃO:",
     "Papel contact, cores diversas. Rolo com 10m.", CONTRADIZ, "comprimento do rolo"),
])
def test_falso_real_e_barrado(item, ref, tipo, atributo):
    achado = atributos.conflito(item, ref)
    assert achado is not None and (achado.tipo, achado.atributo) == (tipo, atributo), achado


@pytest.mark.parametrize("item, ref", [
    (COLCHETE.format(10), "COLCHETE METÁLICO N° 10, TIPO BAILARINA. CAIXA COM 72"),
    ("ESTILETE LARGO 18MM. ESPECIFICAÇÃO: Retrátil",
     "Estilete tipo: lâmina retrátil, espessura: 18, comprimento: 100"),
    ("RÉGUA 30CM: ESPECIFICAÇÃO: em plástico",
     "Régua Comum material: plástico reciclado, comprimento: 30"),
    ("FITA MÉTRICA - 150CM ESPECIFICAÇÃO: EM POLIESTER",
     "Fita Métrica Costura comprimento: 150, cor: amarela"),
    ("ENVELOPE BRANCO 260MMX360MM ESPECIFICAÇÃO:",
     "Envelope, Material:Reciclado, Tamanho (C X L):260 X 360 MM, Cor:Branco"),
    ("ENVELOPE BRANCO 260MMX360MM ESPECIFICAÇÃO:", "ENVELOPE SACO BRANCO 26X36CM"),
    (QUADRO, "Quadro Branco material: fórmica branca, largura: 90, comprimento: 120"),
    (BLOCO, "BLOCO DE NOTAS ADESIVAS REPOSICIONÁVEIS, tamanho minimo 76 76 mm"),
    (BLOCO, "Bloco autoadesivo, largura: 76 mm, comprimento: 76 mm"),
    ("ALMOFADA PARA CARIMBO 12 x 9cm ESPECIFICAÇÃO: medindo aproximadamente 12 x 9",
     "Almofada Carimbo tamanho: nº 3, comprimento: 12, largura: 8"),
    ("ESPIRAL PARA ENCADERNAÇÃO 12MM ESPECIFICAÇÃO: plástico, pacote padrão",
     "Lote 14 - ESPIRAL PLASTICO PARA ENCADERNACAO 12MM - PACOTE COM 50 UNID"),
    ("ESPIRAL PARA ENCADERNAÇÃO 12MM ESPECIFICAÇÃO: plástico, pacote padrão",
     "ESPIRAL P ENCADERNACAO 12MM"),
    ("REFIL PARA ESTILETE 18MM ESPECIFICAÇÃO: lâmina segmentada",
     "LAMINA PARA ESTILETE - 18MM. Especificação: LAMINA PARA ESTILETE - 18MM"),
    (POUCH, "PLASTICO PARA PLASTIFICACAO A3 303X426 espessura 0,05 mm"),
    ("LIVRO PROTOCOLO 100 FLS ESPECIFICAÇÃO: Capa dura",
     "Livro Protocolo material: papel off-set, quantidade folhas: 104"),
    ("PERFURADOR DE PAPEL 2 FUROS P/100 FOLHAS ESPECIFICAÇÃO: FERRO FUNDIDO",
     "Perfurador Papel, Tipo:Grande, Capacidade Perfuração:100"),
    ("EXTRATOR DE GRAMPO ALAVANCA ESPECIFICAÇÃO: Em aço inox",
     "EXTRATOR GRAMPO, MATERIAL AÇO, TIPO ESPÁTULA"),
    ("LAPIS PRETO Nº 02 ESPECIFICAÇÃO:", "Lápis Preto, Material Corpo:Madeira, "
     "Dureza Carga:Hb, Formato Corpo:Sextavado"),
    ("CONTRACAPA PARA ENCADERNAÇÃO ESPECIFICAÇÃO: formato A4",
     "Capa Encadernação material: pvc, tipo: a4 Contra capa para encadernação"),
    # "fios 100% de algodão" não é contagem de fios
    (BARBANTE, "BARBANTE N 8 CRU: barbante n8, oito fios 100% de algodao cru"),
    (BARBANTE, "BARBANTE DE ALGODÃO Nº 8 CRU; QUANTIDADE DE FIOS: Nº 8; 1 KG"),
    ("TINTA REABASTECEDOR P/ PINCEL P/ QUADRO BRANCO 500ml ESPECIFICAÇÃO:",
     "Tinta para pincel para quadro branco (cores variadas) 500ml."),
])
def test_valido_real_continua(item, ref):
    assert atributos.conflito(item, ref) is None


@pytest.mark.parametrize("un_item, un_fonte, item, ref, convertida, tipo", [
    ("RESMA", "CX", "PAPEL OFÍCIO 2. ESPECIFICAÇÃO: 216 x 330 mm",
     "PAPEL OFÍCIO 2 216 X 330 MM CAIXA COM 10 RESMAS", False, CONTRADIZ),
    ("RESMA", "CX", "PAPEL OFÍCIO 2. ESPECIFICAÇÃO: 216 x 330 mm",
     "PAPEL OFÍCIO 2 216 X 330 MM", False, AUSENTE),
    ("RESMA", "CX", "PAPEL OFÍCIO 2. ESPECIFICAÇÃO: 216 x 330 mm",
     "PAPEL OFÍCIO 2 216 X 330 MM CAIXA COM 10 RESMAS", True, None),
    ("RESMA", "RESMA", "PAPEL OFÍCIO 2. ESPECIFICAÇÃO: 216 x 330 mm",
     "PAPEL OFÍCIO 2 216 X 330 MM", False, None),
    ("UNIDADE", "UN", "PASTA AZ LOMBO FINO. ESPECIFICAÇÃO: em cartão",
     "PASTA AZ LOMBO FINO (CX / 20 UN)", False, AUSENTE),
    ("UNIDADE", "UN", "PASTA AZ LOMBO FINO. ESPECIFICAÇÃO: em cartão",
     "PASTA AZ LOMBO FINO", False, None),
    ("UNIDADE", "PCT", BLOCO, "Bloco de notas autoadesivo 76x76mm", False, AUSENTE),
    ("PACOTE", "PCT", BLOCO, "Bloco de notas autoadesivo 76x76mm", False, None),
])
def test_embalagem(un_item, un_fonte, item, ref, convertida, tipo):
    achado = atributos.conflito(item, ref, unidade_item=un_item, unidade_fonte=un_fonte,
                                convertida=convertida)
    assert (achado and achado.tipo) == tipo, achado


def _ref(i, descricao, valor, unidade="UN"):
    return Referencia(
        fonte=Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial"),
        id_externo=str(i), bruto={}, descricao_original=descricao,
        unidade_original=unidade, unidade_normalizada="UNIDADE",
        valor_unitario_original=Decimal(valor), valor_unitario_normalizado=Decimal(valor))


def test_a_barreira_recebe_as_unidades_da_referencia():
    """`conflito_da_referencia` é o que a cesta chama: sem as unidades, a
    caixa com 20 voltaria a valer por uma pasta."""
    item = "PASTA AZ LOMBO FINO. ESPECIFICAÇÃO: em cartão"
    assert atributos.conflito_da_referencia(
        item, _ref(1, "PASTA AZ LOMBO FINO (CX / 20 UN)", "487.50")).atributo == "embalagem"
    assert atributos.conflito_da_referencia(
        item, _ref(2, "PASTA AZ LOMBO FINO", "14.90")) is None


def test_preco_ja_convertido_pela_capacidade_informada_nao_e_barrado():
    """A fonte provou a capacidade e o preço da caixa já foi dividido."""
    ref = _ref(3, "PAPEL OFÍCIO 2 216 X 330 MM CAIXA COM 10 RESMAS", "340.00", "CX")
    ref.unidade_normalizada = "RESMA"
    item = "PAPEL OFÍCIO 2. ESPECIFICAÇÃO: 216 x 330 mm"
    assert atributos.conflito_da_referencia(item, ref).atributo == "embalagem"
    ref.valor_unitario_normalizado = Decimal("34.00")
    assert atributos.conflito_da_referencia(item, ref) is None
