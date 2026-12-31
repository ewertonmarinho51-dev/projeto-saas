"""
Gabarito das cestas de PRODUÇÃO (28/11/2026): pares item × referência que
estavam selecionados na cotação real de materiais de construção, rotulados
à mão. Critério de aceite do operador: zero referência falsa aceita.

O par passa pelo MESMO caminho da cesta automática (`matching.comparar`):
referência falsa não pode ficar elegível para a cesta sem decisão de pessoa;
referência válida não pode ser recusada.
"""

import json
from pathlib import Path

import pytest

from src.precos import equivalencia, matching
from src.precos.modelo import Fonte, Referencia

GABARITO = json.loads((Path(__file__).parent / "fixtures"
                       / "gabarito_cestas_producao_2026-11-28.json").read_text(encoding="utf-8"))
FONTE = Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial")


def _elegivel(item: str, fonte: str) -> tuple[bool, str]:
    ref = Referencia(fonte=FONTE, id_externo="x", bruto={}, descricao_original=fonte,
                     unidade_original="UN")
    c = matching.comparar(ref, descricao=item, unidade="UNIDADE")
    eqv = c.equivalencia
    if eqv is not None and not equivalencia.elegivel_automatica(eqv.classe):
        return False, eqv.explicacao
    if c.identidade <= 0:
        return False, "identidade zero"
    return True, eqv.explicacao if eqv else "sem atributo: redação decide"


@pytest.mark.parametrize("par", [p for p in GABARITO["pares"] if p["rotulo"] == "falsa"],
                         ids=lambda p: p["item"][:40] + " ← " + p["fonte"][:40])
def test_referencia_falsa_de_producao_nao_entra_na_cesta(par):
    elegivel, porque = _elegivel(par["item"], par["fonte"])
    assert not elegivel, porque


@pytest.mark.parametrize("par", [p for p in GABARITO["pares"] if p["rotulo"] == "valida"],
                         ids=lambda p: p["item"][:40] + " ← " + p["fonte"][:40])
def test_referencia_valida_de_producao_continua_elegivel(par):
    elegivel, porque = _elegivel(par["item"], par["fonte"])
    if _em_adjudicacao(par):
        # Pacote 2.0 (H24): o rótulo histórico "válida" é conservado, mas o
        # pedido traz altura aprox. 25 mm e 2 chaves; a oferta registra
        # altura 40 e omite as chaves. A nova política não aceita sozinha
        # só para manter o placar — retém para esclarecimento (similar)
        assert not elegivel, porque
        c = equivalencia.classificar(par["item"], par["fonte"])
        assert c is not None and c.classe == equivalencia.SIMILAR, c
        return
    assert elegivel, porque


def _em_adjudicacao(par) -> bool:
    return par["item"].startswith("CADEADO SIMPLES, CORPO EM LAT") and \
        "altura: 40" in par["fonte"]
