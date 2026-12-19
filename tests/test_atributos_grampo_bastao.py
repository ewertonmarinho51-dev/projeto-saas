"""
Barreira por atributo — grampo (bitola) e bastão de cola quente.

Cotação de 210 itens em produção (19/12/2026, cópia de teste 2d43b1ee):

* grampo 23/8, 23/13 e 24/10 saíram a R$ 3,80 com referências de grampo
  26/6 SELECIONADAS — a bitola é o que faz o grampo servir no grampeador;
* bastão de cola quente fina (R$ 0,87 no processo) saiu a R$ 25,55 com
  pacotes de 1 kg / 500 g cotados por "unidade" e um "Bastão, Material:
  Madeira" na cesta.

As descrições abaixo são as das referências reais daquela cotação.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import atributos, estatistica
from src.precos.modelo import Fonte, NaturezaValor, Referencia, StatusReferencia

GRAMPO_23_13 = "GRAMPO 23/13 ESPECIFICAÇÃO: galvanizado, caixa padrão de mercado."
GRAMPO_24_10 = "GRAMPO PARA GRAMPEADOR 24/10 CX COM 5000 ESPECIFICAÇÃO:"
GRAMPO_106_6 = "GRAMPO PARA GRAMPEADOR 106/6 CX C/ 3500 ESPECIFICAÇÃO:"
GRAMPO_TRILHO = ("GRAMPO TRILHO PLÁSTICO ESPECIFICAÇÃO: estendido para documentos "
                 "perfurados, pacote padrão de mercado.")
BASTAO_FINA = "BASTÃO DE COLA QUENTE FINA ESPECIFICAÇÃO:"
BASTAO_GROSSA = "BASTÃO DE COLA QUENTE GROSSA ESPECIFICAÇÃO:"

REF_26_6 = "Grampo galvanizado para grampeador, padrão 26/6, caixa com 5.000 unidades"
REF_KG = "BASTÃO DE COLA QUENTE FINO BASTÃO DE COLA QUENTE FINA 1 KG - 7,5 MM X 30 CM"
REF_MADEIRA = "Bastão Bastão, Material:Madeira, Tamanho:Oficial "


@pytest.mark.parametrize("item, ref, atributo", [
    (GRAMPO_23_13, REF_26_6, "bitola"),
    ("GRAMPO 23/8 ESPECIFICAÇÃO: galvanizado, caixa padrão de mercado.",
     "Grampo galvanizado 26/6, caixa com 5.000 unidades, compatível com "
     "grampeadores padrão 26/6.", "bitola"),
    (GRAMPO_24_10, "GRAMPO 26/6 P/ GRAMPEADOR C/ 5000: GRAMPO 26/6 P/ "
                   "GRAMPEADOR C/ 5000", "bitola"),
    (GRAMPO_24_10, "Grampo Grampeador Grampo Grampeador, Material:Metal, "
                   "Tamanho:24/6 Grampo para Grampeador 24/6 - 26/6: Caixa c/ "
                   "5000 Unidades", "bitola"),
    (GRAMPO_24_10, "GRAMPO GRAMPEADOR, MATERIAL METAL, TRATAMENTO SUPERFICIAL "
                   "GALVANIZADO,COBREADO, TAMANHO: 26,6, USO: GRAMPEADOR", "bitola"),
    (GRAMPO_106_6, "GRAMPO PARA GRAMPEADOR 106/8 - CAIXA COM 3500 UNIDADES",
     "bitola"),
    ("GRAMPO 9/14", "Grampo material: aço, aplicação: madeiras, tamanho: 106/6 ",
     "bitola"),
    (BASTAO_FINA, REF_KG, "embalagem"),
    (BASTAO_FINA, "BASTÃO DE COLA QUENTE FINA (MÍNIMO 7MM X 300MM) 500G - "
                  "bastão de cola quente fina", "embalagem"),
    (BASTAO_FINA, "Bastão de cola quente fina; bastão de cola quente fina "
                  "grande de 30cm x 7mm de diâmetro - embalagem plástica "
                  "contendo 1kg", "embalagem"),
    (BASTAO_FINA, REF_MADEIRA, "produto"),
    (BASTAO_GROSSA, "Bastão material: plástico, tamanho: oficial BASTÃO COLA "
                    "QUENTE FINO", "espessura"),
])
def test_outro_grampo_ou_outro_bastao_e_contradicao(item, ref, atributo):
    achado = atributos.conflito(item, ref)
    assert achado is not None
    assert (achado.tipo, achado.atributo) == (atributos.CONTRADIZ, atributo)
    assert "[barreira por atributo]" in atributos.motivo(achado)


@pytest.mark.parametrize("item, ref", [
    (GRAMPO_23_13, "GRAMPO GRAMPEADOR, MATERIAL METAL, TRATAMENTO SUPERFICIAL "
                   "GALVANIZADO, TAMANHO23/13"),
    (GRAMPO_106_6, "GRAMPO PARA GRAMPEADOR DE TAPECEIRO, 106/06, GALVANIZADO, "
                   "CAIXA COM 3500 UNIDADES"),
    (GRAMPO_106_6, "Grampo Grampeador material: metal, tamanho: 106/6, "
                   "tratamento superficial: anodizado "),
    ("GRAMPO 26/6 CX 5000", "GRAMPO GRAMPEADOR, TAMANHO: 26,6, USO: GRAMPEADOR"),
    # o item que não diz a bitola não rejeita grampo nenhum por bitola
    (GRAMPO_TRILHO, "Grampo Trilho Encadernador material: plástico, "
                    "comprimento: 300, tipo: garra, cor: branca "),
    ("GRAMPO PARA GRAMPEADOR CX 5000", REF_26_6),
    # data na descrição não é bitola
    (GRAMPO_24_10, "Grampo 24/10 cx 5000, ata de 15/12/2026"),
    (BASTAO_FINA, "BASTÃO DE COLA QUENTE FINA. Especificação : Bastão de cola "
                  "quente de silicone fino. Diâmetro:7,5mm; comprimento: 30cm."),
    (BASTAO_FINA, "BASTÃO COLA QUENTE FINA. Especificação: BASTÃO COLA QUENTE "
                  "FINA = DIÂMETRO: 5/16 FINO- COMPRIMENTO: 30 CM."),
    # o peso de UM bastão não é pacote
    (BASTAO_GROSSA, "BASTÃO DE COLA QUENTE (GROSSA): Cola em bastão para "
                    "pistola de cola quente contendo até 10 g. 1a qualidade."),
    # o item comprado por pacote aceita o pacote
    ("BASTÃO DE COLA QUENTE FINA PACOTE 1KG", REF_KG),
    ("BASTÃO DE COLA QUENTE FINA - PACOTE", REF_KG),
    # cola sem bastão no item: a regra do bastão não se aplica
    ("COLA ISOPOR 1KG ESPECIFICAÇÃO:", "BASTÃO DE COLA QUENTE GROSSA 1KG"),
])
def test_mesmo_produto_passa(item, ref):
    assert atributos.conflito(item, ref) is None


def test_grampo_sem_bitola_na_fonte_vai_para_revisao():
    achado = atributos.conflito(GRAMPO_23_13, "Grampo galvanizado caixa 5000")
    assert (achado.tipo, achado.atributo) == (atributos.AUSENTE, "bitola")
    assert "23/13" in achado.motivo


FONTE = Fonte(id="pncp", nome="PNCP", tipo="sistema_oficial")


def test_data_que_repete_a_bitola_do_item_nao_e_bitola():
    """"ata de 24/10/2026" não informa bitola nenhuma: vai para revisão."""
    achado = atributos.conflito(GRAMPO_24_10,
                                "Grampo galvanizado cx 5000, ata de 24/10/2026")
    assert (achado.tipo, achado.atributo) == (atributos.AUSENTE, "bitola")


def _ref(valor: str, descricao: str, n: int) -> Referencia:
    return Referencia(
        fonte=FONTE, id_externo=f"r{n}", bruto={"n": n},
        descricao_original=descricao, unidade_original="CX",
        quantidade_original=Decimal("1"),
        valor_unitario_original=Decimal(valor),
        natureza_valor=NaturezaValor.PRATICADO)


def test_barreira_tira_da_cesta_e_grava_o_motivo():
    """O caminho da cesta: a 26/6 sai rejeitada, com a bitola no motivo."""
    certa = _ref("36.00", "Grampo galvanizado 23/13, caixa com 5.000", 1)
    errada = _ref("3.90", REF_26_6, 2)
    cesta = estatistica.Cesta()
    seguem = estatistica._barreira_de_atributos(  # noqa: SLF001
        [(certa, None), (errada, None)], cesta, GRAMPO_23_13)
    assert [r for r, _ in seguem] == [certa]
    assert errada.status == StatusReferencia.REJEITADA
    assert any("bitola" in m and "26/6" in m for m in errada.motivos)
    assert cesta.retidas == [errada]
