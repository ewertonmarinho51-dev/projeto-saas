"""
Cesta coerente (22/12/2026, flag `precos_cesta_coerente`).

Medido em produção (caso de 210 itens, 19/12): nenhum item cotado pela
automação; a cesta das 5 primeiras da ordem técnica reprovava no CV e ia
inteira para revisão, mesmo com dezenas de elegíveis coerentes atrás dela.

O que estas provas guardam:

* sem a flag, nada muda: a cesta reprovada vai para revisão (rollback);
* com a flag, vale a combinação COERENTE de menor soma de posições na
  mesma ordem técnica — o preço só veta, não escolhe: entre duas
  coerentes, a de posições menores ganha mesmo sendo a mais CARA;
* prefere 5; só sem 5 coerentes tenta 4 e depois 3; nunca menos de 3;
* a escolha de pessoa entra no CV e nunca sai;
* nada some: quem sai da cesta fica candidata, com o motivo; quem entra
  perde o motivo do teto; a trilha registra posições e tentativas;
* sem combinação coerente, tudo fica como antes;
* suspeita sinalizada pela triagem não entra pela recomposição.

Banco falso e fontes dublês. Nada de rede nem IA.
"""

from __future__ import annotations

from decimal import Decimal

from src import db, governanca
from src.precos import cesta, cotacoes, estatistica
from src.precos import repositorio as repo
from src.precos.modelo import StatusReferencia
from tests.cotacoes_apoio import ligar_banco_falso, referencia
from tests.test_cotacoes_g2_servico import CTX, ITEM
from tests.test_cotacoes_teto5_cv import _busca, _fonte, _incluir


def _nova(monkeypatch, *, coerente: bool):
    ligar_banco_falso(monkeypatch)
    ligadas = {governanca.FLAG_TETO_AUTOMATICO}
    if coerente:
        ligadas.add(governanca.FLAG_CESTA_COERENTE)
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome in ligadas)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Cesta coerente"})
    iid = str(cotacoes.salvar_item(CTX, str(c["id"]), dict(ITEM))["id"])
    return str(c["id"]), iid


def _auto(cid, iid, valores):
    return cotacoes.pesquisar_item(CTX, cid, iid, modo="automatico",
                                   fontes=[_fonte(valores)])


def _status(iid):
    return {l["id_externo"]: l for l in repo.listar_referencias(iid)}


# o 30 na 3ª posição estraga as 5 primeiras; há coerentes logo atrás
INCOERENTE_NA_FRENTE = ["10", "10.5", "30", "9.8", "10.2", "11", "10.1"]


def test_sem_a_flag_a_cesta_reprovada_vai_para_revisao(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=False)
    r = _auto(cid, iid, INCOERENTE_NA_FRENTE)
    assert r.consideradas == 0 and r.barreira_cv["aprovada"] is False
    [evento] = _busca(cid)
    assert "coerencia" not in evento


def test_com_a_flag_vale_a_primeira_coerente_na_ordem_tecnica(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    r = _auto(cid, iid, INCOERENTE_NA_FRENTE)
    assert r.consideradas == 5 and r.barreira_cv["aprovada"] is True
    linhas = _status(iid)
    # posições (0,1,3,4,5): a menor soma sem o 30
    assert {k for k, l in linhas.items() if l["status"] == "selected"} == {
        "r0", "r1", "r3", "r4", "r5"}
    assert linhas["r2"]["status"] == "candidate"
    assert any(estatistica.MOTIVO_FORA_PELA_COERENCIA == m
               for m in linhas["r2"]["motivos"])
    # quem entrou não carrega mais o motivo do teto
    assert not any("pelo teto" in m for m in linhas["r5"]["motivos"])
    assert linhas["r6"]["status"] == "candidate"
    [evento] = _busca(cid)
    assert evento["coerencia"]["achou"] is True
    assert evento["coerencia"]["posicoes"] == [0, 1, 3, 4, 5]
    assert evento["coerencia"]["versao"] == estatistica.VERSAO_COERENCIA
    item = repo.obter_item(iid)
    assert item["preco_estimado"] is not None
    assert "barreira_cv" not in item["estatisticas"]


def test_o_preco_so_veta_a_mais_cara_de_posicoes_menores_ganha(monkeypatch):
    # duas coerentes possíveis: 100–104 nas posições 0–4 só falha pelo
    # 900 na posição 2; a de 50–53 está mais ATRÁS. Ganha a de posições
    # menores (cara), não a barata.
    cid, iid = _nova(monkeypatch, coerente=True)
    valores = ["100", "101", "900", "102", "103", "104", "50", "51", "52", "53"]
    r = _auto(cid, iid, valores)
    assert r.consideradas == 5
    sel = sorted(Decimal(l["valor_unitario_normalizado"])
                 for l in repo.listar_referencias(iid) if l["status"] == "selected")
    assert sel == [Decimal(v) for v in ("100", "101", "102", "103", "104")]


def test_sem_cinco_coerentes_tenta_quatro_e_depois_tres(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    r = _auto(cid, iid, ["10", "40", "10.4", "90", "10.2", "200"])
    assert r.consideradas == 3
    [evento] = _busca(cid)
    assert evento["coerencia"]["k"] == 3
    assert evento["coerencia"]["posicoes"] == [0, 2, 4]


def test_sem_combinacao_coerente_fica_tudo_como_antes(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    r = _auto(cid, iid, ["10", "20", "40", "80", "160", "320"])
    assert r.consideradas == 0 and r.barreira_cv["aprovada"] is False
    linhas = repo.listar_referencias(iid)
    assert cesta.consideradas(linhas) == []
    [evento] = _busca(cid)
    assert evento["coerencia"]["achou"] is False
    assert evento["coerencia"]["tentadas"] > 0


def test_escolha_de_pessoa_entra_no_cv_e_nao_sai(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    # primeira rodada sem coerência possível de 5: a pessoa inclui uma
    _auto(cid, iid, ["10", "20", "40", "80", "160", "320"])
    escolhida = next(l for l in repo.listar_referencias(iid)
                     if l["id_externo"] == "r0")
    _incluir(cid, iid, escolhida)
    # reconsulta: a pessoa (10) conta; as novas coerentes com ela entram
    r = cotacoes.pesquisar_item(
        CTX, cid, iid, modo="automatico",
        fontes=[_fonte(["30", "10.1", "9.9", "10.2", "50"], prefixo="n")])
    linhas = _status(iid)
    assert linhas["r0"]["status"] == "selected"          # nunca sai
    assert r.barreira_cv["aprovada"] is True
    novas_na_cesta = {k for k, l in linhas.items()
                      if l["status"] == "selected" and k.startswith("n")}
    assert novas_na_cesta == {"n1", "n2", "n3"}


def test_suspeita_sinalizada_nao_entra_pela_recomposicao():
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["10", "30", "10.1"])]
    exc = [referencia(v, f"e{i}", normalizada=True)
           for i, v in enumerate(["10.2", "9.9"])]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    c.sinalizar[exc[0].chave_dedupe] = object()
    assert estatistica.recompor_coerente(c, []) is True
    assert [r.id_externo for r in c.selecionadas] == ["s0", "s2", "e1"]
    assert exc[0].status != StatusReferencia.SELECIONADA


def test_trilha_conta_a_janela_e_nunca_passa_dela():
    sel = [referencia(str(10 * 2 ** i), f"s{i}", normalizada=True)
           for i in range(5)]
    exc = [referencia(str(10 * 3 ** i), f"e{i}", normalizada=True)
           for i in range(40)]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    assert estatistica.recompor_coerente(c, []) is False
    assert c.coerencia["janela"] == estatistica.JANELA_COERENCIA
    from math import comb

    n = estatistica.JANELA_COERENCIA
    assert c.coerencia["tentadas"] == comb(n, 5) + comb(n, 4) + comb(n, 3)
    # sem achar, nada mudou
    assert [r.id_externo for r in c.selecionadas] == [f"s{i}" for i in range(5)]


def test_ordem_das_combinacoes_e_soma_de_posicoes_depois_lexicografica():
    ordem = estatistica._combinacoes_por_posicao(6, 3)
    assert ordem[:8] == ((0, 1, 2), (0, 1, 3), (0, 1, 4), (0, 2, 3),
                         (0, 1, 5), (0, 2, 4), (1, 2, 3), (0, 2, 5))


def test_a_escolha_de_pessoa_e_o_que_torna_a_serie_coerente():
    # 7, 10 e 13 sozinhos têm CV de 30%; com as duas de pessoa (10 e 10),
    # 21%. Sem contar a pessoa, a recomposição não acharia nada.
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["7", "50", "10"])]
    exc = [referencia(v, f"e{i}", normalizada=True)
           for i, v in enumerate(["13", "90"])]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    assert estatistica.recompor_coerente(c, [Decimal("10"), Decimal("10")])
    assert [r.id_externo for r in c.selecionadas] == ["s0", "s2", "e0"]
    barreira = estatistica.avaliar_barreira_cv(
        [Decimal("10"), Decimal("10")], c.valores)
    assert barreira.aprovada


def test_selecionada_sinalizada_continua_na_disputa():
    # a sinalização de quem JÁ estava na cesta não a tira da recomposição
    # (a triagem decidiu mantê-la, com o alerta); só a de fora não entra
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["10", "30", "10.1"])]
    exc = [referencia("10.2", "e0", normalizada=True)]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    c.sinalizar[sel[0].chave_dedupe] = object()
    assert estatistica.recompor_coerente(c, [])
    assert [r.id_externo for r in c.selecionadas] == ["s0", "s2", "e0"]


def test_combinacao_com_preco_atipico_nao_conta_como_coerente():
    # 10, 10, 10, 14 e 10,5 passam no CV (≈15%), mas o 14 sai da faixa
    # IQR — a cesta trocaria "revisar CV" por "revisar atípico". Com 4, o
    # próprio 10,5 sai da faixa (Q3 = 10,125); vale a de 3, sem atípico.
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["10", "10", "30", "10", "14"])]
    exc = [referencia("10.5", "e0", normalizada=True)]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    assert estatistica.recompor_coerente(c, [])
    assert [r.id_externo for r in c.selecionadas] == ["s0", "s1", "s3"]
    assert c.coerencia["k"] == 3
    est = estatistica.calcular(c.valores)
    assert estatistica.detectar_anomalias(c.selecionadas, est) == []


def test_escolhas_de_pessoa_contam_no_minimo_da_cesta():
    # três de pessoa a R$ 10 deixam duas vagas: 30 e 10 reprovam, mas as
    # reservas trazem outro 10 — a cesta de 5 é coerente (revisão do #272)
    pessoa = [Decimal("10")] * 3
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["30", "10"])]
    exc = [referencia(v, f"e{i}", normalizada=True)
           for i, v in enumerate(["10", "10"])]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=list(exc))
    assert estatistica.recompor_coerente(c, pessoa)
    assert [r.id_externo for r in c.selecionadas] == ["s1", "e0"]


def test_com_tres_de_pessoa_uma_nova_basta():
    pessoa = [Decimal("10")] * 3
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["30", "10"])]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=[])
    assert estatistica.recompor_coerente(c, pessoa)
    assert [r.id_externo for r in c.selecionadas] == ["s1"]
    assert c.coerencia["k"] == 1


def test_sem_pessoa_nunca_menos_de_tres():
    sel = [referencia(v, f"s{i}", normalizada=True)
           for i, v in enumerate(["10", "30", "90"])]
    c = estatistica.Cesta(selecionadas=list(sel), excedentes=[])
    assert estatistica.recompor_coerente(c, []) is False


# ---------------------------------------------------------------------------
# Depois do Jev (TESTE de 22/12, item 9: a cesta coerente de 5 virou 3
# porque o Jev, que analisa DEPOIS de gravar, mandou 2 para revisão)
# ---------------------------------------------------------------------------
from src.precos import saneamento  # noqa: E402

SERIE_JEV = ["10", "11", "12", "13", "14", "10.5", "11.5", "12.5"]


def _jev_aponta(*ids_externos):
    def jev(cotacao, item, linhas):
        return {"analises": [
            {"referencia_id": str(l["id"]),
             "escolha": ("different_specification"
                         if l["id_externo"] in ids_externos else "compatible")}
            for l in linhas]}
    return jev


def _auto_jev(cid, iid, jev):
    return cotacoes.pesquisar_item(
        CTX, cid, iid, modo="automatico", fontes=[_fonte(SERIE_JEV)],
        seletor=jev, triagem=saneamento.POLITICA_V1)


def _na_cesta(iid):
    return sorted(l["id_externo"] for l in repo.listar_referencias(iid)
                  if l["status"] in ("selected", "warning"))


def test_sem_a_flag_o_jev_encolhe_a_cesta_como_antes(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=False)
    _auto_jev(cid, iid, _jev_aponta("r1", "r3"))
    assert _na_cesta(iid) == ["r0", "r2", "r4"]


def test_depois_do_jev_a_cesta_volta_ao_tamanho_com_reservas(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    escritas = []
    original = repo.reclassificar_referencia

    def espiao(rid, status, motivo=None, **kw):
        escritas.append((status, motivo))
        return original(rid, status, motivo, **kw)

    monkeypatch.setattr(repo, "reclassificar_referencia", espiao)
    r = _auto_jev(cid, iid, _jev_aponta("r1", "r3", "r5"))
    # o banco recebe a entrada das duas reservas, com o motivo
    assert escritas.count(("selected", cotacoes.MOTIVO_ENTROU_APOS_JEV)) == 2
    # r1 e r3 saíram pelo Jev; r5 (reserva) também foi apontada e não entra
    assert _na_cesta(iid) == ["r0", "r2", "r4", "r6", "r7"]
    linhas = {l["id_externo"]: l for l in repo.listar_referencias(iid)}
    assert linhas["r1"]["status"] == linhas["r3"]["status"] == "manual_review"
    # a reserva apontada não segue "elegível" na tela: vai para revisão
    assert linhas["r5"]["status"] == "manual_review"
    assert cotacoes.MOTIVO_ENTROU_APOS_JEV in linhas["r6"]["motivos"]
    # a barreira registrada é a da cesta que FICOU, não a de antes do Jev
    ficou = [Decimal(v) for v in ("10", "12", "14", "11.5", "12.5")]
    esperada = estatistica.avaliar_barreira_cv([], ficou).para_registro()
    assert r.barreira_cv == esperada and r.barreira_cv["aprovada"]
    [evento] = _busca(cid)
    apos = evento["coerencia"]["apos_jev"]
    assert apos["achou"] and apos["tiradas_pelo_jev"] == 2
    item = repo.obter_item(iid)
    media = sum(Decimal(v) for v in ("10", "12", "14", "11.5", "12.5")) / 5
    assert Decimal(str(item["preco_estimado"])) == media.quantize(Decimal("0.01"))


def test_jev_sem_tirar_nada_da_cesta_nao_recompoe(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    _auto_jev(cid, iid, _jev_aponta("r6"))      # só uma reserva apontada
    assert _na_cesta(iid) == ["r0", "r1", "r2", "r3", "r4"]
    [evento] = _busca(cid)
    assert "apos_jev" not in (evento.get("coerencia") or {})


def test_sem_reserva_boa_fica_o_que_o_jev_deixou(monkeypatch):
    cid, iid = _nova(monkeypatch, coerente=True)
    _auto_jev(cid, iid, _jev_aponta("r1", "r3", "r5", "r6", "r7"))
    assert _na_cesta(iid) == ["r0", "r2", "r4"]
