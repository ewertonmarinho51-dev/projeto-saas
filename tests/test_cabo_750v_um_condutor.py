"""
Cabo de 750 V que não escreve "1 condutor" (cotação de 383 itens, 28/12/2026):
quatro referências de 16 mm², de R$ 13,67 a R$ 17,90, ficavam em revisão e o
item 65 saía sem preço. Descrições reais.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import equivalencia

CABO = ("CABO DE COBRE, FLEXÍVEL, CLASSE 4 OU 5, ISOLAÇÃO EM PVC/A, ANTICHAMA BWF-B, "
        "1 CONDUTOR, 450/750 V, SEÇÃO NOMINAL 16 MM2")
BASE = "CABO FLEXÍVEL DE COBRE 16 MM², ISOLAÇÃO DE PVC ANTICHAMA, 750 V"


def _classe(fonte, item=CABO):
    return equivalencia.classificar(item, fonte, unidade_item="METRO", unidade_fonte="METRO",
                                    semelhanca=Decimal("0.5"))


@pytest.mark.parametrize("fonte", [
    "CABO FLEXÍVEL DE COBRE SEÇÃO NOMINAL 16 MM², ISOLAÇÃO DE PVC ANTICHAMA CLASSE 70 °C, "
    "750 V, COR VERDE, NORMA: NBR NM 247.",
    "Cabo Elétrico Flexível, Tensão Isolamento:750 V, Material:Cobre Eletrolítico, "
    "Revestimento:Pvc - Cloreto De Polivinila, Temperatura:70 °C, Cor:Verde, Seção Nominal "
    "Condutor:16 MM2, Quantidade Fios:1 CABO ELÉTRICO FLEXÍVEL",
    "CABO FLEXÍVEL DE COBRE 16MM², classe de tensão 450/750V, flexibilidade classe 5. Isolação "
    "em PVC. Cor preta (indicada para condutores de fase).",
])
def test_cabo_de_750_v_sem_a_contagem_e_de_um_condutor(fonte):
    classe = _classe(fonte)
    assert classe.classe == equivalencia.EQUIVALENTE, classe.explicacao
    assert any("um condutor" in c for c in classe.conferidos)


@pytest.mark.parametrize("sinal", [
    "TIPO PP", "PARALELO", "BIPOLAR", "TRIPOLAR", "MULTIPOLAR", "TRIPLEX", "DUPLO", "3 VIAS", "DUAS VIAS",
    "2 VEIAS", "3 FASES", "CORDÃO", "TORCIDO", "TRANÇADO", "BLINDADO", "DE ALUMÍNIO",
    "TRÊS CONDUTORES", "DOIS FIOS", "FORMAÇÃO 3 X 16", "0,6/1 KV", "1000 V", "4 PARES",
])
def test_sinal_de_outro_cabo_continua_fora(sinal):
    classe = _classe(f"{BASE}, {sinal}")
    assert classe.classe in (equivalencia.SIMILAR, equivalencia.INCOMPATIVEL), classe.explicacao


@pytest.mark.parametrize("fonte", [
    "CABO FLEXÍVEL DE COBRE 16 MM², ISOLAÇÃO DE PVC ANTICHAMA",                # sem tensão
    "CABO FLEXÍVEL DE COBRE 16 MM², ISOLAÇÃO DE PVC, ROLO COM 750 M",         # metro, não volt
    "CABO FLEXÍVEL DE COBRE 25 MM², ISOLAÇÃO DE PVC ANTICHAMA, 750 V",        # outra seção
])
def test_sem_a_tensao_ou_com_outra_secao_nao_vale(fonte):
    assert _classe(fonte).classe in (equivalencia.SIMILAR, equivalencia.INCOMPATIVEL)
    assert not any("um condutor" in c for c in _classe(
        "CABO FLEXÍVEL DE COBRE 16 MM², PVC, ROLO COM 750 M").conferidos)


def test_item_de_dois_condutores_nao_aceita_o_cabo_calado():
    classe = _classe("CABO FLEXÍVEL PVC 750 V, 4,0 MM2",
                     item="CABO FLEXÍVEL PVC 750 V, 2 CONDUTORES DE 4,0 MM2")
    assert classe.classe == equivalencia.SIMILAR
    assert any("condutores 2" in f for f in classe.faltam)


@pytest.mark.parametrize("quantidade", ["750 M", "750 MT", "750MTS", "750 METROS", "750 UN",
                                        "750 KG", "750 MM", "1.750 V", "7500 V"])
def test_750_que_nao_e_a_tensao(quantidade):
    assert not equivalencia.tecnicos.um_condutor_implicito(f"CABO FLEXIVEL 16 MM2 {quantidade}")
    assert equivalencia.tecnicos.um_condutor_implicito("CABO FLEXIVEL 16 MM2 750 V")


def test_so_vale_para_cabo():
    assert not equivalencia.tecnicos.um_condutor_implicito("TOMADA 750 V")
