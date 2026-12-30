"""Provas da camada de inteligência de produtos (src/precos/inteligencia)."""
from __future__ import annotations

import inspect
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.precos.inteligencia import dicionario, grupos, memoria, plano
from src.precos.inteligencia.normalizacao import medidas, normalizar, numero, singular
from src.precos.inteligencia.nucleo import perfil
from src.precos.inteligencia.relevancia import ACEITO, REJEITADO, REVISAR, classificar, veto

RAIZ = pathlib.Path(__file__).resolve().parents[1]
BANCADA = RAIZ / "scripts/bench_inteligencia"


# --------------------------------------------------------------------- normalização
@pytest.mark.parametrize("texto, esperado", [
    ("Pct c/ 100 fls", "PACOTE COM 100 FOLHAS"),
    ("LÁPIS Nº 2", "LAPIS N 2"),
    ("ARGAMASSA AC-III", "ARGAMASSA AC3"),
    ("CP II - E - 32", "CPIIE32"),
    ("Joelho 90º", "JOELHO 90 GRAUS"),
    ("pasta A - Z", "PASTA AZ"),
])
def test_normaliza_abreviacao_acento_e_simbolo(texto, esperado):
    assert normalizar(texto) == esperado


@pytest.mark.parametrize("plural, um", [("PAPEIS", "PAPEL"), ("CARTOES", "CARTAO"),
                                        ("PASTAS", "PASTA"), ("LAPIS", "LAPIS"), ("MARRONS", "MARROM")])
def test_plural(plural, um):
    assert singular(plural) == um


def test_numero_brasileiro():
    assert numero("1.500") == 1500
    assert numero("2,20") == Decimal("2.20")
    assert numero("1 1/2") == Decimal("1.5")


def test_medidas_na_mesma_base():
    def valores(t, dimensao):
        return [m.valor for m in medidas(normalizar(t)).da(dimensao)]
    assert valores("1,10 m", "comprimento") == valores("110 cm", "comprimento") == [1100]
    assert valores("150 micras", "espessura") == valores("0,15 MM DE ESPESSURA", "comprimento")
    lado = medidas(normalizar('25 MM X 1/2'))
    assert [m.dimensao for m in lado.exigidas] == ["comprimento", "polegada"]


def test_prosa_com_virgula_nao_vira_catalogo():
    item = perfil("BUCHA DE NYLON, DIÂMETRO DO FURO 8 MM, COMPRIMENTO 40 MM, COM PARAFUSO")
    assert {m.valor for m in item.medidas.exigidas} == {8, 40}


# --------------------------------------------------------------------- dicionário
def test_toda_equivalencia_tem_evidencia_literal_no_recorte():
    feito = subprocess.run([sys.executable, "minerar_dicionario.py", "--conferir"], cwd=BANCADA,
                           capture_output=True, text=True, timeout=110)
    assert feito.returncode == 0, feito.stdout[-800:] + feito.stderr[-800:]


def test_dicionario_nao_tem_forma_em_dois_produtos_nem_par_armadilha():
    vistas = {}
    for c in dicionario.conceitos():
        assert len(c.formas) >= 2, c.id
        for forma in set(c.formas):
            assert forma not in vistas, (c.id, vistas.get(forma))
            vistas[forma] = c.id
    for armadilha in dicionario.secao("armadilhas"):
        for c in dicionario.conceitos():
            juntas = [f for f in armadilha.formas if f in c.formas]
            assert len(juntas) < 2, (armadilha.id, c.id)


def test_especie_vale_num_sentido_so():
    assert dicionario.atende("PLASTICO", frozenset({"PVC"}), frozenset())
    assert not dicionario.atende("PVC", frozenset({"PLASTICO"}), frozenset())


# --------------------------------------------------------------------- relevância
CASOS = [
    # sinônimo com evidência
    ("PASTA AZ LOMBO LARGO", "PASTA REGISTRADORA AZ LOMBO LARGO", ACEITO),
    # atributo do nome que contradiz
    ("CAP PVC, SOLDÁVEL, 25 MM, PARA ÁGUA FRIA PREDIAL", "CAP PVC ROSCAVEL 3/4 AGUA FRIA", REJEITADO),
    ("GRAMPO 26/6 GALVANIZADO", "GRAMPO 23/13 GALVANIZADO", REJEITADO),
    ("ARGAMASSA COLANTE AC 2, SACO DE 20KG", "ARGAMASSA COLANTE AC-III SACO 20 KG", REJEITADO),
    ("DISJUNTOR DIN MONOPOLAR 20 A", "DISJUNTOR DIN BIPOLAR 20A", REJEITADO),
    # o que a fonte não informa pede revisão, nunca aprova
    ("ARGAMASSA COLANTE AC 2, SACO DE 20KG", "ARGAMASSA COLANTE SACO 20 KG", REVISAR),
    ("ARGAMASSA COLANTE AC 2, SACO DE 20KG", "ARGAMASSA COLANTE AC-III 20 KG, TIPO AC-2", REVISAR),
    # medida que só a especificação informa também é essencial
    ("ETIQUETAS ADESIVAS REDONDAS. ESPECIFICAÇÃO: Medida 13mm", "ETIQUETAS ADESIVAS REDONDAS 12 MM", REVISAR),
    ("BARBANTE CRU 8 FIOS. ESPECIFICAÇÃO: rolo com 1kg", "BARBANTE CRU 8 FIOS ROLO 300 METROS", REVISAR),
    ("BARBANTE CRU 8 FIOS. ESPECIFICAÇÃO: rolo com 1kg", "BARBANTE CRU 8 FIOS ROLO 1 KG", ACEITO),
    # cor e formato declarados fora do nome
    ("PISO INTERTRAVADO DE CONCRETO, TIPO TIJOLO, 8 CM, COR AMARELO",
     "PISO INTERTRAVADO DE CONCRETO, TIPO TIJOLO, 8 CM, COR GRAFITE", REVISAR),
    ("PISO INTERTRAVADO DE CONCRETO, TIPO TIJOLO, 8 CM",
     "PISO INTERTRAVADO DE CONCRETO SEXTAVADO, 8 CM", REJEITADO),
    # a peça, o serviço e o acessório não são o produto
    ("PINCEL PARA QUADRO BRANCO AZUL", "TINTA PARA PINCEL DE QUADRO BRANCO AZUL", REJEITADO),
    ("JOELHO PVC, SOLDÁVEL, 90 GRAUS, 40MM",
     "JOELHO 90 GRAUS PVC SOLDAVEL DN 40MM, FORNECIMENTO E INSTALACAO. AF_06/2022", REJEITADO),
    ("INTERRUPTOR PARALELO 10A, 250V (APENAS MODULO)", "INTERRUPTOR PARALELO + TOMADA 2P+T 10A, 250V", REJEITADO),
    ("SACO DE LIXO 50 LITROS", "SACO DE LIXO 50 LITROS HOSPITALAR INFECTANTE", REJEITADO),
    ("GRAMPEADOR DE METAL PARA 240 FOLHAS", "GRAMPEADOR DE METAL TIPO ALICATE 240 FOLHAS", REJEITADO),
    ("PINCEL PARA QUADRO BRANCO AZUL", "PINCEL PARA QUADRO BRANCO AZUL, REFIL", REJEITADO),
    # o que o item exclui também é exigência
    ("BUCHA DE NYLON SEM ABA S8", "BUCHA DE NYLON COM ABA S8", REJEITADO),
    ("BUCHA DE NYLON COM ABA S8", "BUCHA DE NYLON SEM ABA S8", REJEITADO),
    ("BUCHA DE NYLON SEM ABA S8", "BUCHA DE NYLON SEM ABA S8", ACEITO),
    # cada "OU" é uma exigência à parte
    ("TUBO PVC 20 MM OU 25 MM, COMPRIMENTO 3 M OU 6 M", "TUBO PVC 20 MM COMPRIMENTO 1 M", REJEITADO),
    ("TUBO PVC 20 MM OU 25 MM, COMPRIMENTO 3 M OU 6 M", "TUBO PVC 25 MM COMPRIMENTO 6 M", ACEITO),
    ("ADAPTADOR PVC SOLDAVEL CURTO 25MM X 3/4", "ADAPTADOR PVC SOLDAVEL CURTO COM FLANGE 25MM X 3/4", REJEITADO),
]


@pytest.mark.parametrize("item, fonte, decisao", CASOS)
def test_decisao_tecnica(item, fonte, decisao):
    classe = classificar(item, fonte)
    assert classe.decisao == decisao, classe.motivos
    assert classe.explicacao, "toda decisão explica o porquê"


def test_rejeitado_nao_pontua_e_diz_o_motivo():
    classe = classificar("CLIPE Nº 2/0 GALVANIZADO", "CLIPE Nº 6/0 GALVANIZADO")
    assert (classe.decisao, classe.pontos) == (REJEITADO, 0)
    assert "6/0" in classe.explicacao and "2/0" in classe.explicacao


def test_todo_item_dos_lotes_aceita_o_proprio_texto(monkeypatch):
    """Descrição idêntica é o caso mais fácil que existe: falhar nela é defeito."""
    monkeypatch.syspath_prepend(str(BANCADA))
    from comum import itens
    todos = [(i.descricao, i.unidade) for i in itens()]
    for sufixo in ("_3", "_4", "_5"):
        todos += [(i["item"], i["unidade"]) for i in
                  json.loads((BANCADA / f"pares_teste{sufixo}.json").read_text("utf-8"))]
    assert len(todos) > 200
    recusados = [d[:80] for d, u in todos
                 if classificar(d, d, unidade_item=u, unidade_fonte=u).decisao != ACEITO]
    assert recusados == []


def test_preco_nao_entra_na_classificacao():
    assert set(inspect.signature(classificar).parameters) == {
        "descricao_item", "descricao_fonte", "unidade_item", "unidade_fonte", "com_motor"}
    for arquivo in (RAIZ / "src/precos/inteligencia").glob("*.py"):
        assert "valor_unitario" not in arquivo.read_text("utf-8"), arquivo.name


def test_a_resma_tem_quinhentas_folhas():
    item = "PAPEL SULFITE A4 ESPECIFICAÇÃO: 75 g/m², resma com 500 folhas"
    fonte = "PAPEL SULFITE A4 75 G/M2"
    assert classificar(item, fonte, unidade_item="RESMA", unidade_fonte="RESMA").decisao == ACEITO
    assert classificar(item, fonte + " COM 100 FOLHAS", unidade_item="RESMA").decisao != ACEITO


# --------------------------------------------------------------------- grupos
def test_grupo_errado_fica_suspeito_e_o_certo_confiavel():
    bons, suspeitos = grupos.escolher("BLOCO AUTOADESIVO 38X50", [
        ("1", "BLOCO DE CONCRETO"), ("2", "BLOCO RECADO AUTOADESIVO")])
    assert [g.codigo for g in bons] == ["2"]
    assert [g.codigo for g in suspeitos] == ["1"] and "concreto" in suspeitos[0].motivo


def test_votacao_exige_maioria():
    nome = {"a": ("9", "PASTA ARQUIVO"), "b": ("8", "PASTA EVENTOS")}.get
    assert grupos.por_votacao(["a", "a"], nome) is None
    assert grupos.por_votacao(["a", "a", "a", "b", "b", "b"], nome) is None
    assert grupos.por_votacao(["a", "a", "a", "b", None], nome).codigo == "9"


# --------------------------------------------------------------------- plano
def linha(id_, descricao):
    return {"id_externo": id_, "descricao": descricao, "unidade": "UN"}


def test_niveis_em_ordem_e_termos_no_limite():
    passos = plano.montar("BLOCO AUTOADESIVO 38X50", codigo="123", grupos=["77"],
                          vocabulario=plano.Vocabulario(["bloco"]))
    niveis = [p.nivel for p in passos]
    assert niveis == sorted(niveis) and niveis[:2] == [plano.CODIGO, plano.GRUPO]
    assert plano.SINONIMO in niveis and plano.ABERTA in niveis
    assert plano.SEMANTICA not in niveis, "sem motor injetado o nível não existe"
    assert all(len(p.termos) <= plano.MAX_TERMOS for p in passos)


def test_para_quando_os_aceitos_bastam():
    passos = [plano.Passo(plano.CODIGO, codigo="1"), plano.Passo(plano.ABERTA, ("clipe",))]
    chamados = []

    def buscar(passo):
        chamados.append(passo.nivel)
        return [linha(f"{passo.nivel}-{n}", "CLIPE Nº 2/0 GALVANIZADO") for n in range(3)]
    plano.executar("CLIPE Nº 2/0 GALVANIZADO", passos, buscar, meta=3)
    assert chamados == [plano.CODIGO]
    chamados.clear()
    plano.executar("CLIPE Nº 2/0 GALVANIZADO", passos, buscar, meta=4)
    assert chamados == [plano.CODIGO, plano.ABERTA]


def test_passo_que_falha_nao_derruba_e_fica_registrado():
    def buscar(passo):
        if passo.nivel == plano.CODIGO:
            raise TimeoutError
        return [linha("x", "CLIPE Nº 2/0 GALVANIZADO"), linha("y", "CLIPE Nº 6/0 GALVANIZADO")]
    saida = plano.executar("CLIPE Nº 2/0 GALVANIZADO", [
        plano.Passo(plano.CODIGO, codigo="1"), plano.Passo(plano.ABERTA, ("clipe",))], buscar)
    assert saida.falhas == ["código do catálogo: TimeoutError"]
    assert [c.chave for c in saida.aceitos] == ["x"]
    assert saida.candidatos[-1].classe.decisao == REJEITADO


def test_nivel_baixo_nao_aprova_por_si():
    saida = plano.executar("CLIPE Nº 2/0", [plano.Passo(plano.SEMANTICA, ("clipe",))],
                           lambda _: [linha("z", "GRAMPO 26/6")])
    assert not saida.aceitos


def test_trigrama_corrige_a_palavra_que_o_indice_nao_tem():
    v = plano.Vocabulario(["grampeador", "grampo", "barbante"])
    assert v.parecida("GRAMPEADR") == "grampeador"
    assert v.parecida("grampeador") is None and v.parecida("xylofone") is None


# --------------------------------------------------------------------- memória
ITEM, FONTE = "ARGAMASSA COLANTE AC 2, SACO DE 20KG", "ARGAMASSA COLANTE SACO 20 KG"
AGORA = datetime(2026, 12, 24, 3, tzinfo=timezone.utc)


def registro(decisao=memoria.SERVE, org="A", autor="u1", em=AGORA, fonte=FONTE):
    return memoria.Registro(org, memoria.chave_do_par(ITEM, fonte), decisao, autor, em)


def aplicar(m, fonte=FONTE):
    return m.aplicar(classificar(ITEM, fonte), ITEM, fonte)


def test_memoria_resolve_so_o_que_faltava():
    assert classificar(ITEM, FONTE).decisao == REVISAR
    saida = aplicar(memoria.Memoria("A", [registro()]))
    assert saida.decisao == ACEITO and "24/12/2026" in saida.explicacao


def test_memoria_nao_atravessa_contradicao():
    outra = "ARGAMASSA COLANTE AC-III SACO 20 KG"
    saida = aplicar(memoria.Memoria("A", [registro(fonte=outra)]), outra)
    assert saida.decisao == REJEITADO and any("revista" in m.texto for m in saida.motivos)


def test_memoria_isola_organizacoes():
    with pytest.raises(memoria.OrganizacaoErrada):
        memoria.Memoria("B", [registro(org="A")])
    assert aplicar(memoria.Memoria("B")).decisao == REVISAR


def test_memoria_revogada_deixa_de_valer_e_guarda_o_porque():
    r = registro()
    with pytest.raises(ValueError):
        r.revogar("u2", AGORA + timedelta(hours=1), " ")
    fora = r.revogar("u2", AGORA + timedelta(hours=1), "era AC-I")
    assert aplicar(memoria.Memoria("A", [fora])).decisao == REVISAR
    assert aplicar(memoria.Memoria("A", [r, fora])).decisao == REVISAR      # revogada depois
    assert aplicar(memoria.Memoria("A", [fora, r])).decisao == REVISAR      # em qualquer ordem
    assert (fora.autor, fora.revogado_por) == ("u1", "u2")
    with pytest.raises(ValueError):
        fora.revogar("u3", AGORA + timedelta(hours=2), "de novo")


def test_memoria_negativa_e_conflito():
    nao = registro(memoria.NAO_SERVE, em=AGORA + timedelta(days=1))
    assert aplicar(memoria.Memoria("A", [registro(), nao])).decisao == REJEITADO      # mudou de ideia
    outro = registro(memoria.NAO_SERVE, autor="u2")
    assert aplicar(memoria.Memoria("A", [registro(), outro])).decisao == REVISAR


def test_memoria_nao_generaliza():
    m = memoria.Memoria("A", [registro()])
    assert aplicar(m, "ARGAMASSA COLANTE PARA PISO SACO 20 KG").decisao == REVISAR


# --------------------------------------------------------------------- bancada
def test_bancada_nao_abre_o_lote_reservado():
    for arquivo in BANCADA.glob("*.py"):
        texto = arquivo.read_text("utf-8")
        assert "lote_210_val.json" not in texto, arquivo.name


def test_rotulos_cobrem_a_amostra_e_os_resultados_limpos_estao_guardados():
    for sufixo in ("", "_2", "_3", "_4"):
        pares = json.loads((BANCADA / f"pares_teste{sufixo}.json").read_text("utf-8"))
        rotulos = json.loads((BANCADA / f"rotulos_teste{sufixo}.json").read_text("utf-8"))["rotulos"]
        assert {i["id"]: len(i["pares"]) for i in pares} == {k: len(v) for k, v in rotulos.items()}
        assert set("".join(rotulos.values())) <= set("SND")


def test_aceitos_errados_na_amostra_rotulada_nao_aumentam():
    """Trava de regressão, não medida de qualidade: as regras já viram estes pares."""
    certos = errados = 0
    for sufixo in ("", "_2", "_3", "_4"):
        pares = json.loads((BANCADA / f"pares_teste{sufixo}.json").read_text("utf-8"))
        rotulos = json.loads((BANCADA / f"rotulos_teste{sufixo}.json").read_text("utf-8"))["rotulos"]
        for i in pares:
            for (texto, unidade), rotulo in zip(i["pares"], rotulos[i["id"]]):
                if classificar(i["item"], texto, unidade_item=i["unidade"],
                               unidade_fonte=unidade).decisao == ACEITO:
                    certos += rotulo == "S"
                    errados += rotulo == "N"
    assert errados <= ERRADOS and certos >= CERTOS, (certos, errados)


CERTOS, ERRADOS = 467, 21


# --- segunda rodada: causas gerais das recusas indevidas --------------------
@pytest.mark.parametrize("item, fonte, decisao", [
    # "azul ou preto": uma das duas basta, outra cor não
    ("GIZ DE CERA ESTACA, cor azul ou preto, caixa com 12", "GIZ DE CERA ESTACA PRETA CAIXA COM 12", ACEITO),
    ("GIZ DE CERA ESTACA, cor azul ou preto, caixa com 12", "GIZ DE CERA ESTACA VERDE CAIXA COM 12", REJEITADO),
    # dois apóstrofos são polegada
    ("CAIXA DE LUZ PVC 4\" X 2\"", "CAIXA DE LUZ PVC 4'' X 2''", ACEITO),
    ("CAIXA DE LUZ PVC 4\" X 2\"", "CAIXA DE LUZ PVC 4'' X 4''", REVISAR),
    # a letra da dimensão colada no número
    ("LAJOTA DE CONCRETO 25X25CM E 8CM", "LAJOTA DE CONCRETO 25X25CM E8CM", ACEITO),
    # dois nomes para o mesmo produto: não prova, mas também não contradiz
    ("PILHA - BATERIA ALCALINA 12V", "BATERIA ALCALINA 12V", REVISAR),
    # …desde que tudo que distingue o outro esteja escrito
    ("PILHA - BATERIA ALCALINA 12V", "BATERIA AUTOMOTIVA 12V", REJEITADO),
    ("BATERIA ALCALINA 12V", "LANTERNA DE LED PARA CAMPING COM BATERIA ALCALINA 12V", REJEITADO),
])
def test_causas_gerais_da_segunda_rodada(item, fonte, decisao):
    classe = classificar(item, fonte)
    assert classe.decisao == decisao, classe


def test_veto_so_do_que_a_fonte_contradiz():
    item = "ENVELOPE SACO KRAFT 229X324MM 80G"
    assert veto(item, "ENVELOPE SACO KRAFT 229X324MM 80G") is None
    # falta informação: revisar, nunca tirar
    assert classificar(item, "ENVELOPE SACO KRAFT 229X324MM").decisao == REVISAR
    assert veto(item, "ENVELOPE SACO KRAFT 229X324MM") is None
    motivo = veto(item, "ENVELOPE SACO KRAFT 114X162MM 80G")
    assert motivo.efeito == "contradiz" and motivo.atributo == "comprimento"


def test_sem_o_motor_as_barreiras_dele_nao_rodam(monkeypatch):
    from src.precos.inteligencia import relevancia
    chamadas = []
    monkeypatch.setattr(relevancia, "_barreiras", lambda *a: chamadas.append(a))
    par = ("CANETA ESFEROGRAFICA AZUL", "CANETA ESFEROGRAFICA AZUL")
    veto(*par)
    assert not chamadas
    classificar(*par)
    assert len(chamadas) == 1


def test_veto_nos_pares_rotulados():
    """Tira erro do que o motor de hoje aceita quase sem tirar acerto."""
    conta = {"S": [0, 0], "N": [0, 0]}
    for sufixo in ("", "_2", "_3", "_4"):
        rotulos = json.loads((BANCADA / f"rotulos_teste{sufixo}.json").read_text("utf-8"))["rotulos"]
        for i in json.loads((BANCADA / f"pares_teste{sufixo}.json").read_text("utf-8")):
            for (texto, unidade), rotulo in zip(i["pares"], rotulos[i["id"]]):
                if rotulo in conta:
                    fora = veto(i["item"], texto, unidade_item=i["unidade"], unidade_fonte=unidade)
                    conta[rotulo][bool(fora)] += 1
    ficam, saem = conta["S"]
    assert saem <= 0.03 * (ficam + saem), conta
    assert conta["N"][1] >= 0.7 * sum(conta["N"]), conta


@pytest.mark.parametrize("item, fonte, vetado", [
    ("LUVA CORRER ESGOTO PVC 100 MM", "LUVA DE CORRER PVC PARA ESGOTO 100 MM", False),
    ("LUVA PVC ESGOTO 100 MM", "LUVA DE CORRER PVC PARA ESGOTO 100 MM", True),
    # o catálogo usa um campo só para as duas redes
    ("CURVA 90 PVC SOLDAVEL 32 MM AGUA FRIA",
     "CURVA 90 PVC SOLDAVEL 32 MM, APLICACAO: REDE HIDRAULICA E ESGOTO", False),
    ("CURVA 90 PVC SOLDAVEL 32 MM AGUA FRIA", "CURVA 90 PVC 32 MM PARA ESGOTO", True),
    ("CURVA PVC SOLDAVEL 32 MM", "CURVA PVC SOLDAVEL 32 MM, BITOLA LADO ROSCAVEL: NAO APLICAVEL", False),
    ("CURVA PVC SOLDAVEL 32 MM", "CURVA PVC ROSCAVEL 32 MM", True),
    ("BROCA DIAMANTADA NUMERACAO AMERICANA 2200", "BROCA DIAMANTADA NUMERACAO AMERICANA: 2200", False),
    ("BROCA DIAMANTADA NUMERACAO AMERICANA 2200", "BROCA DIAMANTADA NUMERACAO AMERICANA: 2214", True),
])
def test_vetos_errados_que_a_rodada_5_mostrou(item, fonte, vetado):
    assert bool(veto(item, fonte)) is vetado, classificar(item, fonte)
