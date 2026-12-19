"""
Revisão do item de grampo: a referência certa aparece, as erradas não lotam.

Cotação de teste 2ef62cd0 em produção (19/12/2026), depois do #265:

* o grampo 23/13 certo tirava de 23% a 41% de comparabilidade (a fonte
  descreve o produto com muito mais palavras que a planilha), ficava abaixo
  do piso de 50% e não era gravado: o servidor nunca o via;
* cada item de grampo gravava ~150 referências barradas pela bitola;
* "TAMANHO: 2,7" e "11,5 x 0,7 x 14 mm" viravam bitola 2/7 e 11/5.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from src import db, governanca
from src.precos import atributos, cotacoes, estatistica, execucao
from src.precos import repositorio as repo
from src.precos.fontes import ResultadoBusca
from src.precos.modelo import Fonte, NaturezaValor, Referencia
from src.precos.saneamento import POLITICA_PADRAO
from tests.cotacoes_apoio import ligar_banco_falso
from tests.test_cotacoes_g2_servico import CTX

POL = estatistica.POLITICA_AUTOMATICA
FONTE = Fonte(id="pncp", nome="PNCP", tipo="sistema_oficial")
ITEM = {"descricao": "GRAMPO 23/13 ESPECIFICAÇÃO: galvanizado, caixa padrão "
                     "de mercado.", "unidade": "CAIXA", "quantidade": "100"}
CERTAS = [
    ("32.74", "Grampo para grampeador, confeccionado em metal com tratamento "
     "superficial galvanizado, tamanho 23/13, acondicionado em caixa, "
     "destinado à fixação eficiente de documentos em atividades "
     "administrativas, escolares e de escritório, garantindo resistência, "
     "durabilidade e compatibilidade com grampeadores padrão."),
    ("8.24", "GRAMPO GALVANIZADO PARA GRAMPEADOR, PADRÃO 23/13, CONFECCIONADO "
     "EM ARAME DE AÇO ZINCADO, RESISTENTE À OXIDAÇÃO, IDEAL PARA GRAMPEADORES "
     "DE GRANDE PORTE. INDICADO PARA GRAMPEAR GRANDES VOLUMES DE PAPEL OU "
     "MATERIAIS DIVERSOS."),
]
ERRADA = "Grampo galvanizado para grampeador, padrão 26/6"
SEM_BITOLA = "Grampo galvanizado para grampeador"


class _Fonte:
    fonte = FONTE

    def __init__(self, erradas: int = 60, sem_bitola: int = 40):
        self._linhas = ([(f"certa{i}", v, d) for i, (v, d) in enumerate(CERTAS)]
                        + [(f"errada{i}", "3.90", ERRADA) for i in range(erradas)]
                        + [(f"sem{i}", "4.10", SEM_BITOLA) for i in range(sem_bitola)])

    def pesquisar(self, consulta) -> ResultadoBusca:
        return ResultadoBusca(fonte=FONTE, referencias=[
            Referencia(fonte=FONTE, id_externo=nome, bruto={"n": nome},
                       descricao_original=texto, unidade_original="CAIXA",
                       quantidade_original=D(100 + n),
                       valor_unitario_original=D(valor),
                       natureza_valor=NaturezaValor.PRATICADO, uf="PA",
                       orgao=f"ORGAO {n}", ni_fornecedor=f"F{n}",
                       data_compra=date.today() - timedelta(days=10 + n),
                       referencia_externa=f"C{n}")
            for n, (nome, valor, texto) in enumerate(self._linhas)])


def _cotacao(monkeypatch):
    ligar_banco_falso(monkeypatch)
    ligadas = {governanca.FLAG_TETO_AUTOMATICO, governanca.FLAG_SANEAMENTO_PRE_CESTA}
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in ligadas)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Grampo"})
    item = cotacoes.salvar_item(CTX, str(c["id"]), ITEM)
    return str(c["id"]), str(item["id"])


def _buscar(cid, iid, fonte):
    return cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico",
                                   fontes=[fonte])


def _com(linhas, prefixo):
    return [l for l in linhas if str(l["id_externo"]).startswith(prefixo)]


def test_bitola_exata_abaixo_do_piso_chega_ao_servidor(monkeypatch):
    cid, iid = _cotacao(monkeypatch)
    _buscar(cid, iid, _Fonte())
    certas = _com(repo.listar_referencias(iid), "certa")
    assert len(certas) == len(CERTAS)
    for linha in certas:
        assert linha["status"] == "manual_review", "nunca entra sozinha na cesta"
        motivos = " ".join(linha["motivos"])
        assert "mesma bitola 23/13 do item" in motivos
        assert "abaixo do piso automático" in motivos


def test_barradas_gravam_amostra_e_a_trilha_conta_o_total(monkeypatch):
    cid, iid = _cotacao(monkeypatch)
    _buscar(cid, iid, _Fonte())
    linhas = repo.listar_referencias(iid)
    assert len(_com(linhas, "errada")) == POL.barradas_por_desfecho
    assert len(_com(linhas, "sem")) == POL.barradas_por_desfecho
    [evento] = [e for e in repo.listar_eventos(cid)
                if e["tipo"] == "busca_concluida"]
    assert evento["payload"]["barradas_atributo"] == {
        "total": 100, "gravadas": 2 * POL.barradas_por_desfecho}


def test_reconsulta_nao_acumula_outra_amostra(monkeypatch):
    cid, iid = _cotacao(monkeypatch)
    _buscar(cid, iid, _Fonte())
    invertida = _Fonte()
    invertida._linhas.reverse()
    _buscar(cid, iid, invertida)
    assert len(_com(repo.listar_referencias(iid), "errada")) == \
        POL.barradas_por_desfecho


def _cesta(quantas: int) -> estatistica.Cesta:
    refs = _Fonte(erradas=quantas, sem_bitola=0).pesquisar(None).referencias
    cesta = estatistica.Cesta()
    estatistica._barreira_de_atributos(  # noqa: SLF001
        [(r, None) for r in refs], cesta, ITEM["descricao"])
    return cesta


def test_a_que_ja_tem_linha_e_sempre_regravada():
    """Selecionada antes do #265: sem regravar, o status antigo ficaria."""
    cesta = _cesta(30)
    ja = {("pncp", f"errada{i}") for i in range(15, 30)}
    gravar = estatistica.retidas_a_gravar(cesta, POL, ja)
    assert {(r.fonte.id, r.id_externo) for r in gravar} == ja


def test_retida_por_outro_motivo_nao_entra_na_amostra():
    cesta = _cesta(30)
    outra = _Fonte(erradas=0, sem_bitola=1).pesquisar(None).referencias[-1]
    cesta.retidas.append(outra)
    assert outra in estatistica.retidas_a_gravar(cesta, POL)


def test_caminho_de_execucao_usa_as_mesmas_regras():
    r = execucao.pesquisar_item(
        {**ITEM, "id": "i1", "quantidade": D(100)}, [_Fonte()], filtros={},
        politica=POL, saneamento=POLITICA_PADRAO)
    ids = [ref.id_externo for ref, _ in r.referencias]
    assert sum(i.startswith("certa") for i in ids) == len(CERTAS)
    assert sum(i.startswith("errada") for i in ids) == POL.barradas_por_desfecho


class _Repo:
    """O item já tem, SELECIONADA, uma referência que a barreira recusa."""

    def __init__(self):
        self.linhas = {"errada40": "selected"}

    def listar_referencias(self, item_id):
        return [{"fonte_id": "pncp", "id_externo": i} for i in self.linhas]

    def mover_item(self, *a, **k):
        return {}

    def registrar_referencias(self, item_id, pares):
        self.linhas.update({r.id_externo: r.status.value for r, _ in pares})
        return []

    def registrar_estimativa(self, *a, **k):
        return {}


def test_lote_reclassifica_a_selecionada_que_a_barreira_recusou():
    repositorio = _Repo()
    execucao.executar_lote(
        {"filtros": {}}, [{**ITEM, "id": "i1", "numero": 1, "estado": "pending"}],
        [_Fonte()], repositorio, politica=POL, saneamento=POLITICA_PADRAO)
    assert repositorio.linhas["errada40"] == "rejected"
    assert sum(i.startswith("errada") for i in repositorio.linhas) == \
        POL.barradas_por_desfecho


@pytest.mark.parametrize("ref", [
    'Grampo material: metal, aplicação: concertina, tamanho: 2,7, tipo: "c" ',
    "Grampo Grampeador material: metal, tamanho: 11,5 x 0,7 x 14 mm, uso: grampeador",
    "Grampo Grampeador material: metal, tamanho: 11,5 mm",
])
def test_milimetro_nao_vira_bitola(ref):
    achado = atributos.conflito(ITEM["descricao"], ref)
    assert (achado.tipo, achado.atributo) == (atributos.AUSENTE, "bitola")


@pytest.mark.parametrize("item, ref, esperado", [
    (ITEM["descricao"], CERTAS[0][1], "bitola 23/13"),
    (ITEM["descricao"], ERRADA, ""),
    (ITEM["descricao"], SEM_BITOLA, ""),
    # o grampeador que usa a bitola não é o grampo
    (ITEM["descricao"], "Grampeador de mesa para grampo 23/13", ""),
    ("GRAMPEADOR PARA 23/13", CERTAS[0][1], ""),
])
def test_confirmado_so_com_a_mesma_bitola_do_mesmo_produto(item, ref, esperado):
    assert atributos.confirmado(item, ref) == esperado
