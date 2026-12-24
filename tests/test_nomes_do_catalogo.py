"""O grupo do catálogo pelo nome comum (flag `precos_grupo_por_nome`)."""

import pytest

from src import db, governanca
from src.precos import cotacoes, nomes_do_catalogo, prova
from src.precos.compras_gov import ComprasGovAdapter

PDMS = [{"codigo": codigo, "nome": nome}
        for regra in nomes_do_catalogo._REGRAS for codigo, nome in regra[3]]  # noqa: SLF001


def _nomes(item: str) -> list[str]:
    return [p["nome"] for p in nomes_do_catalogo.grupos(item, PDMS)]


@pytest.mark.parametrize("item, grupo", [
    ("PAPEL SULFITE A4", "PAPEL PARA IMPRESSÃO FORMATADO"),
    ("PAPEL A4 RECICLADO", "PAPEL PARA IMPRESSÃO FORMATADO"),
    ("PASTA SUSPENSA", "PASTA ARQUIVO"),
    ("PASTA AZ LOMBO FINO.", "PASTA ARQUIVO"),
    ("MARCADOR PARA QUADRO BRANCO.", "PINCEL QUADRO BRANCO / MAGNÉTICO"),
    ("MARCA TEXTO PONTA CHATA", "CANETA MARCA-TEXTO"),
    ("BATERIA ALCALINA 9V", "BATERIA NÃO RECARREGÁVEL"),
    ("PRENDEDOR TIPO BINDER", "PRENDEDOR PAPEL"),
    ("GRAMPO 23/8", "GRAMPO GRAMPEADOR"),
    ("BLOCO AUTOADESIVO 38X50", "PAPEL RECADO AUTO-ADESIVO"),
])
def test_nome_comum_leva_ao_grupo_oficial(item, grupo):
    assert _nomes(item)[0] == grupo


@pytest.mark.parametrize("item", [
    "PAPEL CARBONO A4", "PAPEL HIGIENICO", "PAPEL SULFITE EM ROLO PARA PLOTTER",
    "PASTA DE DENTE", "BATERIA AUTOMOTIVA 60AH", "BATERIA RECARREGAVEL 9V",
    "PISTOLA DE PINTURA", "GRAMPO DE CABELO", "FITA CIRURGICA ADESIVA",
    "LANTERNA DE CABECA LED", "COLA PARA EVA", "TINTA PARA QUADRO BRANCO",
])
def test_nome_de_outro_produto_nao_tem_regra(item):
    assert _nomes(item) == []


def test_codigo_que_mudou_de_nome_nao_e_usado():
    assert nomes_do_catalogo.grupos(
        "PASTA SUSPENSA", [{"codigo": "20", "nome": "OUTRA COISA"}]) == []


class _Catalogo:
    def pdms(self):
        return PDMS

    def pdms_para(self, _texto, _limite=2):
        return [{"codigo": "18911", "nome": "PASTA"}]


def test_adapter_so_usa_a_tabela_quando_ligado():
    texto = "PASTA SUSPENSA ESPECIFICAÇÃO: em cartão"
    achados = [ComprasGovAdapter(abrir_url=lambda _u: "{}", catalogo=_Catalogo(),
                                 grupo_por_nome=ligado)._pdms_do_nome(_Catalogo(), texto)  # noqa: SLF001
               for ligado in (False, True)]
    assert [[p["codigo"] for p in a] for a in achados] == [[], ["20"]]


@pytest.mark.parametrize("flags, esperado", [
    ((), False),
    ((governanca.FLAG_GRUPO_POR_NOME,), False),       # sem a prova, não
    ((governanca.FLAG_ATRIBUTO_PROVADO,), False),
    ((governanca.FLAG_GRUPO_POR_NOME, governanca.FLAG_ATRIBUTO_PROVADO), True),
])
def test_flag_so_vale_com_a_prova_dos_atributos(monkeypatch, flags, esperado):
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in flags)
    [fonte] = [f for f in cotacoes._fontes_padrao() if isinstance(f, ComprasGovAdapter)]  # noqa: SLF001
    assert fonte.grupo_por_nome is esperado


@pytest.mark.parametrize("item, lombada, situacao", [
    ("PASTA AZ LOMBO FINO", "55", None),
    ("PASTA AZ LOMBO FINO", "80", prova.CONTRADIZ),
    ("PASTA AZ LOMBO LARGO", "80", None),
    ("PASTA AZ LOMBO LARGO", "55", prova.CONTRADIZ),
])
def test_lombada_em_milimetros_prova_o_lombo(item, lombada, situacao):
    achado = prova._tamanho(item, f"PASTA ARQUIVO TIPO: AZ, LOMBADA: {lombada}, COR: AZUL")  # noqa: SLF001
    assert (achado[0] if achado else None) == situacao


@pytest.mark.parametrize("lombada", ["65", "55 MM, LOMBADA: 80"])
def test_lombada_ambigua_nao_prova(lombada):
    achado = prova._tamanho("PASTA AZ LOMBO FINO", f"PASTA TIPO: AZ, LOMBADA: {lombada}")  # noqa: SLF001
    assert achado is not None and achado[0] != prova.CONTRADIZ


@pytest.mark.parametrize("item, fonte, recusa", [
    ("FITA ZEBRADA 70MMX200M", "FITA PARA DEMARCACAO 70MMX200M ZEBRADA", False),
    ("FITA ZEBRADA 70MMX200M", "FITA PARA DEMARCACAO DE PISO 50MMX30M", True),
    ("FITA ADESIVA 50X50", "FITA PARA DEMARCACAO DE PISO 50X50", True),
])
def test_fita_zebrada_e_a_de_demarcar_area(item, fonte, recusa):
    assert (prova._construcao(item, item, fonte) is not None) is recusa  # noqa: SLF001


def test_lombada_certa_com_texto_contrario_nao_prova():
    achado = prova._tamanho("PASTA AZ LOMBO FINO",  # noqa: SLF001
                            "PASTA ARQUIVO TIPO: AZ, LOMBO LARGO, LOMBADA: 55 MM")
    assert achado is not None and achado[0] == prova.CONTRADIZ


def test_recorte_da_medicao_separa_o_grupo_pelo_nome(tmp_path):
    from scripts import medir_cotacao_lote as medicao
    from src.precos.fontes import Consulta, ResultadoBusca

    class _Fonte:
        fonte = ComprasGovAdapter(abrir_url=lambda _u: "{}").fonte

        def __init__(self, ligado):
            self.grupo_por_nome, self.pedidos = ligado, 0

        def pesquisar(self, _consulta):
            self.pedidos += 1
            return ResultadoBusca(fonte=self.fonte)

    recorte = medicao.Recorte(tmp_path / "r.pkl")
    consulta = Consulta(descricao="PASTA SUSPENSA")
    fontes = [_Fonte(False), _Fonte(True)]
    for fonte in (*fontes, *fontes):
        medicao.FonteGravada(fonte, recorte, offline=False).pesquisar(consulta)
    assert [f.pedidos for f in fontes] == [1, 1]
