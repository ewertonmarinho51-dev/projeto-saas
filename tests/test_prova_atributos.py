"""
Auditoria da cotação 265d8409 (22/12/2026), itens 9, 13 e 15: cestas com CV
aprovado e produto sem prova. Os textos são os gravados em produção.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src import db, governanca
from src.precos import apresentacao, atributos, cotacoes, estatistica, prova, saneamento
from src.precos import repositorio as repo
from tests.cotacoes_apoio import ligar_banco_falso, referencia
from tests.test_cotacoes_g2_servico import CTX
from tests.test_cotacoes_teto5_cv import PRECOS, _busca, _FonteFalsa

GRAMPEADOR = "GRAMPEADOR DE MESA 23/8 100FLS"
QUADRO = "QUADRO BRANCO MAGNÉTICO MOLDURA ALUMÍNIO 120 X 90CM"
ESPIRAL = "ESPIRAL PARA ENCADERNAÇÃO 14MM"


def tipo(item, ref, **kw):
    achado = atributos.conflito(item, ref, rigor=True, **kw)
    return None if achado is None else (achado.tipo, achado.atributo)


# --- item 9 ---------------------------------------------------------------
@pytest.mark.parametrize("ref, esperado", [
    ("Grampeador Grampeador, Material:Metal, Tipo:Profissional, Capacidade:100 FL, Tamanho "
     "Grampo:23/6, 23/8, 23/10, E 23/13", None),
    ("GRAMPEADOR DE MESA, PROFISSIONAL; P/ GRAMPO 23/6 , 23/8 , 23/10 , 23/13 PARA 100FLS", None),
    ("Grampeador de mesa, grampos 23/6 a 23/13, capacidade 100 folhas", None),
    # estavam na cesta
    ("Grampeador de mesa grande 23/13, 100fls.", ("contradiz", "grampo")),
    ("GRAMPEADOR DE MESA 100FLS", ("ausente", "grampo")),
    ("GRAMPEADOR DE MESA. CAPACIDADE 100FLS.", ("ausente", "grampo")),
    # estavam de reserva, "elegíveis"
    ("Grampeador de mesa grande 23/06, 100fls.", ("contradiz", "grampo")),
    ("GRAMPEADOR DE MESA, PARA GRAMPO 26/6, CAPACIDADE MÍNIMA 100FLS", ("contradiz", "grampo")),
    ("Grampeador capacidade: até 140, tamanho grampo: 23/17, tipo: mesa GRAMPEADOR GRANDE para "
     "100fls", ("contradiz", "grampo")),
    # a capacidade não é bitola
    ("Grampeador de mesa 100fls, alcance 23/8 folhas", ("ausente", "grampo"))])
def test_grampeador_precisa_do_grampo_do_item(ref, esperado):
    assert tipo(GRAMPEADOR, ref) == esperado


def test_sem_a_flag_o_grampeador_segue_como_antes():
    assert atributos.conflito(GRAMPEADOR, "Grampeador de mesa grande 23/13, 100fls.") is None


def test_capacidade_em_faixa_vale_o_maximo():
    """"25 a 100" era recusado como "25/15 folhas"."""
    ref = ("Grampeador material: metal, tipo: mesa, capacidade: 25 a 100, tamanho grampo: 23/6, "
           "23/8, 23/10, e 23/13")
    assert atributos.conflito(GRAMPEADOR, ref, rigor=True) is None
    outro = ref.replace("25 a 100", "15 a 210")
    assert tipo(GRAMPEADOR, outro) == ("contradiz", "folhas")


@pytest.mark.parametrize("pedido", [GRAMPEADOR, "CADERNO BROCHURA 96FLS", "LIVRO ATA 200 FLS",
                                    "PERFURADOR 2 FUROS 25 FLS"])
def test_folhas_do_produto_nao_sao_conteudo_da_embalagem(pedido):
    assert apresentacao.avaliar(pedido=pedido, descricao_fonte="capacidade: 100",
                                capacidade=None, politica=None) is None


# Medido em 24/12/2026: sem a flag, `apresentacao` deixou de conferir folhas
# nestes produtos, e a barreira não lia "P/100 FOLHAS" (barra antes do
# número). Perfurador de 20 folhas
# concorria ao item de 100 e puxava a mediana para R$ 30.
@pytest.mark.parametrize("item", [
    "PERFURADOR DE PAPEL 2 FUROS P/100 FOLHAS ESPECIFICAÇÃO: FERRO FUNDIDO",
    "PERFURADOR DE PAPEL 2 FUROS C/100 FLS",
])
@pytest.mark.parametrize("ref, esperado", [
    ("PERFURADOR DE PAPEL MÉDIO: 2 FUROS, EM FERRO FUNDIDO, 20 FOLHAS", "contradiz"),
    ("Perfurador Papel material: metal, capacidade perfuração: 22, quantidade furos: 2", "contradiz"),
    ("Perfurador de papel P/20 folhas", "contradiz"),
    ("Perfurador de papel de metal", "ausente"),
    ("Perfurador Papel material: ferro fundido, capacidade perfuração: 100", None),
    ("Perfurador de papel P/100 folhas", None),
])
def test_capacidade_em_folhas_e_conferida_sem_a_flag(item, ref, esperado):
    achado = atributos.conflito(item, ref)
    assert (achado and (achado.tipo, achado.atributo)) == (esperado and (esperado, "folhas"))


@pytest.mark.parametrize("item, fonte", [
    # a capacidade só está na especificação: a contagem lê o nome, então a
    # conferência da apresentação não pode ser dispensada
    ("PERFURADOR DE PAPEL ESPECIFICAÇÃO: METÁLICO, PARA 100 FOLHAS",
     "PERFURADOR DE PAPEL PARA 20 FOLHAS"),
    ("LIVRO ATA ESPECIFICAÇÃO: CAPA DURA, COM 200 FOLHAS", "LIVRO ATA COM 50 FOLHAS"),
])
def test_folhas_so_na_especificacao_continuam_conferidas(item, fonte):
    d = apresentacao.avaliar(pedido=item, descricao_fonte=fonte, capacidade=None, politica=None)
    assert d is not None and d.decisao == apresentacao.REVISAO


# Medido em 24/12/2026: 110 referências de papel carbono A4 em revisão porque
# "comprimento: 297, largura: 210" não era lido como formato.
@pytest.mark.parametrize("ref, esperado", [
    ("Papel Carbono material: papel, comprimento: 297, largura: 210, cor: preta", None),
    ("Papel Carbono, Largura:210 MM, Comprimento:297 MM", None),
    ("Papel Carbono largura: 21 CM, comprimento: 29,7 CM", None),
    ("Papel Carbono comprimento: 356, largura: 216, cor: azul", "contradiz"),
    # o texto livre manda: ofício não vira A4 pelo campo
    ("Papel Carbono comprimento: 297, largura: 210, TAMANHO OFICIO", "contradiz"),
    ("Papel Carbono comprimento: 297, cor: preta", "ausente"),
    ("Papel Carbono bobina largura: 210 MM, comprimento: 297 M", "ausente"),
    ("Papel Carbono comprimento: 29,7, largura: 21", "ausente"),
    ("Papel Carbono comprimento: 297, largura: 210, embalagem comprimento: 400", "ausente"),
])
def test_formato_do_papel_nos_campos_do_catalogo(ref, esperado):
    achado = atributos.conflito("PAPEL CARBONO A4", ref)
    assert (achado and achado.tipo) == esperado
    assert achado is None or achado.atributo == "formato"


def test_dois_atributos_com_o_mesmo_numero_sao_dois_pedidos():
    """Revisão do PR #279."""
    item = "PASTA SANFONADA 12 DIVISORIAS 12 ENVELOPES"
    achado = atributos.conflito(item, "PASTA SANFONADA 12 DIVISORIAS 6 ENVELOPES")
    assert (achado.tipo, achado.atributo) == ("contradiz", "envelopes")
    assert atributos.conflito(item, item) is None


def test_caixa_de_papel_conta_folha_como_unidade(monkeypatch):
    item = {"descricao": "PAPEL CARBONO A4 CX C/100", "unidade": "CAIXA", "quantidade": "10"}
    refs = [("Papel carbono A4 com 100 folhas", "36"), ("Papel carbono A4 caixa c/ 100 fls", "37"),
            ("Papel carbono A4 caixa com 100 unidades", "38"),
            ("Papel carbono A4 caixa com 50 folhas", "36.5"), ("Papel carbono A4", "37.5")]
    r, cesta, _, _, _ = _cotar(monkeypatch, item, refs)
    assert cesta == {"r0", "r1", "r2"} and not r.embalagem


def test_folha_nao_e_unidade_fora_do_papel():
    assert prova.folha_e_unidade("PAPEL CARBONO A4 CX C/100")
    assert not prova.folha_e_unidade("PASTA CATALOGO CX C/10")
    assert prova.conteudo_do_pacote("CX COM 10 PASTAS DE 100 FOLHAS") != "100 un"


def test_folhas_do_espiral_na_especificacao_nao_viram_conteudo_do_pacote():
    assert apresentacao.avaliar(
        pedido=ESPIRAL + " ESPECIFICAÇÃO: PARA 85 FOLHAS",
        descricao_fonte="ESPIRAL PARA ENCADERNAÇÃO 14MM", capacidade=None, politica=None) is None


def test_papel_em_pacote_continua_exigindo_o_conteudo():
    d = apresentacao.avaliar(pedido="PAPEL SULFITE A4 PACOTE COM 500 FOLHAS",
                             descricao_fonte="PAPEL A4", capacidade=None, politica=None)
    assert d.decisao == apresentacao.REVISAO
    d = apresentacao.avaliar(pedido="ESPIRAL 14MM PARA 85 FOLHAS PACOTE COM 100 UNIDADES",
                             descricao_fonte="ESPIRAL 14MM PARA 85 FOLHAS PACOTE COM 50 UNIDADES",
                             capacidade=None, politica=None)
    assert d.decisao == apresentacao.REVISAO and d.destino.dimensao == "unidades"


# --- item 13 --------------------------------------------------------------
_BASE = "Quadro Branco material: fórmica branca, acabamento superficial moldura: alumínio, "


@pytest.mark.parametrize("ref, esperado", [
    (_BASE + "largura: 120, comprimento: 90, características adicionais: magnético", None),
    ("115) Quadro magnético: Tela em Laminado Melamínico Branco, moldura em alumínio, dimensões: "
     "120 x 90cm.", None),
    ("QUADRO BRANCO MAGNÉTICOfixação de papel com ímãs, moldura em alumínio, 120 x 90cm.", None),
    # estavam na cesta: nenhuma diz "magnético"
    (_BASE + "largura: 90, comprimento: 120, características adicionais: suporte para apagador",
     ("ausente", "característica")),
    ("LOUSA QUADRO BRANCO 120X90 MOLDURA ALUMINIO.", ("ausente", "característica")),
    # estavam de reserva
    (_BASE + "largura: 120, comprimento: 350 QUADRO BRANCO MAGNÉTICO; DIMENSÕES MÍNIMAS 1,20 × "
     "0,90 m", ("ausente", "medida")),
    (_BASE.replace("alumínio", "madeira encerada") + "magnético, largura: 90, comprimento: 120",
     ("ausente", "característica")),
    ("Quadro Magnético moldura: alumínio Quadro Branco Magnético de Vidro, 120 cm x 90 cm",
     ("contradiz", "construção")),
    (_BASE + "largura: 120, comprimento: 90, não magnético", ("ausente", "característica"))])
def test_quadro_precisa_de_tudo_que_o_nome_diz(ref, esperado):
    assert tipo(QUADRO, ref) == esperado


def test_catalogo_com_metro_digitado_errado_nao_e_contradicao():
    ref = _BASE + "magnético, largura:90 cm, comprimento:120 m, largura: 90, comprimento: 120"
    assert tipo(QUADRO, ref) is None


# --- outros falsos do lote de desenvolvimento ------------------------------
@pytest.mark.parametrize("item, ref, esperado", [
    ("GIZ DE CERA ESTACA AZUL ESPECIFICAÇÃO: caixa com 12 unidades",
     "Giz Cera características adicionais: marcar pneus, cor: amarela, estaca", "contradiz"),
    ("ORGANIZADOR DE MESA ESPECIFICAÇÃO: porta-canetas",
     "Organizador Cabos, Tipo:Espiral, Material:Plástico", "contradiz"),
    ("ORGANIZADOR DE MESA ESPECIFICAÇÃO: porta-canetas",
     "Organizador material: polipropileno, com tampa, comprimento: 40", "ausente"),
    ("FITA ADESIVA LARGA 50X50MM", "Fita Adesiva material: crepe, largura: 50, comprimento: 50",
     "contradiz"),
    ("CADERNO BROCHURA 96FLS - CAPA DURA GRANDE ESPECIFICAÇÃO:",
     "Caderno Brochura ¼ 96fls Capa flexível", "contradiz"),
    ("CADERNO CAPA DURA C/ ARAME 96FLS ESPECIFICAÇÃO: C/ 1 MATÉRIA; FORMATO: 203X280MM.",
     "Caderno capa dura, comprimento: 202, largura: 140, quantidade folhas: 96, espiral",
     "ausente"),
    ("CADERNO CAPA DURA C/ ARAME 96FLS ESPECIFICAÇÃO: C/ 1 MATÉRIA; FORMATO: 203X280MM.",
     "Caderno capa dura, comprimento: 280, largura: 210, quantidade folhas: 96, espiral", None),
    ("CAPA PARA ENCADERNAÇÃO. ESPECIFICAÇÃO: transparente, formato A4, em PVC",
     "Capa Encadernação cor: 4 x 0, formato: 210 x 297, material: papel cartão, tipo: a4",
     "contradiz"),
    ("CAPA PARA ENCADERNAÇÃO. ESPECIFICAÇÃO: transparente, formato A4, em PVC",
     "Capa Encadernação material: pvc, tipo: a4, cor: preta", "contradiz"),
    ("BASTÃO DE COLA QUENTE FINA ESPECIFICAÇÃO:", "BASTAO DE COLA QUENTE - PEQUENO", "ausente"),
    ("BASTÃO DE COLA QUENTE FINA ESPECIFICAÇÃO:", "BASTÃO DE COLA QUENTE FINO", None),
    ("ESTILETE LARGO 18MM. ESPECIFICAÇÃO: retrátil",
     "Estilete tipo: lâmina retrátil, espessura: 18, corpo plástico", None)])
def test_o_nome_do_item_precisa_estar_na_fonte(item, ref, esperado):
    achado = tipo(item, ref)
    assert (achado and achado[0]) == esperado


# --- item 15 --------------------------------------------------------------
@pytest.mark.parametrize("texto, capacidade, esperado", [
    ("ESPIRAL PARA ENCADERNACAO 14MM, PRETO, PARA 85 FOLHAS, PACOTE COM 100", None, "100 un"),
    ("ESPIRAL PARA ENCADERNACAO 14MM PACOTE C/100UND.", None, "100 un"),
    ("ESPIRAL 14MM PRETO C/100UN. P/85FLS", None, "100 un"),
    ("ESPIRAL 14MM. APRESENTACAO: PACOTE COM 50 ESPIRAIS.", None, "50 un"),
    ("ESPIRAL PARA ENCADERNACAO 14MM", None, ""), ("CLIPE 2/0", Decimal(100), "100 un"),
    ("CLIPE 2/0 CAIXA COM 50 UNIDADES", Decimal(100), ""), ("CLIPE 2/0 CAIXA 500G", None, "500 g"),
    ("GRAMPO 26/6 CAIXA COM 5.000 UNIDADES", None, "5000 un"),
    ("PAPEL 75 G/M2", None, "")])
def test_conteudo_do_pacote(texto, capacidade, esperado):
    assert prova.conteudo_do_pacote(texto, capacidade) == esperado


def test_medida_depois_de_virgula_e_lida():
    ref = "ESPIRAL PRETO PARA 100 FLS - ESPIRAL PARA ENCADERNAÇÃO,14MM, PACOTE COM 100 UNIDADES."
    assert atributos.conflito(ESPIRAL, ref) is None
    assert atributos.conflito(ESPIRAL, ref.replace(",14MM", ",1,14MM")) is not None


def _cotar(monkeypatch, item, refs, *, estrita=True, seletor=None):
    ligar_banco_falso(monkeypatch)
    flags = {governanca.FLAG_TETO_AUTOMATICO, governanca.FLAG_CESTA_COERENTE}
    if estrita:
        flags.add(governanca.FLAG_ATRIBUTO_PROVADO)
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in flags)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Prova dos atributos"})
    iid = str(cotacoes.salvar_item(CTX, str(c["id"]), item)["id"])
    fonte = _FonteFalsa(PRECOS, [
        referencia(valor, f"r{i}", descricao=texto, unidade=item["unidade"])
        for i, (texto, valor) in enumerate(refs)])
    r = cotacoes.pesquisar_item(CTX, str(c["id"]), iid, modo="automatico", fontes=[fonte],
                                triagem=saneamento.POLITICA_V1, seletor=seletor)
    linhas = {l["id_externo"]: l for l in repo.listar_referencias(iid)}
    cesta = {k for k, l in linhas.items() if l["status"] == "selected"}
    return r, cesta, linhas, repo.obter_item(iid), str(c["id"])


PACOTES = [("ESPIRAL PARA ENCADERNAÇÃO 14MM", "33.23"),
           ("ESPIRAL PARA ENCADERNAÇÃO 14MM PACOTE COM 100", "31.00"),
           ("ESPIRAL PARA ENCADERNAÇÃO 14MM PACOTE C/100UND.", "39.84"),
           ("ESPIRAL PARA ENCADERNAÇÃO 14MM PACOTE COM 50 UNIDADES", "28.47"),
           ("ESPIRAL PARA ENCADERNAÇÃO 14MM.", "32.06"),
           ("ESPIRAL PARA ENCADERNAÇÃO 14MM PACOTE COM 100 UNIDADES", "37.49")]


def test_pacotes_de_conteudo_diferente_nao_se_misturam(monkeypatch):
    item = {"descricao": ESPIRAL, "unidade": "PACOTE", "quantidade": "10"}
    r, cesta, linhas, gravado, cid = _cotar(monkeypatch, item, PACOTES)
    assert cesta == {"r1", "r2", "r5"}
    assert "50 un" in " ".join(linhas["r3"]["motivos"])
    assert "não informa quantas unidades" in " ".join(linhas["r0"]["motivos"])
    # o sistema não assume sozinho que o pacote é de 100
    assert r.desfecho == "definir_embalagem" and not cotacoes.proposta_apta(gravado)
    [evento] = _busca(cid)
    assert evento["embalagem"] == {"adotado": "100 un", "com_o_adotado": 3,
                                   "outro_conteudo": 1, "nao_informado": 2}


def test_folhas_do_espiral_no_item_nao_dispensam_a_conferencia(monkeypatch):
    """Revisão do PR #275: "PARA 85 FOLHAS" passava por conteúdo do pacote."""
    item = {"descricao": ESPIRAL + " PARA 85 FOLHAS", "unidade": "PACOTE", "quantidade": "10"}
    refs = [(t.replace("14MM", "14MM PARA 85 FOLHAS"), v) for t, v in PACOTES]
    r, cesta, _, _, _ = _cotar(monkeypatch, item, refs)
    assert cesta == {"r1", "r2", "r5"} and r.desfecho == "definir_embalagem"


def test_item_que_diz_o_conteudo_nao_pede_confirmacao(monkeypatch):
    item = {"descricao": ESPIRAL + " PACOTE COM 100 UNIDADES", "unidade": "PACOTE",
            "quantidade": "10"}
    r, cesta, _, _, _ = _cotar(monkeypatch, item, PACOTES)
    assert not r.embalagem and "r3" not in cesta and "r0" not in cesta


def test_conteudo_escrito_como_12x1_tambem_vale(monkeypatch):
    item = {"descricao": "PINCEL ATOMICO - CORES CX 12X1", "unidade": "CAIXA", "quantidade": "10"}
    refs = [("Pincel atômico cores variadas 12x1", "23.08"), ("Pincel atômico cores azul e preta", "35.9"),
            ("Pincel atômico cores caixa com 12 unidades", "24"),
            ("Pincel atômico cores caixa com 6 unidades", "12"),
            ("Pincel atômico cores, caixa c/ 12 un", "25"),
            # maioria de 6: quem manda é o conteúdo que o item pede
            *[("Pincel atômico cores caixa com 6 unidades", v)
              for v in ("12.1", "12.2", "12.3", "12.4")]]
    r, cesta, linhas, _, _ = _cotar(monkeypatch, item, refs)
    assert cesta == {"r0", "r2", "r4"} and not r.embalagem
    assert "o item pede 12 un" in " ".join(linhas["r1"]["motivos"])
    assert "o item pede 12 un" in " ".join(linhas["r3"]["motivos"])


def test_folha_de_eva_no_codigo_da_cartolina():
    ref = "Papel Cartolina Cor:Natural Folha de E.V.A, espessura mínima 2,0 mm (várias cores)"
    assert tipo("PAPEL CARTOLINA CORES VARIADAS", ref) == ("contradiz", "construção")


def test_sem_a_flag_a_mistura_segue_como_antes(monkeypatch):
    """O rollback é desligar a flag."""
    item = {"descricao": ESPIRAL, "unidade": "PACOTE", "quantidade": "10"}
    r, cesta, _, _, _ = _cotar(monkeypatch, item, PACOTES, estrita=False)
    assert {"r0", "r1"} <= cesta and not r.embalagem


# --- recomposição depois do Jev --------------------------------------------
BOM = "GRAMPEADOR DE MESA 23/8 100FLS METAL"
SERIE = [(BOM, v) for v in ("50", "51", "52", "53", "54", "50.5", "51.5")]
ITEM_9 = {"descricao": GRAMPEADOR, "unidade": "UNIDADE", "quantidade": "10"}


def _jev(aponta=(), sem_analise=(), deterministica=()):
    def seletor(cotacao, item, linhas):
        saida = []
        for l in linhas:
            ident = l["id_externo"]
            a = {"referencia_id": str(l["id"]), "escolha": "compatible",
                 "decisao": "REVIEW_REQUIRED"}
            if ident in aponta:
                a["escolha"] = "different_specification"
            elif ident in sem_analise:
                a["escolha"] = ""
            elif ident in deterministica:
                a.update(escolha="", decisao="COMPARABLE")
            saida.append(a)
        return {"analises": saida}
    return seletor


def test_reserva_sem_analise_nao_entra_no_lugar_da_apontada(monkeypatch):
    r, cesta, _, _, _ = _cotar(monkeypatch, ITEM_9, SERIE,
                               seletor=_jev(aponta=("r0",), sem_analise=("r5",)))
    assert cesta == {"r1", "r2", "r3", "r4", "r6"}
    assert r.coerencia["apos_jev"]["reservas_sem_prova"] == 1


def test_sem_reserva_aprovada_a_cesta_fica_menor(monkeypatch):
    _, cesta, _, _, _ = _cotar(monkeypatch, ITEM_9, SERIE,
                               seletor=_jev(aponta=("r0",), sem_analise=("r5", "r6")))
    assert cesta == {"r1", "r2", "r3", "r4"}


def test_reserva_comparavel_pela_regra_pode_entrar(monkeypatch):
    _, cesta, _, _, _ = _cotar(monkeypatch, ITEM_9, SERIE,
                               seletor=_jev(aponta=("r0",), deterministica=("r5",)))
    assert "r5" in cesta and len(cesta) == 5


def test_a_recomposicao_confere_o_atributo_de_novo():
    """Defesa em profundidade: ainda que uma reserva chegue sem prova."""
    refs = [referencia(v, f"r{i}", descricao=t, unidade="UNIDADE", normalizada=True)
            for i, (t, v) in enumerate([*SERIE[:4], ("Grampeador de mesa 23/13, 100fls", "50")])]
    escolha = estatistica.Cesta(selecionadas=refs[:4], excedentes=refs[4:])
    linhas = [{"id": r.id_externo, "fonte_id": r.fonte.id, "id_externo": r.id_externo,
               "status": s, "motivos": []}
              for r, s in zip(refs, ["manual_review", "selected", "selected", "selected",
                                     "candidate"])]
    sugestao = {"analises": [{"referencia_id": "r4", "escolha": "compatible"}]}
    _, trilha = cotacoes._recompor_apos_jev(escolha, linhas, sugestao, [],
                                            texto_item=GRAMPEADOR, rigor=True)
    assert trilha["reservas"] == 0 and trilha["reservas_sem_prova"] == 1
    assert linhas[4]["status"] == "candidate"


def test_o_caso_do_item_9_so_fica_com_grampo_provado(monkeypatch):
    refs = [("GRAMPEADOR DE MESA 100FLS", "60.29"), ("GRAMPEADOR DE MESA. CAPACIDADE 100FLS.", "46.28"),
            ("Grampeador de mesa grande 23/13, 100fls.", "65"),
            ("GRAMPEADOR DE MESA 100FLS GRAMPO 26/6", "46.9"),
            ("GRAMPEADOR DE MESA 100 FLS, GRAMPO 23/6, 23/8, 23/10, E 23/13", "63.21"),
            ("GRAMPEADOR DE MESA 100 FLS, GRAMPO 23/8", "49.15"),
            ("GRAMPEADOR DE MESA P/ GRAMPO 23/6 , 23/8 , 23/10 PARA 100FLS", "61.10")]
    _, cesta, linhas, _, _ = _cotar(monkeypatch, ITEM_9, refs)
    assert cesta == {"r4", "r5", "r6"}
    assert linhas["r2"]["status"] == "rejected" and linhas["r0"]["status"] == "manual_review"


def test_quem_esta_na_cesta_e_analisado_primeiro(monkeypatch):
    from src.precos import seletor

    vistos = []

    class Repo:
        @staticmethod
        def listar_eventos(*a, **k):
            return []

        @staticmethod
        def registrar_evento(*a, **k):
            return {}

    linhas = [{"id": f"x{i}", "status": s, "score": "0.5"} for i, s in enumerate(
        ["candidate"] * 6 + ["selected"] * 3)]
    monkeypatch.setattr(seletor, "classificar", lambda i, l, c: seletor.Analise(
        l["id"], "ambiguo", seletor.REVISAO, "", "deterministica"))
    seletor.propor({"id": "c"}, {"id": "i"}, linhas, Repo, ia_habilitada=True,
                   consultar=lambda c, i, r, repo: vistos.append(r) or {"called": True})
    assert {"x6", "x7", "x8"} <= set(vistos) and len(vistos) == 5
