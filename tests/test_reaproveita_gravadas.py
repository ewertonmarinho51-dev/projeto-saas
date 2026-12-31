"""
Nova busca não derruba preço (28/12/2026): as referências já gravadas no item
concorrem de novo, refeitas da fonte; e os três itens da cotação real de 383
que trocaram de produto (porta sem portal, tinta à base de solvente, fita de
outro comprimento).

Banco falso, índice em memória. Nada de rede nem IA.
"""

from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

import pytest

from src.precos import cotacoes, equivalencia, gravadas
from src.precos import repositorio as repo
from src.precos.fontes import Consulta, ResultadoBusca
from src.precos.modelo import Fonte
from src.precos.pncp_indice import PNCPIndice
from tests.test_cotacao_equivalencia import _ref
from tests.test_cotacao_pronta import _cotacao
from tests.test_cotacoes_g2_servico import CTX
from tests.test_pncp_indice import CIMENTO, _indexar

TOMADA = {"descricao": "TOMADA 2P+T 10A, 250V (APENAS MODULO)", "unidade": "UNIDADE",
          "quantidade": "100"}
MODELO = _indexar().armazem.resultados[f"{CIMENTO}#1#1"]


def _linha(numero: int, valor: str, descricao=TOMADA["descricao"], **campos) -> dict:
    """Uma linha do índice, no formato que a busca devolve."""
    linha = copy.deepcopy(MODELO)
    bruto = linha["bruto"]
    bruto["item"].update(numeroItem=numero, descricao=descricao, unidadeMedida="UNIDADE")
    bruto["resultado"].update(
        valorUnitarioHomologado=float(valor), quantidadeHomologada=10,
        valorTotalHomologado=float(Decimal(valor) * 10),
        dataResultado=cotacoes.hoje_da_execucao().isoformat())
    return {**linha, "id_externo": f"{CIMENTO}#{numero}#1", "descricao": descricao,
            "vigente": True, **campos}


LINHAS = [_linha(1, "5.64"), _linha(2, "5.88"), _linha(3, "6.10")]


@pytest.fixture
def cotado(monkeypatch):
    """O item já cotado pelo índice; devolve (cid, iid, lidos) com o índice
    ainda no ar para a releitura por chave."""
    cid, (iid,) = _cotacao(monkeypatch, [TOMADA])
    lidos: list[list[str]] = []
    no_indice = {linha["id_externo"]: linha for linha in copy.deepcopy(LINHAS)}

    def por_chave(ids):
        lidos.append(list(ids))
        return [copy.deepcopy(no_indice[i]) for i in ids
                if i in no_indice and no_indice[i]["vigente"]]

    monkeypatch.setattr(repo, "resultados_do_indice_pncp", por_chave)
    cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico",
                            fontes=[PNCPIndice(lambda t, **k: copy.deepcopy(LINHAS))])
    assert repo.obter_item(iid)["preco_estimado"] is not None
    return cid, iid, lidos, no_indice


def _buscar_de_novo(cid, iid, linhas=(), **kw):
    fonte = PNCPIndice(lambda t, **k: copy.deepcopy(list(linhas)))
    return cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico", fontes=[fonte], **kw)


def _na_cesta(iid):
    return sorted(l["id_externo"] for l in repo.listar_referencias(iid)
                  if l["status"] == "selected")


# ---------------------------------------------------------------------------
# A nova busca
# ---------------------------------------------------------------------------
def test_busca_que_nao_devolve_as_boas_mantem_o_preco(cotado):
    cid, iid, lidos, _ = cotado
    antes = repo.obter_item(iid)["preco_estimado"]
    r = _buscar_de_novo(cid, iid)
    assert repo.obter_item(iid)["preco_estimado"] == antes
    assert len(_na_cesta(iid)) == 3
    assert (r.reaproveitadas, r.rebaixadas) == (3, 0)
    [evento] = [e for e in repo.listar_eventos(cid) if e["tipo"] == "busca_concluida"
                and e["payload"]["reaproveitadas"]]
    assert evento["payload"]["reaproveitadas"] == 3
    assert len(lidos) == 1                # uma leitura por item, não por fase


def test_a_mesma_referencia_devolvida_pela_busca_conta_uma_vez(cotado):
    cid, iid, _, _ = cotado
    r = _buscar_de_novo(cid, iid, LINHAS[:2])
    assert r.reaproveitadas == 1
    assert r.unicas == 3 and len(_na_cesta(iid)) == 3


def test_a_que_deixou_de_valer_na_fonte_nao_volta(cotado):
    cid, iid, _, no_indice = cotado
    no_indice[LINHAS[0]["id_externo"]]["vigente"] = False
    r = _buscar_de_novo(cid, iid)
    assert r.reaproveitadas == 2
    assert LINHAS[0]["id_externo"] not in _na_cesta(iid)


def test_o_valor_que_vale_e_o_de_hoje_na_fonte(cotado):
    cid, iid, _, no_indice = cotado
    no_indice[LINHAS[0]["id_externo"]] = _linha(1, "5.50")
    _buscar_de_novo(cid, iid)
    [linha] = [l for l in repo.listar_referencias(iid)
               if l["id_externo"] == LINHAS[0]["id_externo"]]
    assert Decimal(str(linha["valor_unitario_original"])) == Decimal("5.5")


def test_ter_gravadas_nao_impede_de_ampliar_a_busca(cotado):
    """Preço novo continua sendo procurado: a decisão de ampliar olha só o
    que ESTA busca achou."""
    cid, iid, _, _ = cotado
    r = _buscar_de_novo(cid, iid)
    assert [(f["fase"], f["elegiveis"]) for f in r.expansao["fases"]] == \
        [("descricao", 0), ("variantes_locais", 0)]


def test_apenas_o_meu_termo_nao_reaproveita(cotado):
    cid, iid, lidos, _ = cotado
    r = _buscar_de_novo(cid, iid, filtros={"literal": True}, termo="tomada")
    assert r.reaproveitadas == 0 and lidos == []


def test_exclusao_de_pessoa_continua_valendo(cotado, monkeypatch):
    cid, iid, _, _ = cotado
    alvo = repo.listar_referencias(iid)[0]
    repo.reclassificar_referencia(str(alvo["id"]), "rejected", "não serve")
    monkeypatch.setattr(repo, "referencias_decididas_por_humano",
                        lambda c, i: {str(alvo["id"])})
    _buscar_de_novo(cid, iid)
    assert alvo["id_externo"] not in _na_cesta(iid)
    [linha] = [l for l in repo.listar_referencias(iid) if l["id"] == alvo["id"]]
    assert linha["status"] == "rejected"


def test_indice_fora_na_releitura_nao_derruba_a_busca(cotado, monkeypatch):
    cid, iid, _, _ = cotado

    def fora(ids):
        raise RuntimeError("índice fora")

    monkeypatch.setattr(repo, "resultados_do_indice_pncp", fora)
    r = _buscar_de_novo(cid, iid, LINHAS)
    assert r.reaproveitadas == 0 and len(_na_cesta(iid)) == 3
    assert any("não puderam ser relidas" in o for o in r.ocorrencias)


# ---------------------------------------------------------------------------
# A releitura, fonte a fonte
# ---------------------------------------------------------------------------
HOJE = cotacoes.hoje_da_execucao()
CONSULTA = Consulta(descricao="x", data_inicial=date(HOJE.year - 1, 1, 1), data_final=HOJE)
GRAVADA = {"fonte_id": "pncp", "id_externo": LINHAS[0]["id_externo"]}


def _reler(linhas, consulta=CONSULTA, fontes=("pncp", "compras_gov_precos")):
    return gravadas.reler(linhas, consulta, set(fontes),
                          lambda ids: [l for l in copy.deepcopy(LINHAS)
                                       if l["id_externo"] in ids], [])


def test_releitura_respeita_janela_uf_e_fontes_consultadas():
    assert len(_reler([GRAVADA])) == 1
    antiga = Consulta(descricao="x", data_inicial=date(2020, 1, 1), data_final=date(2020, 12, 31))
    assert _reler([GRAVADA], antiga) == []
    futura = Consulta(descricao="x", data_inicial=date(2090, 1, 1), data_final=date(2090, 12, 31))
    assert _reler([GRAVADA], futura) == []
    assert _reler([GRAVADA], Consulta(descricao="x", uf="SP")) == []
    assert len(_reler([GRAVADA], Consulta(descricao="x", uf="pa"))) == 1
    assert _reler([GRAVADA], fontes=("compras_gov_precos",)) == []
    assert _reler([{**GRAVADA, "fonte_id": "cotacao_direta"}],
                  fontes=("cotacao_direta",)) == []


def test_linha_que_o_indice_diz_nao_vigente_e_recusada():
    vencida = {**copy.deepcopy(LINHAS[0]), "vigente": False}
    assert gravadas.reler([GRAVADA], CONSULTA, {"pncp"}, lambda ids: [vencida], []) == []


def test_compras_gov_so_volta_com_chave_e_valor_iguais_aos_gravados():
    bruto = {"idCompraItem": "152", "idCompra": 15, "precoUnitario": 521.19, "quantidade": 10,
             "descricaoItem": "PORTA", "siglaUnidadeFornecimento": "UN", "estado": "PA",
             "dataCompra": HOJE.isoformat(), "dataResultado": HOJE.isoformat(),
             "niFornecedor": "61265684000148", "capacidadeUnidadeFornecimento": 0}
    linha = {"fonte_id": "compras_gov_precos", "id_externo": "152",
             "valor_unitario_original": "521.1900", "bruto": bruto}
    [ref] = _reler([linha])
    assert (ref.id_externo, ref.valor_unitario_original) == ("152", Decimal("521.19"))
    assert _reler([{**linha, "valor_unitario_original": "500"}]) == []
    assert _reler([{**linha, "id_externo": "999"}]) == []
    assert _reler([{**linha, "bruto": {}}]) == []


def test_repositorio_junta_o_cabecalho_guardado_a_parte(monkeypatch):
    from tests.cotacoes_apoio import ligar_banco_falso

    banco = ligar_banco_falso(monkeypatch)
    inteira = copy.deepcopy(LINHAS[0])
    cabecalho = inteira["bruto"].pop("contratacao")
    banco.tabelas["precos_pncp_resultados"] = [
        {**inteira, "cabecalho_hash": "h1"},
        {**copy.deepcopy(LINHAS[1]), "cabecalho_hash": None},
        {**copy.deepcopy(inteira), "id_externo": "sem-cabecalho", "cabecalho_hash": "h2"},
        {**copy.deepcopy(LINHAS[2]), "cabecalho_hash": None, "vigente": False}]
    banco.tabelas["precos_cabecalhos_pncp"] = [{"hash": "h1", "cabecalho": cabecalho}]
    linhas = repo.resultados_do_indice_pncp(
        [l["id_externo"] for l in LINHAS] + ["sem-cabecalho"])
    assert [l["id_externo"] for l in linhas] == [l["id_externo"] for l in LINHAS[:2]]
    assert linhas[0]["bruto"] == LINHAS[0]["bruto"]


# ---------------------------------------------------------------------------
# Quando ampliar a busca
# ---------------------------------------------------------------------------
class _PorFase:
    """Poucas na descrição; as variantes trazem o resto."""

    fonte = Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial")

    def __init__(self, primeira, depois):
        self.fases = (primeira, depois)
        self.pedidos = []

    def pesquisar(self, consulta):
        self.pedidos.append(consulta.termos_alternativos)
        valores = self.fases[bool(consulta.termos_alternativos)]
        return ResultadoBusca(fonte=self.fonte, referencias=[
            _ref(TOMADA["descricao"], unidade="UNIDADE", valor=v, ident=f"r{i}", fonte=self.fonte)
            for i, v in enumerate(valores)])



@pytest.mark.parametrize("primeira, amplia", [
    (("3", "6", "12"), True),                         # três que não fecham o CV
    (("5", "5.1", "5.2"), True),                      # fecham, mas não enchem a cesta
    (("5", "5.1", "5.2", "5.3", "5.4"), False),       # cheia e coerente
    (("1", "3", "9", "27", "81"), True),              # cinco sem nenhum trio coerente
])
def test_amostra_fragil_amplia_so_com_variantes_locais(monkeypatch, primeira, amplia):
    cid, (iid,) = _cotacao(monkeypatch, [TOMADA])
    monkeypatch.setattr("src.precos.semantica.sugerir_termos",
                        lambda *a, **k: pytest.fail("a IA não é chamada"))
    fonte = _PorFase(primeira, ("5", "5.1", "5.2", "5.3", "5.4"))
    r = cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico", fontes=[fonte],
                                motor_semantico=object())
    assert [f["fase"] for f in r.expansao["fases"]] == \
        ["descricao"] + (["variantes_locais"] if amplia else [])
    assert repo.obter_item(iid)["preco_estimado"] is not None


def test_variantes_que_nao_bastam_param_antes_da_ia(monkeypatch):
    cid, (iid,) = _cotacao(monkeypatch, [TOMADA])
    pedidos = []
    monkeypatch.setattr("src.precos.semantica.sugerir_termos",
                        lambda *a, **k: pedidos.append(1) or [])
    fragil = ("5", "5.1", "5.2")
    cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico",
                            fontes=[_PorFase(fragil, fragil)], motor_semantico=object())
    assert pedidos == []


# ---------------------------------------------------------------------------
# Porta, tinta e fita (itens 316, 362 e 173)
# ---------------------------------------------------------------------------
PORTA = "PORTA DE ALUMÍNIO 2,10M ALT. X 0,70M, COM PORTAL"
PINTURA = ("TINTA A BASE DE RESINA ACRÍLICA EMULSIONADA EM ÁGUA, PARA SINALIZAÇÃO "
           "HORIZONTAL (LATA COM 18L)")
ESMALTE = "TINTA ESMALTE BASE ÁGUA PREMIUM ACETINADO (BALDE COM 18 LITROS)"
FITA = "FITA ISOLANTE ADESIVA ANTICHAMA, USO ATE 750V, EM ROLO DE 19MM X5M"
SERVE, REVISAO, OUTRO = "serve", "similar", "incompativel"


@pytest.mark.parametrize("item, fonte, esperado", [
    (PORTA, "PORTA DE ALUMÍNIO 2,10M ALT. X 0,70M COM PORTAL", SERVE),
    (PORTA, "Porta material: alumínio, largura: 0,70, altura: 2,10, componentes: batente", SERVE),
    (PORTA, "PORTA DE ALUMINIO 70X210CM COM BATENTE", SERVE),
    (PORTA, "PORTA DE ALUMINIO 700 X 2100 MM COM BATENTE", SERVE),
    (PORTA, "PORTA DE ALUMÍNIO 2,10M ALT. X 0,70M", REVISAO),
    (PORTA, "PORTA DE ALUMÍNIO COM PORTAL", REVISAO),
    (PORTA, "PORTA DE ALUMÍNIO 2,10M ALT. X 0,70M, SEM PORTAL", OUTRO),
    (PORTA, "PORTA DE ALUMÍNIO 2,10M ALT. X 0,80M COM PORTAL", OUTRO),
    # o catálogo abre com 0,80; o comprador escreve depois o que comprou
    (PORTA, "Porta material: alumínio, largura: 0,80, altura: 2,10 Porta: Material: Alumínio "
            "Largura: 0,70 M; Altura: 2,10 M; com portal", SERVE),
    (PORTA, "Porta material: alumínio, largura: 0,70, altura: 2,10 Porta: Material: Alumínio "
            "Largura: 0,90 M; Altura: 2,10 M; com portal", OUTRO),
    (PINTURA, "TINTA SINALIZAÇÃO VIÁRIA COR PRETA 18 LITROS (BASE ÁGUA) - Tinta à base de resina "
              "acrílica emulsionada em água", SERVE),
    (PINTURA, "TINTA DE DEMARCAÇÃO VIÁRIA EM RESINA ACRÍLICA, A BASE DE SOLVENTE NA COR PRETO "
              "(BALDE DE 18 LITROS)", OUTRO),
    (PINTURA, "TINTA À BASE DE RESINA ACRÍLICA ESTIRENADA PARA SINALIZAÇÃO HORIZONTAL 18 LITROS", OUTRO),
    (PINTURA, "TINTA À BASE DE RESINA ACRÍLICA FOSCA PARA PAREDE, BALDE 18 LITROS", REVISAO),
    # a fonte que não diz a base não é barrada por ela
    (PINTURA, "TINTA À BASE DE RESINA ACRÍLICA PARA DEMARCAÇÃO VIÁRIA 18 LITROS", SERVE),
    (ESMALTE, "TINTA ESMALTE PARA DEMARCAÇÃO VIÁRIA BASE ÁGUA 18 LITROS", OUTRO),
    (ESMALTE, "TINTA ESMALTE BASE ÁGUA ACETINADO 18 LITROS", SERVE),
    (FITA, "FITA ISOLANTE ADESIVA ANTICHAMA, USO ATE 750 V, EM ROLO DE 19 MM X 5 M", SERVE),
    (FITA, "FITA ISOLANTE ATÉ 750V, LARGURA NOMINAL: 19 MM, COMPRIMENTO NOMINAL: 5 M", SERVE),
    (FITA, "FITA ISOLANTE 750V 19MM X 20M", OUTRO),
    (FITA, "Fita isolante adesiva 750V, 18 mm de largura por 10 metros de comprimento", OUTRO),
    (FITA, "FITA ISOLANTE 750V, LARGURA: 12 MM, COMPRIMENTO: 5 M", OUTRO),
    (FITA, "FITA ISOLANTE 750V, LARGURA 1,9 CM, COMPRIMENTO 500 CM", SERVE),
    (FITA, "FITA ISOLANTE ANTICHAMA ATÉ 750V", REVISAO),
    # a medida do texto vale mais que o campo do catálogo
    (FITA, "Fita Isolante, Largura: 19 MM, Comprimento: 5 M FITA ISOLANTE 750V 12MM X 20M", OUTRO),
])
def test_atributo_que_define_porta_tinta_e_fita(item, fonte, esperado):
    r = equivalencia.classificar(item, fonte, unidade_item="UNIDADE", unidade_fonte="UN",
                                 semelhanca=Decimal("0.5"))
    classe = r.classe if r is not None else None
    assert (SERVE if equivalencia.elegivel_automatica(classe) else classe) == esperado, r


def test_fita_com_medida_no_texto_ignora_o_campo_errado_do_catalogo():
    r = equivalencia.classificar(
        "FITA VEDA ROSCA EM ROLOS DE 18MM X 10M (LXC)",
        "Fita Veda Rosca, Material:Ptfe, Comprimento:10 M, Largura:12 MM Fita veda rosca 18mmx10m",
        unidade_item="UNIDADE", unidade_fonte="UN", semelhanca=Decimal("0.5"))
    assert equivalencia.elegivel_automatica(r.classe), r.explicacao
    assert equivalencia.atributos("FITA 18MM X 10M LARGURA: 12 MM")["largura"] == {Decimal(18)}


@pytest.mark.parametrize("texto, portal", [
    ("PORTA DE ALUMÍNIO COM PORTAL", "incluso"), ("KIT PORTA PRONTA DE MADEIRA", "incluso"),
    ("PORTA DE ALUMÍNIO SEM PORTAL", "não incluso"),
    ("PORTA DE MADEIRA, NÃO INCLUI BATENTE", "não incluso"), ("PORTA DE MADEIRA", None)])
def test_portal_declarado(texto, portal):
    assert equivalencia.atributos(texto).get("portal") == (portal and frozenset({portal}))


def test_porta_de_vidro_com_so_a_espessura_nao_ganha_exigencia():
    lidos = equivalencia.atributos("PORTA DE VIDRO TEMPERADO COM 10MM, INSTALADA NO LOCAL")
    assert not {"medida_porta", "portal"} & set(lidos)
