"""Seleção oficial sobre referências reais do modelo, sem rede."""
import unittest
from datetime import date
from decimal import Decimal

from src.precos import estatistica, sombra
from src.precos.matching import Comparabilidade
from src.precos.modelo import Fonte, NaturezaValor, Referencia

FONTE = Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial")


def _ref(i, preco, orgao):
    return Referencia(fonte=FONTE, id_externo=f"r{i}", bruto={"orgao_cnpj": orgao},
                      descricao_original="PAPEL A4", unidade_original="UN",
                      valor_unitario_original=Decimal(preco),
                      valor_unitario_normalizado=Decimal(preco),
                      natureza_valor=NaturezaValor.PRATICADO, data_compra=date(2026, 1, i + 1))


class TestOficial(unittest.TestCase):
    def montar(self, refs, humanas=0):
        return estatistica.selecionar_cesta(
            [(r, Comparabilidade(Decimal("1"))) for r in refs],
            teto=5 - humanas, motor_v2=True)

    def test_mesma_selecao_tecnica_do_v2(self):
        refs = [_ref(i, "10", f"O{i % 3}") for i in range(9)]
        ids = sombra.diagnosticar(refs)["selecao"]["ids"]
        cesta = self.montar(refs)
        self.assertEqual(sorted(map(sombra.chave_canonica, cesta.selecionadas)), ids)
        self.assertEqual(len(cesta.excedentes), 4)
        self.assertNotEqual(cesta.selecionadas, refs[:5])

    def test_minimo_e_humanas(self):
        for n, humanas, esperado in [(0, 0, 0), (2, 0, 2), (2, 1, 2),
                                     (1, 2, 1), (6, 4, 1), (6, 5, 0)]:
            refs = [_ref(i, "10", str(i)) for i in range(n)]
            cesta = self.montar(refs, humanas)
            self.assertEqual(len(cesta.selecionadas), esperado)
            self.assertEqual(len(cesta.excedentes), n - esperado)

    def test_amostra_unitaria_fica_em_revisao(self):
        cesta = self.montar([_ref(0, "10", "A")])
        self.assertFalse(estatistica.aplicar_barreira_cv(cesta).aprovada)
        self.assertEqual(len(cesta.em_revisao_cv), 1)
        self.assertFalse(cesta.selecionadas)

    def test_cv_exato_e_conflito(self):
        refs = [_ref(i, p, str(i)) for i, p in enumerate(["75", "100", "125", "100"])]
        refs[-1].identidade = {"conflito": True}
        cesta = self.montar(refs)
        self.assertIn(refs[-1], cesta.descartadas)
        self.assertEqual(len(cesta.selecionadas), 3)
        self.assertFalse(estatistica.aplicar_barreira_cv(cesta).aprovada)
        self.assertFalse(cesta.selecionadas)
