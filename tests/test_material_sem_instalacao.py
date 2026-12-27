"""Material não se compara com material instalado, nem módulo com a peça
montada (27/12/2026). Textos reais das cestas de produção."""

import pytest

from src.precos import equivalencia as eqv
from src.precos import requisitos


def _classe(item, fonte):
    achada = eqv.classificar(item, fonte, convertida=True)
    return achada.classe if achada else None


JOELHO = "JOELHO PVC SOLDÁVEL, PB, 45 GRAUS, DN 40 MM, PARA ESGOTO PREDIAL"
SINAPI = "JOELHO 45 GRAUS, PVC, SERIE NORMAL, ESGOTO PREDIAL, DN 40 MM, JUNTA SOLDÁVEL"
QUADRO = ("QUADRO DE DISTRIBUIÇÃO COM BARRAMENTO TRIFÁSICO, DE EMBUTIR, EM CHAPA DE ACO "
          "GALVANIZADO, PARA 24 DISJUNTORES DIN, 100 A")
MODULO = "INTERRUPTOR SIMPLES 10A, 250V (APENAS MODULO)"
PORTA = "PORTA DE VIDRO TEMPERADO COM 10MM, COLORAÇÃO: INCOLOR, INSTALADA NO LOCAL"


@pytest.mark.parametrize("item, fonte", [
    (JOELHO, SINAPI + ", FORNECIDO E INSTALADO EM RAMAL DE DESCARGA"),
    (JOELHO, SINAPI + ", FORNECIMENTO E INSTALADO EM RAMAL DE DESCARGA"),
    (JOELHO, SINAPI + ". AF_08/2022"),
    (JOELHO, SINAPI + ", INSTALADO EM PRUMADA DE ÁGUA"),
    (QUADRO, QUADRO + " - FORNECIMENTO E INSTALACAO"),
    (QUADRO, QUADRO + " INCLUSIVE FORNECIMENTO, INSTALAÇÃO"),
    ("FORRO DE PVC LISO, BRANCO, RÉGUA DE 20CM (SEM COLOCAÇÃO)",
     "INSTALAÇÃO DE FORRO DE PVC LISO, BRANCO, RÉGUA DE 20CM"),
    (QUADRO, "MÃO DE OBRA - " + QUADRO),
    # sem atributo quantificável: o veto não depende dele
    ("VASO SANITÁRIO DE LOUÇA BRANCA", "VASO SANITARIO DE LOUCA BRANCA, FORNECIMENTO E INSTALACAO"),
    ("HASTE DE ATERRAMENTO", "HASTE DE ATERRAMENTO, INCLUSIVE MÃO DE OBRA"),
])
def test_preco_com_instalacao_nao_entra_em_item_de_material(item, fonte):
    assert _classe(item, fonte) == eqv.INCOMPATIVEL


def test_mesmo_codigo_nao_contorna_a_instalacao():
    achada = eqv.classificar(JOELHO, SINAPI + " FORNECIDO E INSTALADO", mesmo_codigo=True)
    assert achada.classe == eqv.INCOMPATIVEL
    assert "inclui instalação" in achada.explicacao


@pytest.mark.parametrize("trecho", [
    "APLICAÇÃO: INSTALAÇÃO ELÉTRICA", "DE FÁCIL INSTALAÇÃO", "PRONTO PARA INSTALAÇÃO",
    "INSTALAÇÃO: FIXA", "PARA SER INSTALADO EM PAREDE", "PARA MONTAGEM EM TRILHO DIN",
    "INSTALACAO PREDIAL AGUA FRIA", "FORNECIMENTO SEM INSTALAÇÃO",
    "NÃO INCLUI MÃO DE OBRA", "NÃO INCLUI A INSTALAÇÃO", "SEM INSTALAÇÃO E MÃO DE OBRA",
    "EXCLUSIVE FORNECIMENTO E INSTALAÇÃO", "INSTALAÇÃO NÃO INCLUSA",
    "PARA ARGAMASSAS DE ASSENTAMENTO", "FORNECIMENTO: INSTALAÇÕES ELÉTRICAS",
])
def test_uso_do_produto_nao_e_instalacao_contratada(trecho):
    assert not requisitos._instalacao(  # noqa: SLF001
        requisitos._norm(JOELHO), requisitos._norm(f"JOELHO PVC, {trecho}"))  # noqa: SLF001


def test_item_instalado_aceita_fonte_instalada_e_revisa_a_que_se_cala():
    fonte = "PORTA DE VIDRO TEMPERADO INCOLOR 10MM"
    assert eqv.elegivel_automatica(_classe(PORTA, fonte + ", FORNECIMENTO E INSTALAÇÃO"))
    assert _classe(PORTA, fonte) == eqv.SIMILAR


def test_potencia_instalada_nao_pede_instalacao():
    achada = _classe("BOMBA CENTRÍFUGA 3 HP, POTÊNCIA INSTALADA 3 HP", "BOMBA CENTRÍFUGA 3 HP")
    assert eqv.elegivel_automatica(achada)


def test_item_sem_instalacao_continua_so_material():
    assert _classe(JOELHO + ", NÃO INCLUI INSTALAÇÃO", SINAPI + " FORNECIDO E INSTALADO") == eqv.INCOMPATIVEL


def test_pedido_de_obra_nao_e_material():
    assert not requisitos._instalacao("EXECUCAO DE FORRO DE PVC", "FORRO DE PVC AF_08/2022")  # noqa: SLF001


@pytest.mark.parametrize("fonte", [
    "INTERRUPTOR SIMPLES + 1 TOMADA 4X2 10A 250V-INTERRUPTOR SIMPLES + 1 TOMADA 4X2 10A 250V",
    "INTERRUPTOR SIMPLES + TOMADA 10A 250V",
    "CAIXA DE SOBREPOR 1 INTERRUPTOR SIMPLES 10A 250V BRANCA -COMPOSIÇÃO DO CONJUNTO: CAIXA DE "
    "SOBREPOR 1 POSTO LIZFLEX + MÓDULO INTERRUPTOR SIMPLES 10A",
    "INTERRUPTOR SIMPLES 10A 250V 4X2.",
    "ESPELHO COM 1 INTERRUPTOR SIMPLES 10A 250V",
    "INTERRUPTOR SIMPLES 1 MODULO 10A 250V INCLUINDO SUPORTE E PLACA",
    "CONJUNTO PARA CONDULETE COM UM (1) INTERRUPTOR SIMPLES 10A 250V",
])
def test_peca_montada_nao_e_o_modulo(fonte):
    assert _classe(MODULO, fonte) == eqv.INCOMPATIVEL


@pytest.mark.parametrize("fonte", [
    "MÓDULO INTERRUPTOR SIMPLES 10A 250V",
    "MÓDULO DE INTERRUPTOR SIMPLES 10A 250V PARA CAIXA 4X2, SEM PLACA E SUPORTE",
    "MÓDULO 1 INTERRUPTOR SIMPLES 10A - 250V, SEM PLACA, COR BRANCA.",
    "MÓDULO INTERRUPTOR SIMPLES 10A 250V, EXCLUSIVE PLACA E SUPORTE",
])
def test_modulo_continua_elegivel(fonte):
    assert eqv.elegivel_automatica(_classe(MODULO, fonte))


def test_fonte_que_nao_diz_a_montagem_vai_para_revisao_no_item_de_modulo():
    assert _classe(MODULO, "INTERRUPTOR SIMPLES 10A 250V") == eqv.SIMILAR
    # no conjunto montado a omissão continua sem pesar
    conjunto = 'INTERRUPTOR SIMPLES 10A, 250V, CONJUNTO MONTADO PARA EMBUTIR'
    assert eqv.elegivel_automatica(_classe(conjunto, "INTERRUPTOR SIMPLES 10A 250V"))
