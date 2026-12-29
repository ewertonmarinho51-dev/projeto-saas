"""Escritas compostas da mesma unidade no PNCP (medido em 27/12/2026)."""

from datetime import date
from decimal import Decimal

import pytest

from src.precos import unidades


@pytest.mark.parametrize("escrita,canonica", [
    ("UNIDADE (UN)", "UNIDADE"), ("Unidade (UNID)", "UNIDADE"),
    ("UN (UN)", "UNIDADE"), ("PEÇA (PECA)", "UNIDADE"), ("PEÇA (PC)", "UNIDADE"),
    ("UNIDADES", "UNIDADE"), ("UNIDADE(S)", "UNIDADE"), ("UNI", "UNIDADE"),
    ("UN - UNIDADE", "UNIDADE"), ("UNIDADE   UND", "UNIDADE"),
    ("1 UN", "UNIDADE"), ("1,00 UNIDADE", "UNIDADE"), ("UNIDADE 0,00", "UNIDADE"),
    ("EMBALAGEM 1.0 UNIDADE", "UNIDADE"), ("AVULSO 1.0 UNIDADE", "UNIDADE"),
    ("KILO (KG)", "QUILOGRAMA"), ("QUILOGRAMA (KG)", "QUILOGRAMA"),
    ("METROS (MT)", "METRO"), ("METRO QUADRADO (M2)", "METRO QUADRADO"),
    ("M² ", "METRO QUADRADO"), ("SERVIÇO (SERV)", "SERVICO"),
    ("Frasco - Ampola", "FRASCO-AMPOLA"),
])
def test_escrita_composta_e_a_mesma_unidade(escrita, canonica):
    assert unidades.canonizar(escrita) == canonica


@pytest.mark.parametrize("escrita", [
    "UNIDADE (CX)", "CAIXA (UN)", "CAIXA 100,00 UN", "PACOTE 100 UN", "ROLO 100 M",
    "UNIDADE 1 KG", "CAIXA 1 KG", "EMBALAGEM 1,00 KG", "EMBALAGEM 10 UNIDADE",
    "10 UN", "11 UN", "1000 UNIDADE", "UNIDADE 100,00", "UNIDADE 10",
    "KIT (UN)", "METRO QUADRADO (M)", "S", "ADES", "U", "()", "-", "1", "0,00",
    "SEM UNIDADE DE FORNECIMENTO", "UNIDADE XYZ",
])
def test_contradicao_e_quantidade_seguem_desconhecidas(escrita):
    assert unidades.canonizar(escrita) is None


def test_preco_escrito_unidade_un_entra_na_serie():
    from src.precos.modelo import Referencia
    ref = Referencia(fonte="pncp", id_externo="x", bruto={}, descricao_original="JOELHO PVC",
                     unidade_original="UNIDADE (UN)",
                     valor_unitario_original=Decimal("3.99"),
                     data_resultado=date(2026, 11, 6))
    unidades.normalizar(ref, "UNIDADE")
    assert ref.valor_unitario_normalizado == Decimal("3.99")
    outra = Referencia(fonte="pncp", id_externo="y", bruto={}, descricao_original="JOELHO PVC",
                       unidade_original="CAIXA 100,00 UN",
                       valor_unitario_original=Decimal("399"),
                       data_resultado=date(2026, 11, 6))
    unidades.normalizar(outra, "UNIDADE")
    assert outra.valor_unitario_normalizado is None
