"""
Importação nacional (Compras.gov em lote + fila durável), sem rede:
paginação inteira ou parcial, mesma conferência e mesma chave do PNCP,
queda e retomada sem duplicar, 429 com Retry-After, reserva exclusiva
entre processos, pausa, líder único.
"""
from __future__ import annotations

import json
import threading
import urllib.parse
from datetime import date, datetime, timedelta, timezone

import pytest

from src.precos import pncp_indice
from src.precos import pncp_integral as pi

DIA = date(2026, 10, 29)


def _resultado(controle, item, seq=1, valor=100.0, qtd=2.0, pj=True, **extra):
    id_compra = controle.replace("-", "")[:17].ljust(17, "0")
    return {"idCompraItem": f"{id_compra}{item:05d}", "idContratacaoPNCP": controle,
            "numeroItemPncp": item, "sequencialResultado": seq,
            "niFornecedor": "10498974000109" if pj else "12345678901",
            "tipoPessoa": "PJ" if pj else "PF",
            "nomeRazaoSocialFornecedor": "EMPRESA LTDA" if pj else "FULANO DE TAL",
            "quantidadeHomologada": qtd, "valorUnitarioHomologado": valor,
            "valorTotalHomologado": valor * qtd, "percentualDesconto": 0,
            "situacaoCompraItemResultadoId": 1, "situacaoCompraItemResultadoNome": "Informado",
            "dataResultadoPncp": "2026-10-29T00:00:00", "dataCancelamentoPncp": None,
            "moedaEstrangeiraId": None, **extra}


def _contratacao(controle):
    return {"numeroControlePNCP": controle, "anoCompraPncp": 2026, "sequencialCompraPncp": 1,
            "orgaoEntidadeCnpj": controle[:14], "orgaoEntidadeRazaoSocial": "PREFEITURA X",
            "unidadeOrgaoUfSigla": "PA", "unidadeOrgaoMunicipioNome": "Belém",
            "modalidadeIdPncp": 6, "modalidadeNome": "Pregão - Eletrônico",
            "dataPublicacaoPncp": "2026-10-01T00:00:00", "situacaoCompraNomePncp": "Divulgada"}


def _item(numero, descricao="CANETA ESFEROGRAFICA AZUL", criterio="Menor preço", situacao="2"):
    return {"numeroItemPncp": numero, "descricaoResumida": descricao, "unidadeMedida": "UN",
            "quantidade": 2.0, "materialOuServico": "M", "criterioJulgamentoNome": criterio,
            "situacaoCompraItem": situacao, "situacaoCompraItemNome": "Homologado"}


class Fonte:
    """Dados Abertos falsos: dia paginado, contratações e itens por id."""

    def __init__(self, resultados, contratacoes, itens, *, pagina=2, falhas=None,
                 corta_pagina=None):
        self.resultados, self.contratacoes, self.itens = resultados, contratacoes, itens
        self.pagina, self.falhas = pagina, list(falhas or [])
        self.corta_pagina = corta_pagina
        self.urls: list[str] = []

    def __call__(self, url):
        self.urls.append(url)
        if self.falhas:
            status, cab = self.falhas.pop(0)
            return status, cab, b""
        partes = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(partes.query))
        rota = partes.path.rsplit("/", 1)[-1]
        if rota.startswith("3_"):
            n = int(q["pagina"])
            ini = (n - 1) * self.pagina
            fatia = self.resultados[ini:ini + self.pagina]
            if self.corta_pagina == n:
                fatia = []
            restantes = max(0, -(-len(self.resultados) // self.pagina) - n)
            corpo = {"resultado": fatia, "totalRegistros": len(self.resultados),
                     "paginasRestantes": restantes}
        elif rota.startswith("1.1_"):
            corpo = {"resultado": [self.contratacoes[q["codigo"]]], "totalRegistros": 1}
        else:
            itens = self.itens[q["codigo"]]
            corpo = {"resultado": itens, "totalRegistros": len(itens)}
        return 200, {}, json.dumps(corpo).encode()


def _cenario(**kw):
    c1, c2 = "11111111000111-1-000001/2026", "22222222000122-1-000002/2026"
    ids = {c: c.replace("-", "")[:17].ljust(17, "0") for c in (c1, c2)}
    resultados = [_resultado(c1, 1), _resultado(c1, 2, valor=50.0),
                  _resultado(c2, 1, pj=False), _resultado(c2, 2)]
    contratacoes = {ids[c]: _contratacao(c) for c in (c1, c2)}
    itens = {ids[c1]: [_item(1), _item(2, descricao="PAPEL A4 75G")],
             ids[c2]: [_item(1, descricao="CADERNO 96 FOLHAS"),
                       _item(2, descricao="OLEO DIESEL S10", criterio="Maior desconto")]}
    fonte = Fonte(resultados, contratacoes, itens, **kw)
    lim = pi.Limitador(1000, dormir=lambda s: None)
    return fonte, pi.ComprasGovLote(pi.ClienteHttp(lim, abrir=fonte))


def test_dia_inteiro_passa_pela_mesma_conferencia_do_pncp():
    fonte, lote = _cenario()
    armazem = pncp_indice.ArmazemEmMemoria()
    totais = pi.importar_dia(lote, armazem, DIA)
    assert totais.resultados == 4 and totais.contratacoes == 2
    # julgamento por desconto recusado pela regra do índice
    assert totais.gravadas == 3
    assert totais.recusadas == {pncp_indice.CRITERIO_MAIOR_DESCONTO: 1}
    # pessoa física entra SEM nome nem documento (mesma regra do PNCP)
    pf = armazem.resultados["22222222000122-1-000002/2026#1#1"]
    assert pf["fornecedor_cnpj"] is None
    assert "FULANO" not in json.dumps(pf, ensure_ascii=False)
    chaves = set(armazem.resultados)
    assert "11111111000111-1-000001/2026#1#1" in chaves      # a chave do PNCP
    linha = armazem.resultados["11111111000111-1-000001/2026#1#1"]
    assert linha["plataforma"] == "Compras.gov.br" and linha["uf"] == "PA"
    assert linha["valor_unitario"].startswith("100")
    # um cabeçalho e uma lista de itens por contratação, não por item
    assert sum("/1.1_" in u for u in fonte.urls) == 2
    assert sum("/2.1_" in u for u in fonte.urls) == 2


def test_pagina_faltando_grava_o_lido_e_registra_a_falta():
    # medido em produção (14/11/2026): 9.599 de 9.695 descartava o dia INTEIRO
    fonte, lote = _cenario(corta_pagina=2)
    armazem = pncp_indice.ArmazemEmMemoria()
    totais = pi.importar_dia(lote, armazem, DIA)
    assert totais.declarados == 4 and totais.resultados == 2 and totais.faltantes == 2
    assert totais.gravadas == 2 and len(armazem.resultados) == 2
    # tentou de novo antes de desistir (paginação instável na fonte)
    # só a página curta é relida, até as passadas acabarem
    assert sum("/3_" in u for u in fonte.urls) == 2 + (pi.PASSADAS_DO_DIA - 1)


def test_segunda_passada_completa_a_uniao():
    fonte, lote = _cenario()
    chamadas = {"n": 0}
    original = fonte.__call__

    def instavel(url):
        if "/3_" in url:
            chamadas["n"] += 1
            if chamadas["n"] == 2:          # 1ª passada perde a página 2
                fonte.corta_pagina = 2
                resposta = original(url)
                fonte.corta_pagina = None
                return resposta
        return original(url)
    lote.http._abrir = instavel
    unicas, declarado, recebidas = lote.resultados_do_dia(DIA)
    assert len(unicas) == declarado == recebidas == 4   # a página curta foi trocada


def test_reimportar_o_mesmo_dia_nao_duplica():
    _, lote = _cenario()
    armazem = pncp_indice.ArmazemEmMemoria()
    pi.importar_dia(lote, armazem, DIA)
    antes = dict(armazem.resultados)
    _, lote2 = _cenario()
    pi.importar_dia(lote2, armazem, DIA)        # queda depois de gravar, antes do ack
    assert set(armazem.resultados) == set(antes)


def test_429_com_retry_after_e_respeitado_pelo_host():
    esperas = []
    relogio = [0.0]
    lim = pi.Limitador(1.0, relogio=lambda: relogio[0], dormir=esperas.append)
    http = pi.ClienteHttp(lim, abrir=lambda url: (429, {"Retry-After": "120"}, b""))
    with pytest.raises(pi.FalhaTransitoria) as erro:
        http.json("https://dadosabertos.compras.gov.br/x")
    assert erro.value.espera_s == 120
    lim.aguardar("dadosabertos.compras.gov.br")
    assert esperas and esperas[-1] >= 119


@pytest.mark.parametrize("status", [500, 503])
def test_5xx_e_transitorio_e_desacelera(status):
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    http = pi.ClienteHttp(lim, abrir=lambda url: (status, {}, b""))
    with pytest.raises(pi.FalhaTransitoria):
        http.json("https://h/x")
    assert lim.intervalo("h") > lim.base


def test_json_invalido_e_transitorio_nao_vazio():
    http = pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                          abrir=lambda url: (200, {}, b"<html>manutencao</html>"))
    with pytest.raises(pi.FalhaTransitoria):
        http.json("https://h/x")


# ---------------------------------------------------------------------------
# Fila e execução
# ---------------------------------------------------------------------------
def _fila_com(dias):
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "comprasgov_lote", "particao": d.isoformat(),
                 "prioridade": i} for i, d in enumerate(dias)])
    return fila


def test_dia_recente_lido_volta_pendente_para_revisita_com_a_leitura_registrada():
    # a 0045 nunca reentrega `concluida` (revisão de 13/11/2026): o que
    # precisa ser relido é confirmado `pendente` com data futura
    _, lote = _cenario()
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    estado = pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(), fila=fila)
    gravada = fila.tarefas[0]
    assert estado == "pendente" and gravada["totais"]["gravadas"] == 3
    assert gravada["checkpoint"]["lido_em"] and gravada["checkpoint"]["leituras"] == 1
    assert gravada["proxima_em"] > datetime.now(timezone.utc) + timedelta(days=6)
    assert fila.reservar("w", ["comprasgov_lote"], 1, 60) == []   # só depois da data


def test_dia_historico_lido_e_final_e_nao_volta():
    _, lote = _cenario()
    velho = date.today() - timedelta(days=500)
    fila = _fila_com([velho])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "concluida"
    fila.tarefas[0]["proxima_em"] = datetime.now(timezone.utc) - timedelta(days=1)
    assert fila.reservar("w", ["comprasgov_lote"], 1, 60) == []


def test_confirmacao_recusada_e_contada_nao_silenciosa():
    _, lote = _cenario()
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    fila.tarefas[0]["token"] = "outro-dono"           # lease perdido no meio
    antes = pi.CONFIRMACOES_RECUSADAS[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "confirmacao_recusada"
    assert pi.CONFIRMACOES_RECUSADAS[0] == antes + 1


def test_falha_transitoria_volta_para_a_fila_com_espera():
    _, lote = _cenario(falhas=[(503, {}, )] * 1)
    lote.http._abrir = lambda url: (503, {}, b"")
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "pendente"
    assert fila.tarefas[0]["proxima_em"] > datetime.now(timezone.utc)
    assert "503" in fila.tarefas[0]["erro"]


def test_falta_do_dia_fica_parcial_nunca_falha_e_volta_cada_vez_mais_tarde():
    # 03/12/2026, decisão do dono: a fração ausente não derruba o dia nem o
    # declara completo — `parcial`, com espera crescente e sem fim em `falha`
    _, lote = _cenario(corta_pagina=2)
    fila = _fila_com([DIA])
    esperas = []
    for n in range(1, pi.RECUPERACOES_MAX + 3):
        fila.tarefas[0].update(proxima_em=datetime.now(timezone.utc))
        tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
        _, lote = _cenario(corta_pagina=2)
        assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                           fila=fila) == "parcial"
        gravada = fila.tarefas[0]
        assert gravada["checkpoint"]["recuperacoes"] == n
        esperas.append(gravada["proxima_em"] - datetime.now(timezone.utc))
    assert gravada["tentativas"] > pi.TENTATIVAS_MAX
    assert all(a < b for a, b in zip(esperas[:3], esperas[1:4]))      # cresce
    assert esperas[0] > timedelta(hours=5)              # nunca volta em minutos
    assert esperas[-1] > timedelta(days=29)            # esgotada: 30 dias, ainda parcial
    t = gravada["totais"]
    assert (t["esperados"], t["recebidos"], t["validados"], t["faltantes"]) == (4, 2, 2, 2)
    assert t["cobertura"] == 0.5 and "faltaram 2 de 4" in gravada["erro"]


def _cenario_compra_faltando(**kw):
    """Dia completo na paginação, mas a 2ª compra sem cabeçalho na fonte."""
    fonte, lote = _cenario(**kw)
    c2 = "22222222000122-1-000002/2026".replace("-", "")[:17].ljust(17, "0")
    guardada = fonte.contratacoes.pop(c2)
    original = fonte.__call__

    def abrir(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "/1.1_" in url and q.get("codigo") == c2 and c2 not in fonte.contratacoes:
            fonte.urls.append(url)
            return 200, {}, json.dumps({"resultado": [], "totalRegistros": 0}).encode()
        return original(url)
    lote.http._abrir = abrir
    return fonte, lote, c2, guardada


def test_compra_que_falta_e_recuperada_sozinha_sem_reler_o_dia():
    fonte, lote, c2, guardada = _cenario_compra_faltando()
    fila = _fila_com([DIA])
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila) == "parcial"
    gravada = fila.tarefas[0]
    assert set(gravada["checkpoint"]["recuperar"]) == {c2}
    assert gravada["checkpoint"]["modo"] == pi.MODO_RECUPERACAO
    assert gravada["totais"]["compras_faltantes"][c2].startswith("cabecalho")
    # pessoa física não fica no checkpoint (nem nome nem documento)
    assert "FULANO" not in json.dumps(gravada["checkpoint"]) \
        and "12345678901" not in json.dumps(gravada["checkpoint"])
    assert len(armazem.resultados) == 2                    # o válido do dia está gravado
    # a fonte volta a ter o cabeçalho: a recuperação lê SÓ essa compra
    fonte.contratacoes[c2] = guardada
    fonte.urls.clear()
    gravada["proxima_em"] = datetime.now(timezone.utc)
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    lote._contratacoes.clear()
    lote._itens.clear()
    estado = pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila)
    assert estado == "pendente"                       # dia recente: revisita por idade
    assert not any("/3_" in u for u in fonte.urls)    # o dia NÃO foi relido
    assert sum("/1.1_" in u for u in fonte.urls) == 1
    gravada = fila.tarefas[0]
    assert "recuperar" not in gravada["checkpoint"] and gravada["erro"] == ""
    t = gravada["totais"]
    assert t["faltantes"] == 0 and t["recuperadas"] == 2 and t["cobertura"] == 1.0
    assert t["declarados"] == 4                       # os totais do DIA continuam
    assert len(armazem.resultados) == 3               # PF entra; desconto segue recusado


def test_400_numa_compra_nao_trava_o_dia_e_nao_e_repetido_em_minutos():
    # 03/12/2026: o mesmo 400 numa compra fazia o dia 2026-08-06 voltar 7 vezes
    fonte, lote = _cenario()
    c2 = "22222222000122-1-000002/2026".replace("-", "")[:17].ljust(17, "0")
    original = fonte.__call__

    def abrir(url):
        if "/1.1_" in url and c2 in url:
            fonte.urls.append(url)
            return 400, {}, b'{"message":"codigo invalido"}'
        return original(url)
    lote.http._abrir = abrir
    fila = _fila_com([DIA])
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila) == "parcial"
    gravada = fila.tarefas[0]
    assert len(armazem.resultados) == 2                     # a outra compra entrou
    motivo = gravada["totais"]["compras_faltantes"][c2]
    assert "400" in motivo and "codigo invalido" in motivo  # o corpo vai junto
    assert sum("/1.1_" in u and c2 in u for u in fonte.urls) == 1   # sem repetir na hora
    assert gravada["proxima_em"] - datetime.now(timezone.utc) > timedelta(hours=5)


def test_429_em_serie_nunca_vira_falha():
    _, lote = _cenario()
    lote.http._abrir = lambda url: (429, {"Retry-After": "1"}, b"")
    fila = _fila_com([DIA])
    fila.tarefas[0]["tentativas"] = pi.TENTATIVAS_MAX + 3
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "pendente"
    assert "429" in fila.tarefas[0]["erro"]


def test_queda_no_meio_nao_perde_a_falta_vista_antes():
    # c1 ok, c2 sem cabeçalho (falta), c3 com a fonte fora do ar (a leitura cai)
    fonte, lote, c2, _ = _cenario_compra_faltando()
    c3 = "33333333000133-1-000003/2026"
    id3 = c3.replace("-", "")[:17].ljust(17, "0")
    fonte.resultados.append(_resultado(c3, 1))
    fonte.contratacoes[id3], fonte.itens[id3] = _contratacao(c3), [_item(1)]
    anterior = lote.http._abrir

    def abrir(url):
        if id3 in url:
            return 503, {}, b""
        return anterior(url)
    lote.http._abrir = abrir
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "pendente"
    ck = fila.tarefas[0]["checkpoint"]
    assert set(ck["recuperar"]) == {c2}            # a falta de c2 foi junto com a queda
    # a retomada (pula c1 e c2) junta a falta guardada à da nova leitura
    lote.http._abrir = anterior
    fila.tarefas[0]["proxima_em"] = datetime.now(timezone.utc)
    ck["compra_feita_ate"] = sorted([c2, "1"])[-1]
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(), fila=fila)
    assert c2 in fila.tarefas[0]["checkpoint"]["recuperar"]


def test_compras_gov_nao_dobra_o_ritmo_de_madrugada(monkeypatch):
    fila = pi.FilaEmMemoria()
    fila.ctl["req_por_s"] = 1.0
    reg = pi.Regulador(fila, concorrencia=3, agora=lambda: datetime(2026, 12, 3, 5, 0,
                                                                     tzinfo=timezone.utc))
    assert reg.fator_de_ritmo() == 2.0                       # madrugada em Belém
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    servicos = pi.montar_pistas(fila, pncp_indice.ArmazemEmMemoria(), lim, dono="d",
                                campanha=None, req_por_s_lote=2.0, concorrencia=3,
                                regulador=reg)
    for s in servicos:
        s.passo()
    assert lim.intervalo("dadosabertos.compras.gov.br") == pytest.approx(1 / 2.0)
    assert lim.intervalo("pncp.gov.br") == pytest.approx(1 / 2.0)   # PNCP: 1 × 2


def test_tres_grupos_de_executores_com_orcamento_do_host_compartilhado():
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    servicos = pi.montar_pistas(pi.FilaEmMemoria(), pncp_indice.ArmazemEmMemoria(), lim,
                                dono="d", campanha="c", req_por_s_lote=2.0, concorrencia=10)
    por_pista = {}
    for s in servicos:
        por_pista.setdefault(tuple(s.fontes), []).append(s)
    assert {k: len(v) for k, v in por_pista.items()} == {
        ("comprasgov_lote",): 3, ("pncp_contratacao",): 10, ("pncp_descoberta",): 4}
    # a API de consulta leva ~35 s por página: 4 executores escondem a
    # latência, mas o teto da PISTA segue 0,5 req/s (dividido entre eles)
    tetos = [s.teto_req_por_s for s in por_pista[("pncp_descoberta",)]]
    assert sum(tetos) == pytest.approx(pi.DESCOBERTA_REQ_POR_S)
    assert {id(s._http()[0].limitador) for s in servicos} == {id(lim)}   # um orçamento


def test_descoberta_respeita_o_proprio_teto():
    portal = PortalPncp([_contr_pncp(f"1111111100011{i}-1-00000{i}/2026") for i in range(4)],
                        {}, {}, pagina=1)
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_descoberta", "particao": "6:2026-10-29"}])
    dormidas = []
    relogio = [0.0]
    s = pi.Servico(fila=fila, lote=None, armazem=pncp_indice.ArmazemEmMemoria(),
                   pncp=_pncp(portal), fontes_da_pista=("pncp_descoberta",),
                   teto_req_por_s=0.5, dormir=dormidas.append, relogio=lambda: relogio[0])
    assert s.passo() == 1
    chamadas = s.pncp.http.chamadas
    assert chamadas >= 4 and dormidas and dormidas[-1] == pytest.approx(chamadas / 0.5)


def test_contratacao_sem_item_homologado_nao_pede_a_contagem():
    controle = "17935388000115-1-000108/2026"
    portal = PortalPncp([], [{"numeroItem": 1, "situacaoCompraItem": 1, "descricao": "X"}], {})
    pncp = _pncp(portal)
    del controle
    itens = pncp.itens("17935388000115", 2026, 108)
    assert len(itens) == 1
    assert not any(u.endswith("/quantidade") for u in portal.urls)


def test_dois_processos_nunca_recebem_a_mesma_tarefa():
    fila = _fila_com([DIA - timedelta(days=i) for i in range(200)])
    pegas: list[int] = []
    trava = threading.Lock()

    def trabalhador(nome):
        while True:
            lote = fila.reservar(nome, ["comprasgov_lote"], 3, 60)
            if not lote:
                return
            with trava:
                pegas.extend(t["id"] for t in lote)

    threads = [threading.Thread(target=trabalhador, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(pegas) == 200 and len(set(pegas)) == 200


def test_queda_com_lease_vencido_reentrega_e_o_dono_antigo_nao_confirma():
    fila = _fila_com([DIA])
    velha = fila.reservar("w1", ["comprasgov_lote"], 1, 60)[0]
    fila.tarefas[0]["lease_ate"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    nova = fila.reservar("w2", ["comprasgov_lote"], 1, 60)[0]
    assert nova["token"] != velha["token"]
    assert fila.concluir(velha, "concluida") is False
    assert fila.concluir(nova, "concluida") is True


def test_pausa_e_lider_unico():
    _, lote = _cenario()
    fila = _fila_com([DIA])
    a = pi.Servico(fila=fila, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(), dono="a")
    b = pi.Servico(fila=fila, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(), dono="b")
    fila.ajustar_controle(pausado=True)
    assert a.passo() == 0
    fila.ajustar_controle(pausado=False)
    assert a.passo() == 1          # a é o líder
    fila.criar([{"campanha": "c", "fonte": "comprasgov_lote", "particao": "2026-10-28"}])
    assert b.passo() == 0          # b não escreve enquanto a lidera


def test_plano_poe_o_ano_da_cotacao_na_frente_do_historico():
    tarefas = pi.plano_comprasgov("c", ate=date(2026, 11, 12), desde=date(2025, 1, 1))
    recentes = [t for t in tarefas if t["faixa"] == "recente"]
    historicas = [t for t in tarefas if t["faixa"] == "historico"]
    assert len(recentes) == 365 and historicas
    assert recentes[0]["particao"] == "2026-11-12"   # o mais novo primeiro
    # orçamento por faixa: o histórico entra intercalado (1 a cada 4
    # recentes), nunca inteiro depois do ano — e o ano ainda vai na frente
    ordem = sorted(tarefas, key=lambda t: t["prioridade"])
    primeiras = [t["faixa"] for t in ordem[:50]]
    assert primeiras.count("historico") >= 10 and primeiras.count("recente") >= 35
    assert ordem[0]["faixa"] == "recente"
    assert len({t["particao"] for t in tarefas}) == len(tarefas)


def test_reabrir_falhas_nao_reseta_o_resto():
    fila = _fila_com([DIA, DIA - timedelta(days=1)])
    fila.tarefas[0]["estado"] = "falha"
    fila.tarefas[1]["estado"] = "concluida"
    fila.tarefas[0]["tentativas"] = pi.TENTATIVAS_MAX
    assert fila.reabrir(None, ["falha"], None) == 1
    assert [t["estado"] for t in fila.tarefas] == ["pendente", "concluida"]
    assert fila.tarefas[0]["tentativas"] == 0          # não cai em falha de novo


def test_reabrir_sem_filtro_exige_todas(capsys):
    assert pi.main(["retry-failed"]) == 2
    assert "--todas" in capsys.readouterr().out


def test_relatorio_por_fonte_e_faixa():
    linhas = [{"fonte": "comprasgov_lote", "faixa": "recente", "estado": "concluida",
               "totais": {"resultados": 10, "gravadas": 7, "chamadas": 30}},
              {"fonte": "comprasgov_lote", "faixa": "recente", "estado": "pendente",
               "totais": {}}]
    linhas[0]["totais"].update(inseridas=5, atualizadas=2, recusadas={"x": 3},
                               tempos={"requisicao_s": 1.5, "gravacao_s": 0.5})
    r = pi.relatorio(linhas)["comprasgov_lote/recente"]
    assert r["total"] == 2 and r["estados"] == {"concluida": 1, "pendente": 1}
    assert (r["resultados"], r["gravadas"], r["chamadas"]) == (10, 7, 30)
    assert (r["inseridas"], r["atualizadas"]) == (5, 2)
    assert r["recusadas"] == {"x": 3} and r["tempos"]["requisicao_s"] == 1.5


# ---------------------------------------------------------------------------
# PNCP item a item
# ---------------------------------------------------------------------------
def _contr_pncp(controle, usuario="BLL Compras"):
    cnpj, _, resto = controle.partition("-1-")
    seq, _, ano = resto.partition("/")
    return {"numeroControlePNCP": controle, "usuarioNome": usuario, "modalidadeId": 6,
            "modalidadeNome": "Pregão - Eletrônico", "anoCompra": int(ano),
            "sequencialCompra": int(seq), "dataPublicacaoPncp": "2026-10-29T10:00:00",
            "orgaoEntidade": {"cnpj": cnpj, "razaoSocial": "MUNICIPIO DE CAREACU"},
            "unidadeOrgao": {"ufSigla": "MG", "municipioNome": "Careaçu"}}


class PortalPncp:
    """PNCP falso: publicação paginada, itens e resultados por item."""

    def __init__(self, contratacoes, itens, resultados, *, pagina=2, total=None,
                 quantidade=None):
        self.contratacoes, self.itens, self.resultados = contratacoes, itens, resultados
        self.pagina, self.total, self.quantidade = pagina, total, quantidade
        self.urls: list[str] = []

    def __call__(self, url):
        self.urls.append(url)
        partes = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(partes.query))
        if "/contratacoes/publicacao" in partes.path or "/contratacoes/atualizacao" in partes.path:
            n = int(q["pagina"])
            fatia = self.contratacoes[(n - 1) * self.pagina:n * self.pagina]
            restantes = max(0, -(-len(self.contratacoes) // self.pagina) - n)
            corpo = {"data": fatia, "totalRegistros": self.total or len(self.contratacoes),
                     "paginasRestantes": restantes}
        elif partes.path.endswith("/itens/quantidade"):
            corpo = self.quantidade if self.quantidade is not None else len(self.itens)
        elif partes.path.endswith("/itens"):
            corpo = self.itens if q.get("pagina") == "1" else []
        else:
            numero = int(partes.path.split("/itens/")[1].split("/")[0])
            corpo = self.resultados.get(numero, [])
        return 200, {}, json.dumps(corpo).encode()


def _pncp(portal):
    return pi.PncpItemAItem(pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                                           abrir=portal))


def test_descoberta_enfileira_so_o_que_nao_vem_em_lote():
    contratacoes = [_contr_pncp("17935388000115-1-000108/2026"),
                    _contr_pncp("11415535000140-1-000008/2026"),
                    _contr_pncp("00038174000143-1-000438/2026", usuario="Compras.gov.br")]
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_descoberta", "particao": "6:2026-10-29"}])
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    totais = pi.executar_descoberta(tarefa, pncp=_pncp(PortalPncp(contratacoes, [], {})),
                                    fila=fila)
    assert totais["contratacoes"] == 3 and totais["comprasgov"] == 1
    assert totais["enfileiradas"] == 2
    novas = [t for t in fila.tarefas if t["fonte"] == "pncp_contratacao"]
    assert {t["particao"] for t in novas} == {"17935388000115-1-000108/2026",
                                              "11415535000140-1-000008/2026"}
    assert novas[0]["checkpoint"]["cabecalho"]["unidadeOrgao"]["ufSigla"] == "MG"


def test_descoberta_com_menos_que_o_declarado_e_parcial():
    contratacoes = [_contr_pncp("17935388000115-1-000108/2026")]
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_descoberta", "particao": "6:2026-10-29"}])
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    with pytest.raises(pi.RespostaParcial):
        pi.executar_descoberta(tarefa, pncp=_pncp(PortalPncp(contratacoes, [], {}, total=5)),
                               fila=fila)


def _careacu():
    item = {"numeroItem": 2, "descricao": "ANALISADOR BIOQUÍMICO SEMIAUTOMÁTICO",
            "unidadeMedida": "UN", "quantidade": 1, "situacaoCompraItem": 2,
            "criterioJulgamentoNome": "Menor preço", "materialOuServico": "M"}
    nao = {**item, "numeroItem": 1, "situacaoCompraItem": 1, "descricao": "AGITADOR"}
    resultado = {"numeroItem": 2, "sequencialResultado": 1, "niFornecedor": "34700478000146",
                 "tipoPessoa": "PJ", "nomeRazaoSocialFornecedor": "AGNUS BRASIL",
                 "quantidadeHomologada": 1, "valorUnitarioHomologado": 12300.0,
                 "valorTotalHomologado": 12300.0, "dataResultado": "2026-10-29"}
    return [nao, item], {2: [resultado]}


def test_contratacao_le_todos_os_itens_e_so_resultado_homologado():
    itens, resultados = _careacu()
    portal = PortalPncp([], itens, resultados)
    fila = pi.FilaEmMemoria()
    controle = "17935388000115-1-000108/2026"
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": controle,
                 "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(
                     _contr_pncp(controle))}}])
    tarefa = fila.reservar("w", ["pncp_contratacao"], 1, 60)[0]
    armazem = pncp_indice.ArmazemEmMemoria()
    # um item ainda sem homologação: volta para revisita, com a leitura feita
    assert pi.executar(tarefa, lote=None, armazem=armazem, fila=fila,
                       pncp=_pncp(portal)) == "pendente"
    linha = armazem.resultados[f"{controle}#2#1"]
    assert linha["valor_unitario"].startswith("12300") and linha["uf"] == "MG"
    assert sum("/resultados" in u for u in portal.urls) == 1   # só o homologado
    gravada = fila.tarefas[0]
    assert gravada["totais"]["gravadas"] == 1 and gravada["totais"]["itens"] == 2
    assert gravada["checkpoint"]["cabecalho"]["numeroControlePNCP"] == controle  # preservado


def test_itens_a_menos_que_a_quantidade_declarada_e_parcial():
    itens, resultados = _careacu()
    portal = PortalPncp([], itens, resultados, quantidade=39)
    with pytest.raises(pi.RespostaParcial):
        _pncp(portal).itens("17935388000115", 2026, 108)


def test_plano_pncp_uma_modalidade_por_dia_com_o_ano_na_frente():
    tarefas = pi.plano_pncp("c", ate=date(2026, 11, 12), desde=date(2026, 11, 11),
                            modalidades=(6, 8))
    assert [t["particao"] for t in tarefas] == ["6:2026-11-12", "8:2026-11-12",
                                                "6:2026-11-11", "8:2026-11-11"]
    # publicação com menos de 30 dias: faixa própria, relida até sair resultado
    assert all(t["faixa"] == "atualizacao" for t in tarefas)


def test_nenhuma_faixa_fica_indefinidamente_no_fim():
    # 14/11/2026: a publicação fresca ia inteira para o fim e o histórico
    # esperava o ano todo. Com o passo por faixa, a cada janela da fila as
    # três faixas recebem a sua parte (4 : 2 : 1).
    tarefas = pi.plano_pncp("c", ate=date(2026, 11, 13), desde=date(2023, 1, 1),
                            modalidades=(6,))
    ordem = sorted(tarefas, key=lambda t: t["prioridade"])
    primeiras = [t["faixa"] for t in ordem[:140]]
    assert primeiras.count("historico") >= 15            # orçamento mínimo do histórico
    assert primeiras.count("atualizacao") >= 25          # e da publicação fresca
    assert primeiras.count("recente") >= 60              # o ano da cotação domina


def test_contratacao_toda_homologada_e_final():
    itens, resultados = _careacu()
    itens = [i for i in itens if i["situacaoCompraItem"] == 2]
    fila = pi.FilaEmMemoria()
    controle = "17935388000115-1-000108/2026"
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": controle,
                 "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(
                     _contr_pncp(controle))}}])
    tarefa = fila.reservar("w", ["pncp_contratacao"], 1, 60)[0]
    assert pi.executar(tarefa, lote=None, armazem=pncp_indice.ArmazemEmMemoria(), fila=fila,
                       pncp=_pncp(PortalPncp([], itens, resultados))) == "concluida"


def test_fila_em_memoria_impoe_os_limites_da_rpc():
    fila = _fila_com([DIA - timedelta(days=i) for i in range(150)])
    assert len(fila.reservar("w", ["comprasgov_lote"], 500, 1)) == 100
    t = next(t for t in fila.tarefas if t["estado"] == "em_execucao")
    assert t["lease_ate"] - datetime.now(timezone.utc) > timedelta(seconds=25)


def test_reconciliacao_reabre_so_o_que_diverge():
    fonte, lote = _cenario()      # o dia declara 4 resultados
    fila = _fila_com([DIA, DIA - timedelta(days=1)])
    fila.tarefas[0].update(checkpoint={"lido_em": "x"}, totais={"resultados": 4},
                           estado="concluida")
    fila.tarefas[1].update(checkpoint={"lido_em": "x"}, totais={"resultados": 3},
                           estado="concluida")
    r = pi.reconciliar(fila.tarefas, lote=lote, pncp=None, reabrir=fila.reabrir_uma)
    assert r["conferidas"] == 2 and r["batem"] == 1
    assert r["divergentes"] == [{"particao": (DIA - timedelta(days=1)).isoformat(),
                                 "fonte": "comprasgov_lote", "lido": 3, "declarado": 4}]
    assert [t["estado"] for t in fila.tarefas] == ["concluida", "pendente"]


def test_reconciliacao_sem_resposta_nao_muda_nada():
    _, lote = _cenario()
    lote.http._abrir = lambda url: (503, {}, b"")
    fila = _fila_com([DIA])
    fila.tarefas[0].update(checkpoint={"lido_em": "x"}, totais={"resultados": 1},
                           estado="concluida")
    r = pi.reconciliar(fila.tarefas, lote=lote, pncp=None, reabrir=fila.reabrir_uma)
    assert r["sem_resposta"] == 1 and fila.tarefas[0]["estado"] == "concluida"


def test_cli_plan_simulado_conta_as_particoes(capsys):
    assert pi.main(["plan", "--campanha", "c", "--desde", "2026-11-01", "--ate", "2026-11-10",
                    "--simular", "--fontes", "comprasgov_lote", "pncp_descoberta"]) == 0
    saida = json.loads(capsys.readouterr().out)
    assert saida == {"tarefas": 10 + 10 * len(pi.MODALIDADES), "recentes": 10,
                     "atualizacao": 140, "historicas": 0}



def test_429_de_um_host_nao_freia_o_outro():
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    lim.respeitar("pncp.gov.br", 30)
    assert lim.intervalo("pncp.gov.br") > lim.base
    assert lim.intervalo("dadosabertos.compras.gov.br") == lim.base


def test_dia_recente_lido_vazio_volta_amanha():
    ontem = date.today() - timedelta(days=1)
    fonte = Fonte([], {}, {})
    lote = pi.ComprasGovLote(pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                                            abrir=fonte))
    fila = _fila_com([ontem])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "pendente"
    espera = fila.tarefas[0]["proxima_em"] - datetime.now(timezone.utc)
    assert timedelta(hours=23) < espera < timedelta(days=1, minutes=1)


# ---------------------------------------------------------------------------
# Ingestão medida (14/11/2026): gravar o lido, contar o que entrou, retomar
# ---------------------------------------------------------------------------
def test_gravacao_conta_inseridas_atualizadas_e_inalteradas():
    armazem = pncp_indice.ArmazemEmMemoria()
    _, lote = _cenario()
    t1 = pi.importar_dia(lote, armazem, DIA)
    assert (t1.inseridas, t1.atualizadas, t1.inalteradas) == (3, 0, 0)
    _, lote = _cenario()
    fonte, lote = _cenario()
    t2 = pi.importar_dia(lote, armazem, DIA)          # releitura: nada novo
    # v7: a compra 1, inteira e igual no índice, nem pede cabeçalho e itens;
    # a 2 (uma linha recusada, fora do índice) é lida como antes
    assert (t2.inseridas, t2.atualizadas, t2.inalteradas) == (0, 0, 1)
    assert (t2.ja_no_indice, t2.compras_ja_no_indice) == (2, 1)
    assert not any("11111111000111" in u and "1.1_" in u for u in fonte.urls)
    fonte, lote = _cenario()
    fonte.resultados[0]["valorUnitarioHomologado"] = 90.0   # correção na fonte
    fonte.resultados[0]["valorTotalHomologado"] = 180.0
    t3 = pi.importar_dia(lote, armazem, DIA)
    # o valor mudou: a compra 1 volta a ser lida e a correção é gravada
    assert (t3.inseridas, t3.atualizadas, t3.inalteradas) == (0, 1, 2)
    assert armazem.resultados["11111111000111-1-000001/2026#1#1"]["valor_unitario"] \
        .startswith("90")
    assert len(armazem.resultados) == 3                  # nunca duplica


def test_tempos_por_fase_e_recusas_por_motivo_ficam_nos_totais():
    _, lote = _cenario()
    r = pi.importar_dia(lote, pncp_indice.ArmazemEmMemoria(), DIA).registro()
    assert set(r["tempos"]) == {"espera_s", "requisicao_s", "transformacao_s",
                                "validacao_s", "gravacao_s"}
    assert r["recebidos"] == 4 and r["declarados"] == 4 and r["chamadas"] == 6
    assert r["recusadas"] == {pncp_indice.CRITERIO_MAIOR_DESCONTO: 1}


def test_rede_cai_no_meio_do_dia_o_lido_fica_e_a_retomada_nao_repete():
    fonte, lote = _cenario()
    original = fonte.__call__
    c2 = "22222222000122"
    lote.http._abrir = lambda url: (503, {}, b"") if ("/2.1_" in url and c2 in url) \
        else original(url)
    armazem = pncp_indice.ArmazemEmMemoria()
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila) == "pendente"
    gravada = fila.tarefas[0]
    assert len(armazem.resultados) == 2                       # a 1ª contratação ficou
    assert gravada["checkpoint"]["compra_feita_ate"].startswith("11111111000111")
    assert gravada["totais"]["gravadas"] == 2 and "503" in gravada["erro"]
    # avançou: volta logo (não espera a escada de tentativas)
    assert gravada["proxima_em"] < datetime.now(timezone.utc) + timedelta(minutes=2)
    gravada["proxima_em"] = datetime.now(timezone.utc)
    _, lote2 = _cenario()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote2, armazem=armazem, fila=fila) == "pendente"
    final = fila.tarefas[0]
    assert final["totais"]["puladas_por_retomada"] == 2       # não releu a 1ª
    assert final["totais"]["inseridas"] == 1                  # a PF; o desconto é recusado
    assert "compra_feita_ate" not in final["checkpoint"]      # a próxima leitura é completa
    assert len(armazem.resultados) == 3


class ArmazemQueRecusa(pncp_indice.ArmazemEmMemoria):
    def gravar_resultados(self, linhas):
        raise RuntimeError("new row violates check constraint")


def test_falha_de_gravacao_nunca_e_ocultada():
    _, lote = _cenario()
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=ArmazemQueRecusa(), fila=fila) == "pendente"
    t = fila.tarefas[0]
    assert t["erro"].startswith("gravação: RuntimeError")
    assert t["totais"]["falhas_gravacao"] == 3 and t["totais"]["gravadas"] == 0


def test_dia_de_ontem_com_resultado_e_relido_amanha_mesmo_assim():
    ontem = date.today() - timedelta(days=1)
    _, lote = _cenario()
    fila = _fila_com([ontem])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    assert pi.executar(tarefa, lote=lote, armazem=pncp_indice.ArmazemEmMemoria(),
                       fila=fila) == "pendente"
    espera = fila.tarefas[0]["proxima_em"] - datetime.now(timezone.utc)
    assert timedelta(hours=23) < espera < timedelta(days=1, minutes=1)
    assert fila.tarefas[0]["totais"]["gravadas"] == 3


def test_plano_do_dia_cria_o_dia_novo_e_a_atualizacao_sem_duplicar():
    hoje = date(2026, 11, 14)
    fila = pi.FilaEmMemoria()
    s = pi.Servico(fila=fila, lote=None, armazem=None, campanha="c",
                   fontes_da_pista=("comprasgov_lote",))
    # publicação de ontem e a lista de alteradas dos últimos 30 dias: dia em
    # que o serviço ficou parado é reposto
    assert s.planejar(hoje) == 2 + (1 + pi.DIAS_DE_ATUALIZACAO) * len(pi.MODALIDADES)
    assert s.planejar(hoje) == 0                                  # uma vez por dia
    s._planejado_em = None
    assert s.planejar(hoje) == 0                                  # e idempotente
    particoes = {t["particao"] for t in fila.tarefas}
    assert {"2026-11-13", "2026-11-12", "6:2026-11-13", "u:6:2026-11-13",
            "u:6:2026-10-15"} <= particoes
    assert "6:2026-11-12" not in particoes and "u:6:2026-10-14" not in particoes
    assert all(t["faixa"] == "urgente" and t["prioridade"] < 0 for t in fila.tarefas)


def test_atualizacao_reagenda_contratacao_ja_lida():
    controle = "17935388000115-1-000108/2026"
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": controle},
                {"campanha": "c", "fonte": "pncp_descoberta", "particao": "u:6:2026-11-13"}])
    fila.tarefas[0].update(estado="concluida",
                           proxima_em=datetime.now(timezone.utc) + timedelta(days=60))
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    portal = PortalPncp([_contr_pncp(controle)], [], {})
    totais = pi.executar_descoberta(tarefa, pncp=_pncp(portal), fila=fila)
    assert totais["reagendadas"] == 1 and totais["enfileiradas"] == 0
    assert fila.tarefas[0]["estado"] == "pendente"
    assert fila.tarefas[0]["proxima_em"] <= datetime.now(timezone.utc)
    assert any("/contratacoes/atualizacao" in u for u in portal.urls)


def _tarefa_careacu(fila, controle="17935388000115-1-000108/2026", **ck):
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": controle,
                 "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(
                     _contr_pncp(controle)), **ck}}])
    return fila.reservar("w", ["pncp_contratacao"], 1, 60)[0]


def test_429_no_meio_da_contratacao_grava_o_lido_e_retoma_do_item():
    itens, resultados = _careacu()
    item3 = {**itens[1], "numeroItem": 3, "descricao": "CENTRIFUGA"}
    itens.append(item3)
    resultados[3] = [{**resultados[2][0], "numeroItem": 3, "valorUnitarioHomologado": 900.0,
                      "valorTotalHomologado": 900.0}]
    portal = PortalPncp([], itens, resultados)
    bloqueado = {"sim": True}

    def abrir(url):
        if bloqueado["sim"] and "/itens/3/resultados" in url:
            return 429, {"Retry-After": "0"}, b""
        return portal(url)
    pncp = _pncp(abrir)
    fila = pi.FilaEmMemoria()
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = _tarefa_careacu(fila)
    assert pi.executar(tarefa, lote=None, armazem=armazem, fila=fila, pncp=pncp) == "pendente"
    t = fila.tarefas[0]
    assert t["checkpoint"]["item_feito_ate"] == 2 and len(armazem.resultados) == 1
    assert "429" in t["erro"]
    bloqueado["sim"] = False
    t["proxima_em"] = datetime.now(timezone.utc)
    tarefa = fila.reservar("w", ["pncp_contratacao"], 1, 60)[0]
    pi.executar(tarefa, lote=None, armazem=armazem, fila=fila, pncp=pncp)
    assert len(armazem.resultados) == 2
    assert sum("/itens/2/resultados" in u for u in portal.urls) == 1   # não releu o 2


def test_releitura_completa_invalida_resultado_que_sumiu_da_fonte():
    itens, resultados = _careacu()
    fila = pi.FilaEmMemoria()
    armazem = pncp_indice.ArmazemEmMemoria()
    controle = "17935388000115-1-000108/2026"
    linha, _ = pncp_indice.linha_do_resultado(
        pncp_indice.resumo_da_contratacao(_contr_pncp(controle)), itens[1],
        {**resultados[2][0], "sequencialResultado": 2})
    armazem.gravar_resultados([linha])
    tarefa = _tarefa_careacu(fila, leituras=1)
    totais = pi.executar_contratacao(tarefa, pncp=_pncp(PortalPncp([], itens, resultados)),
                                     armazem=armazem)
    assert totais["invalidadas"] == 1
    assert armazem.resultados[f"{controle}#2#2"]["vigente"] is False
    assert armazem.resultados[f"{controle}#2#1"]["vigente"] is True


def test_429_do_pncp_nao_para_a_pista_do_comprasgov():
    # duas pistas, um limitador por host: a do PNCP dorme o Retry-After, a
    # do Compras.gov termina o dia enquanto isso (relógio real)
    import time as _t
    lim = pi.Limitador(1000)
    fonte, _ = _cenario()
    lote = pi.ComprasGovLote(pi.ClienteHttp(lim, abrir=fonte))
    pncp = pi.PncpItemAItem(pi.ClienteHttp(
        lim, abrir=lambda url: (429, {"Retry-After": "1"}, b"")))
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "comprasgov_lote", "particao": DIA.isoformat()},
                {"campanha": "c", "fonte": "pncp_descoberta", "particao": "6:2026-10-29"}])
    fila.ajustar_controle(req_por_s=1000)
    armazem = pncp_indice.ArmazemEmMemoria()
    pista_pncp = pi.Servico(fila=fila, lote=None, pncp=pncp, armazem=armazem, dono="p",
                            fontes_da_pista=("pncp_contratacao", "pncp_descoberta"))
    pista_lote = pi.Servico(fila=fila, lote=lote, armazem=armazem, dono="p",
                            fontes_da_pista=("comprasgov_lote",))
    t = threading.Thread(target=pista_pncp.rodar, kwargs={"uma_vez": True})
    t.start()
    _t.sleep(0.1)                     # a pista do PNCP já está dormindo o 429
    inicio = _t.monotonic()
    assert pista_lote.passo() == 1
    lote_s = _t.monotonic() - inicio
    assert t.is_alive() and lote_s < 0.5          # não esperou o Retry-After do outro host
    assert len(armazem.resultados) == 3
    t.join()
    assert lim.intervalo("pncp.gov.br") > lim.intervalo("dadosabertos.compras.gov.br")
    assert fila.tarefas[1]["estado"] == "pendente" and "429" in fila.tarefas[1]["erro"]


def test_excecao_inesperada_volta_a_tarefa_e_a_pista_segue(monkeypatch):
    fila = _fila_com([DIA])
    s = pi.Servico(fila=fila, lote=None, armazem=None, fontes_da_pista=("comprasgov_lote",))

    def explode(*a, **k):
        raise KeyError("campo novo na fonte")
    monkeypatch.setattr(pi, "executar", explode)
    assert s.passo() == 1
    t = fila.tarefas[0]
    assert t["estado"] == "pendente" and t["erro"].startswith("inesperado: KeyError")


def test_ritmo_por_minuto_e_gargalo_medido():
    linhas = [{"fonte": "comprasgov_lote", "estado": "pendente", "erro": "",
               "totais": {"inseridas": 600, "atualizadas": 30, "inalteradas": 10,
                          "tempos": {"espera_s": 50.0, "requisicao_s": 400.0,
                                     "validacao_s": 5.0, "gravacao_s": 20.0}}},
              {"fonte": "pncp_contratacao", "estado": "pendente", "erro": "http 429",
               "totais": {"inseridas": 3, "tempos": {"espera_s": 90.0}}}]
    r = pi.ritmo(linhas, 30)
    assert r["fontes"]["comprasgov_lote"]["inseridas_por_min"] == 20.0
    assert r["fontes"]["comprasgov_lote"]["gargalo"] == "requisicao_s"
    assert r["fontes"]["pncp_contratacao"]["gargalo"] == "espera_s"
    assert r["fontes"]["pncp_contratacao"]["erros"] == {"http 429": 1}


def test_cliente_tenta_de_novo_o_429_antes_de_falhar_a_tarefa():
    respostas = [(429, {"Retry-After": "0"}, b""), (200, {}, b'{"ok": 1}')]
    http = pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                          abrir=lambda url: respostas.pop(0))
    assert http.json("https://pncp.gov.br/x") == {"ok": 1}
    assert http.chamadas == 2 and http.falhas == {"429": 1}


def test_cada_pista_tem_o_seu_ritmo_e_o_controle_so_mexe_no_pncp():
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(req_por_s=0.5)
    lote = pi.ComprasGovLote(pi.ClienteHttp(lim))
    pncp = pi.PncpItemAItem(pi.ClienteHttp(lim))
    pi.Servico(fila=fila, lote=lote, armazem=None, dono="p", req_por_s=2.0,
               fontes_da_pista=("comprasgov_lote",)).passo()
    pi.Servico(fila=fila, lote=None, pncp=pncp, armazem=None, dono="p",
               fontes_da_pista=("pncp_contratacao", "pncp_descoberta")).passo()
    assert lim.intervalo("dadosabertos.compras.gov.br") == 0.5    # 2 req/s, próprio
    assert lim.intervalo("pncp.gov.br") == 2.0                    # 0,5 req/s, do controle


def test_parada_limpa_solta_a_lideranca_e_o_novo_assume_na_hora():
    # promoção de 14/11/2026: o contêiner novo ficou 10 min parado no lease
    fila = pi.FilaEmMemoria()
    assert fila.liderar("antigo:1", 600)
    assert not fila.liderar("novo:1", 600)            # ainda vigente
    saidas = []
    pi.parar_limpo(fila, "antigo:1", sair=saidas.append)()
    assert saidas == [0]
    assert fila.liderar("novo:1", 600)                # assume sem esperar
    assert not fila.liberar("antigo:1")               # o antigo não solta o do novo


def test_linha_repetida_pela_fonte_nao_e_falta():
    # 13/11/2025 medido: 12.811 linhas declaradas e recebidas, 145 idênticas
    fonte, lote = _cenario()
    fonte.resultados.append(dict(fonte.resultados[0]))     # a fonte repete uma linha
    totais = pi.importar_dia(lote, pncp_indice.ArmazemEmMemoria(), DIA)
    assert totais.declarados == totais.recebidos == 5
    assert totais.resultados == 4 and totais.repetidas_na_fonte == 1
    assert totais.faltantes == 0


def test_pagina_vazia_no_meio_nao_encerra_a_leitura():
    # em produção a leitura parava na 1ª página vazia e pulava as seguintes
    fonte, lote = _cenario(pagina=1)
    vazias = {"n": 0}
    original = fonte.__call__

    def abrir(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "/3_" in url and q.get("pagina") == "2" and vazias["n"] == 0:
            vazias["n"] += 1
            return 200, {}, json.dumps({"resultado": [], "totalRegistros": 4,
                                        "paginasRestantes": 0}).encode()
        return original(url)
    lote.http._abrir = abrir
    unicas, declarado, recebidas = lote.resultados_do_dia(DIA)
    assert len(unicas) == declarado == recebidas == 4


class _Consulta:
    def __init__(self, registro, tabela):
        self.registro, self.tabela = registro, tabela

    def upsert(self, dados, **kw):
        self.registro.append((self.tabela, "upsert", dados, kw))
        return self

    def select(self, *a):
        return self

    def in_(self, *a):
        return self

    def execute(self):
        return type("R", (), {"data": []})()


class _ClienteFalso:
    def __init__(self):
        self.registro = []

    def table(self, nome):
        return _Consulta(self.registro, nome)


def test_gravacao_cria_a_contratacao_antes_do_resultado_por_causa_da_fk():
    # 14/11/2026: a 1ª gravação do lote em produção foi recusada pela FK
    from src.precos.pncp_indice_servico import ArmazemSupabase
    _, lote = _cenario()
    cliente = _ClienteFalso()
    totais = pi.importar_dia(lote, ArmazemSupabase(cliente), DIA)
    # as recusas (0060) vão para a tabela delas, sem FK; a ordem que importa é
    # a dos preços
    precos = [r for r in cliente.registro if r[0] != "precos_pncp_recusas"]
    ordem = [(t, op) for t, op, *_ in precos]
    assert ordem[0] == ("precos_pncp_contratacoes", "upsert")
    assert ("precos_pncp_resultados", "upsert") in ordem
    assert ordem.index(("precos_pncp_contratacoes", "upsert")) < \
        ordem.index(("precos_pncp_resultados", "upsert"))
    _, _, contratacoes, kw = precos[0]
    assert kw.get("ignore_duplicates") is True               # não pisa no coletor antigo
    assert {c["numero_controle"] for c in contratacoes} == {
        "11111111000111-1-000001/2026", "22222222000122-1-000002/2026"}
    assert all(c["estado"] == "coletada" and c["modalidade_id"] == 6 for c in contratacoes)
    assert totais.inseridas == 3


def test_contratacao_descoberta_entra_na_faixa_da_sua_publicacao_nao_no_urgente():
    # 14/11/2026: 6.025 alterações de um dia, todas na frente, 0 resultado
    hoje = date.today()
    velha = {**_contr_pncp("17935388000115-1-000108/2026"),
             "dataPublicacaoPncp": (hoje - timedelta(days=200)).isoformat() + "T10:00:00"}
    fresca = {**_contr_pncp("11415535000140-1-000008/2026"),
              "dataPublicacaoPncp": (hoje - timedelta(days=3)).isoformat() + "T10:00:00"}
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_descoberta", "faixa": "urgente",
                 "prioridade": pi.PRIORIDADE_URGENTE,
                 "particao": f"u:6:{(hoje - timedelta(days=1)).isoformat()}"}])
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    pi.executar_descoberta(tarefa, pncp=_pncp(PortalPncp([velha, fresca], [], {})), fila=fila)
    lugar = {t["particao"]: (t["faixa"], t["prioridade"])
             for t in fila.tarefas if t["fonte"] == "pncp_contratacao"}
    assert lugar["17935388000115-1-000108/2026"] == ("recente", 200)
    assert lugar["11415535000140-1-000008/2026"] == ("atualizacao", pi.BANDA_ATUALIZACAO + 6)


def test_reinicio_no_meio_do_dia_retoma_do_ultimo_lote_gravado():
    # 14/11/2026: docker restart no meio de 2026-10-06 — o dia voltava do zero
    _, lote = _cenario()
    fila = _fila_com([DIA])
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]

    class Morte(BaseException):
        pass
    original = armazem.gravar_resultados
    gravacoes = {"n": 0}

    def grava_e_morre(linhas):
        gravacoes["n"] += 1
        if gravacoes["n"] == 2:
            raise Morte()               # SIGKILL: nenhum except roda
        return original(linhas)
    armazem.gravar_resultados = grava_e_morre
    with pytest.raises(Morte):
        pi.importar_dia(lote, armazem, DIA, lote_gravacao=1,
                        renovar=lambda p=None: fila.renovar(tarefa, 60, checkpoint=p))
    assert fila.tarefas[0]["checkpoint"]["compra_feita_ate"].startswith("11111111000111")
    armazem.gravar_resultados = original
    fila.tarefas[0].update(lease_ate=datetime.now(timezone.utc) - timedelta(seconds=1))
    nova = fila.reservar("w2", ["comprasgov_lote"], 1, 60)[0]
    _, lote2 = _cenario()
    assert pi.executar(nova, lote=lote2, armazem=armazem, fila=fila) == "pendente"
    assert fila.tarefas[0]["totais"]["puladas_por_retomada"] == 2
    assert len(armazem.resultados) == 3


def test_ponto_de_retomada_so_grava_o_dono_do_token():
    fila = _fila_com([DIA])
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    fila.tarefas[0]["token"] = "outro"
    assert fila.renovar(tarefa, 60, checkpoint={"compra_feita_ate": "x"}) is False
    assert "compra_feita_ate" not in fila.tarefas[0]["checkpoint"]


# ---------------------------------------------------------------------------
# Concorrência por pista (28/11/2026): N executores escondem a latência da
# fonte; o limitador por host continua mandando no ritmo.
# ---------------------------------------------------------------------------
def test_executores_da_pista_pegam_tarefas_distintas_e_cada_uma_uma_vez(monkeypatch):
    from datetime import timedelta as _td

    dias = [DIA - _td(days=n) for n in range(8)]
    fila = _fila_com(dias)
    feitas, juntas, trava = [], [0], threading.Lock()
    pico = [0]

    def executar(tarefa, **_):
        with trava:
            juntas[0] += 1
            pico[0] = max(pico[0], juntas[0])
        import time as _t
        _t.sleep(0.05)                       # latência da fonte
        with trava:
            juntas[0] -= 1
            feitas.append(tarefa["particao"])
        fila.concluir(tarefa, "concluida")

    monkeypatch.setattr(pi, "executar", executar)
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p", campanha=None,
                                req_por_s_lote=1000, concorrencia=4)
    lote = [s for s in servicos if s.fontes == ["comprasgov_lote"]]
    # Compras.gov: 3 executores no máximo; contratações: 4; descoberta: 1
    assert len(lote) == 3 and len(servicos) == 3 + 4 + 4
    threads = [threading.Thread(target=lambda s=s: [s.passo() for _ in range(3)])
               for s in lote]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(feitas) == sorted(d.isoformat() for d in dias)   # todas, uma vez
    assert pico[0] > 1                                              # ao mesmo tempo


def test_so_um_executor_planeja_o_dia():
    fila = pi.FilaEmMemoria()
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1), dono="p", campanha="c",
                                req_por_s_lote=2, concorrencia=3)
    assert [s.campanha for s in servicos].count("c") == 1


def test_concorrencia_nao_passa_do_ritmo_do_host():
    # 4 executores dividindo o MESMO limitador: o intervalo entre chamadas ao
    # host continua o do orçamento (aqui 20 req/s = 50 ms)
    import time as _t

    lim = pi.Limitador(20)
    instantes, trava = [], threading.Lock()

    def chamar():
        for _ in range(5):
            lim.aguardar("pncp.gov.br")
            with trava:
                instantes.append(_t.monotonic())

    threads = [threading.Thread(target=chamar) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # o limitador reserva a VEZ de cada chamada (o acordar da thread tem
    # folga do sistema): 20 chamadas a 20 req/s levam pelo menos ~19 × 50 ms
    instantes.sort()
    assert instantes[-1] - instantes[0] >= 19 * 0.05 * 0.95


def test_concorrencia_fora_do_teto_e_recusada():
    with pytest.raises(ValueError):
        pi.montar_pistas(pi.FilaEmMemoria(), None, pi.Limitador(1), dono="p", campanha=None,
                         req_por_s_lote=2, concorrencia=pi.CONCORRENCIA_MAXIMA + 1)


# ---------------------------------------------------------------------------
# 404 não prova exclusão (29/11/2026): as 68 contratações em `falha` com
# "http 404" nos itens respondiam 410 na API de CONSULTA, com "A contratação
# informada foi excluída e não pode ser consultada".
# ---------------------------------------------------------------------------
def _portal_404(consulta_status, consulta_corpo):
    def abrir(url):
        if "/api/consulta/v1/orgaos/" in url:
            return consulta_status, {}, json.dumps(consulta_corpo).encode()
        return 404, {}, b'{"status":"404","error":"404 NOT_FOUND"}'
    return abrir


def test_404_com_exclusao_confirmada_invalida_o_indice_e_conclui():
    itens, resultados = _careacu()
    controle = "17935388000115-1-000108/2026"
    armazem = pncp_indice.ArmazemEmMemoria()
    linha, _ = pncp_indice.linha_do_resultado(
        pncp_indice.resumo_da_contratacao(_contr_pncp(controle)), itens[1], resultados[2][0])
    armazem.gravar_resultados([linha])
    fila = pi.FilaEmMemoria()
    tarefa = _tarefa_careacu(fila)
    abrir = _portal_404(410, {"message": "A contratação informada foi excluída e não pode "
                                         "ser consultada.", "status": "410"})
    totais = pi.executar_contratacao(tarefa, pncp=_pncp(abrir), armazem=armazem)
    assert totais["excluida_no_pncp"] is True and totais["invalidadas"] == 1
    guardado = armazem.resultados[linha["id_externo"]]
    assert guardado["vigente"] is False                       # guardado, fora da busca
    assert "excluída no PNCP" in guardado["invalidado_motivo"]


def test_404_com_contratacao_existente_tenta_de_novo_sem_invalidar():
    fila = pi.FilaEmMemoria()
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = _tarefa_careacu(fila)
    abrir = _portal_404(200, {"situacaoCompraNome": "Divulgada no PNCP"})
    with pytest.raises(pi.FalhaTransitoria, match="consulta: existe"):
        pi.executar_contratacao(tarefa, pncp=_pncp(abrir), armazem=armazem)


def test_404_nas_duas_apis_nao_e_declarado_exclusao():
    fila = pi.FilaEmMemoria()
    tarefa = _tarefa_careacu(fila)
    with pytest.raises(pi.FalhaTransitoria, match="consulta: ausente http 404"):
        pi.executar_contratacao(tarefa, pncp=_pncp(_portal_404(404, {"status": "404"})),
                                armazem=pncp_indice.ArmazemEmMemoria())


# ---------------------------------------------------------------------------
# Controle adaptativo: a cotação do usuário vem antes da carga nacional
# ---------------------------------------------------------------------------
def _regulador(fila, hora_utc=15, **kw):
    relogio = [0.0]
    agora = datetime(2026, 11, 29, hora_utc, 0, tzinfo=timezone.utc)
    reg = pi.Regulador(fila, concorrencia=4, relogio=lambda: relogio[0],
                       agora=lambda: agora, **kw)
    return reg, relogio


def test_com_cotacao_rodando_um_executor_e_ritmo_reduzido():
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(cotacoes_ativas=1)
    reg, _ = _regulador(fila)
    assert reg.modo() == pi.MODO_COTACAO
    assert reg.executores() == 1 and reg.fator_de_ritmo() < 1


def test_madrugada_sem_cotacao_todos_os_executores_e_mais_rapido():
    fila = pi.FilaEmMemoria()
    reg, _ = _regulador(fila, hora_utc=5)          # 02h em Belém
    assert reg.modo() == pi.MODO_NOITE
    assert reg.executores() == 4 and reg.fator_de_ritmo() > 1
    reg_dia, _ = _regulador(fila, hora_utc=15)     # 12h em Belém
    # de dia, sem cotação e sem pressão, o teto inteiro; só o ritmo é menor
    assert reg_dia.modo() == pi.MODO_DIA and reg_dia.executores() == 4
    assert reg_dia.fator_de_ritmo() < reg.fator_de_ritmo()


def test_cotacao_que_comeca_reduz_no_minuto_seguinte():
    fila = pi.FilaEmMemoria()
    reg, relogio = _regulador(fila, hora_utc=5)
    assert reg.executores() == 4
    fila.ajustar_controle(cotacoes_ativas=2)
    assert reg.executores() == 4                   # ainda no mesmo minuto
    relogio[0] += 61
    assert reg.executores() == 1


def test_gravacao_lenta_reduz_por_dez_minutos():
    fila = pi.FilaEmMemoria()
    reg, relogio = _regulador(fila, hora_utc=5)
    reg.registrar_gravacao(9.0)
    assert reg.modo() == pi.MODO_BANCO_LENTO and reg.executores() == 1
    relogio[0] += 601
    assert reg.modo() == pi.MODO_NOITE


def test_sem_comunicacao_com_o_banco_pausa():
    """01/12/2026: banco travado; o regulador seguia com 1 executor."""
    class Quebrada(pi.FilaEmMemoria):
        def cotacoes_ativas(self):
            raise RuntimeError("Connection terminated due to connection timeout")
    reg, _ = _regulador(Quebrada(), hora_utc=5)
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0
    assert reg.estado()["motivos"][0] == "banco_sem_leitura"


def test_executor_excedente_fica_parado_enquanto_ha_cotacao(monkeypatch):
    fila = _fila_com([DIA])
    fila.ajustar_controle(cotacoes_ativas=1, req_por_s=1000)
    reg, _ = _regulador(fila)
    chamadas = []
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: chamadas.append(tarefa))
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p", campanha=None,
                                req_por_s_lote=1000, concorrencia=4, regulador=reg)
    lote = [s for s in servicos if s.fontes == ["comprasgov_lote"]]
    assert [s.passo() for s in lote[1:]] == [0, 0]          # só o executor 0 trabalha
    assert lote[0].passo() == 1 and len(chamadas) == 1


# ---------------------------------------------------------------------------
# Sinais do regulador (29/11/2026): disco do banco pausa (o excedente do Pro é
# cobrado); latência, conexões, CPU/memória do VPS, 429 e timeout reduzem
# ---------------------------------------------------------------------------
GB = 2**30


def _saude(**kw):
    base = {"conexoes": 10, "max_conexoes": 60, "banco_bytes": 3 * GB,
            "consultas_longas": 0, "esperando_bloqueio": 0}
    return {**base, **kw}


def test_disco_do_banco_perto_do_limite_pausa_tudo(monkeypatch):
    fila = _fila_com([DIA])
    fila.ajustar_controle(req_por_s=1000, saude=_saude(banco_bytes=int(6.9 * GB)))
    reg, _ = _regulador(fila, hora_utc=5,
                        sinais=[pi.sinal_saude_do_banco(fila, limite_disco_gb=8)])
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0 and reg.fator_de_ritmo() == 0
    assert "disco_banco" in reg.estado()["motivos"][0]
    chamadas = []
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: chamadas.append(tarefa))
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p", campanha=None,
                                req_por_s_lote=1000, concorrencia=4, regulador=reg)
    assert all(s.passo() == 0 for s in servicos) and chamadas == []


def test_disco_abaixo_do_limite_nao_pausa():
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(saude=_saude(banco_bytes=int(6.7 * GB)))   # < 85% de 8
    reg, _ = _regulador(fila, hora_utc=5,
                        sinais=[pi.sinal_saude_do_banco(fila, limite_disco_gb=8)])
    assert reg.modo() == pi.MODO_NOITE


@pytest.mark.parametrize("saude, motivo", [
    (_saude(conexoes=52), "conexoes"),
    (_saude(consultas_longas=3), "consultas_longas"),
    (_saude(esperando_bloqueio=6), "bloqueios"),
])
def test_banco_sob_pressao_reduz(saude, motivo):
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(saude=saude)
    reg, _ = _regulador(fila, hora_utc=5,
                        sinais=[pi.sinal_saude_do_banco(fila, limite_disco_gb=8)])
    assert reg.modo() == pi.MODO_BANCO_LENTO and reg.executores() == 1
    assert reg.estado()["motivos"][0].startswith(motivo)


def test_sem_funcao_de_saude_nao_para_a_carga():
    class SemSaude(pi.FilaEmMemoria):
        def saude_do_banco(self):
            raise RuntimeError("PGRST202: function not found")
    fila = SemSaude()
    reg, _ = _regulador(fila, hora_utc=5,
                        sinais=[pi.sinal_saude_do_banco(fila, limite_disco_gb=8)])
    assert reg.modo() == pi.MODO_NOITE


def test_latencia_do_banco_alta_reduz():
    relogio = [0.0]

    class Lenta(pi.FilaEmMemoria):
        def cotacoes_ativas(self):
            relogio[0] += 2.0
            return 0
    agora = datetime(2026, 11, 29, 5, 0, tzinfo=timezone.utc)
    reg = pi.Regulador(Lenta(), concorrencia=4, relogio=lambda: relogio[0], agora=lambda: agora)
    assert reg.modo() == pi.MODO_BANCO_LENTO
    assert reg.estado()["motivos"][0].startswith("latencia_banco")


def test_cpu_e_memoria_do_host():
    assert pi.sinal_carga_do_host(carga=lambda: 7.0, cpus=lambda: 4)()[0] == pi.PRESSAO
    assert pi.sinal_carga_do_host(carga=lambda: 3.0, cpus=lambda: 4)() is None
    assert pi.sinal_memoria_do_host(livre=lambda: 0.05)()[0] == pi.PRESSAO
    assert pi.sinal_memoria_do_host(livre=lambda: 0.30)() is None
    assert pi.sinal_memoria_do_host(livre=lambda: None)() is None


def test_disco_local_acabando_pausa():
    class Uso:
        def __init__(self, livre):
            self.free = livre
    assert pi.sinal_disco_local(uso=lambda _: Uso(0.5 * GB))()[0] == pi.PAUSA
    assert pi.sinal_disco_local(uso=lambda _: Uso(5 * GB))() is None


def test_rajada_de_429_freia_so_a_fonte_dela():
    fila = pi.FilaEmMemoria()
    reg, relogio = _regulador(fila, hora_utc=5)
    for _ in range(4):
        reg.registrar_http("429", "dadosabertos.compras.gov.br")
    reg.registrar_http("503", "dadosabertos.compras.gov.br")
    assert reg.executores("dadosabertos.compras.gov.br") == 4                 # 4 nao e rajada
    reg.registrar_http("429", "dadosabertos.compras.gov.br")
    assert reg.executores("dadosabertos.compras.gov.br") == 1
    assert reg.fator_de_ritmo("dadosabertos.compras.gov.br") <= 0.3
    # o PNCP, sem 429, segue com o teto inteiro e o ritmo da noite
    assert reg.executores("pncp.gov.br") == 4 and reg.fator_de_ritmo("pncp.gov.br") == 2.0
    assert reg.modo() == pi.MODO_NOITE
    relogio[0] += 301
    assert reg.executores("dadosabertos.compras.gov.br") == 4


def test_429_do_cliente_chega_ao_regulador_com_a_fonte(monkeypatch):
    fila = pi.FilaEmMemoria()
    reg, _ = _regulador(fila, hora_utc=5)
    monkeypatch.setattr(pi, "OBSERVADORES_DE_HTTP", [reg.registrar_http])
    http = pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                          abrir=lambda url: (429, {"Retry-After": "0"}, b""))
    for _ in range(2):
        with pytest.raises(pi.FalhaTransitoria):
            http.json("https://pncp.gov.br/api/x")
    assert len(reg._e429["pncp.gov.br"]) == 2 * pi.TENTATIVAS_HTTP
    assert reg.executores("pncp.gov.br") == 1 and reg.executores("outra") == 4


def test_gravacao_lenta_proporcional_ao_lote():
    fila = pi.FilaEmMemoria()
    reg, _ = _regulador(fila, hora_utc=5)
    reg.registrar_gravacao(8.0, 500)          # 16 ms/linha: normal
    assert reg.modo() == pi.MODO_NOITE
    reg.registrar_gravacao(12.0, 500)         # 24 ms/linha: lenta
    assert reg.modo() == pi.MODO_BANCO_LENTO


def test_servico_passa_a_fonte_ao_regulador(monkeypatch):
    fila = _fila_com([DIA])
    fila.ajustar_controle(req_por_s=1000)
    reg, _ = _regulador(fila, hora_utc=5)
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: "concluida")
    servicos = pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p", campanha=None,
                                req_por_s_lote=1000, concorrencia=4, regulador=reg)
    lote = [s for s in servicos if s.fontes == ["comprasgov_lote"]]
    host = lote[0]._hosts()[0]
    for _ in range(5):
        reg.registrar_http("429", host)
    assert [s.passo() for s in lote[1:]] == [0, 0]          # rajada: so o executor 0


def test_timeout_de_gravacao_reduz(monkeypatch):
    fila = pi.FilaEmMemoria()
    reg, _ = _regulador(fila, hora_utc=5)
    monkeypatch.setattr(pi, "OBSERVADORES_DE_FALHA_GRAVACAO", [reg.registrar_falha_gravacao])

    class Recusa:
        def gravar_resultados(self, linhas):
            raise RuntimeError("canceling statement due to statement timeout (57014)")
    for _ in range(2):
        with pytest.raises(pi.FalhaGravacao):
            pi.gravar(Recusa(), [{"id_externo": "x"}], pi.Totais())
    assert reg.modo() == pi.MODO_BANCO_LENTO
    assert reg.estado()["motivos"][0].startswith("timeout_gravacao")


def test_pausa_vence_a_cotacao():
    fila = pi.FilaEmMemoria()
    fila.ajustar_controle(cotacoes_ativas=1, saude=_saude(banco_bytes=8 * GB))
    reg, _ = _regulador(fila, sinais=[pi.sinal_saude_do_banco(fila, limite_disco_gb=8)])
    assert reg.executores() == 0


# ---------------------------------------------------------------------------
# Idas ao banco por tarefa (29/11/2026: 10,4 s por contratação, só 3,2 s de
# trabalho): liderar e ler o controle não se repetem a cada tarefa, e a pista
# do PNCP reserva três por vez
# ---------------------------------------------------------------------------
class _FilaContada(pi.FilaEmMemoria):
    def __init__(self):
        super().__init__()
        self.idas = {"liderar": 0, "controle": 0, "reservar": 0}

    def liderar(self, dono, lease_s):
        self.idas["liderar"] += 1
        return super().liderar(dono, lease_s)

    def controle(self):
        self.idas["controle"] += 1
        return super().controle()

    def reservar(self, dono, fontes, limite, lease_s):
        self.idas["reservar"] += 1
        return super().reservar(dono, fontes, limite, lease_s)


def _contratacoes(fila, n):
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "prioridade": 1,
                 "particao": f"{i:014d}-1-{i:06d}/2026"} for i in range(n)])


def test_pista_do_pncp_reserva_tres_e_nao_repete_liderar_nem_controle(monkeypatch):
    fila = _FilaContada()
    _contratacoes(fila, 9)
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: "concluida")
    relogio = [0.0]
    [pncp] = [s for s in pi.montar_pistas(fila, None, pi.Limitador(1000), dono="p",
                                          campanha=None, req_por_s_lote=1000)
              if s.fontes == ["pncp_contratacao"]]
    pncp.relogio = lambda: relogio[0]
    feitas = 0
    for _ in range(3):
        feitas += pncp.passo()
        relogio[0] += 5
    assert feitas == 9
    assert fila.idas == {"liderar": 1, "controle": 1, "reservar": 3}


def test_lideranca_e_controle_relidos_quando_vencem(monkeypatch):
    fila = _FilaContada()
    _contratacoes(fila, 2)
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: "concluida")
    relogio = [0.0]
    servico = pi.Servico(fila=fila, lote=None, armazem=None, dono="a",
                         fontes_da_pista=("pncp_contratacao",), relogio=lambda: relogio[0])
    servico.passo()
    relogio[0] += pi.LEASE_S / 3 + 1
    servico.passo()
    assert fila.idas["liderar"] == 2 and fila.idas["controle"] == 2


def test_pausa_vale_em_ate_trinta_segundos_e_retomar_na_hora(monkeypatch):
    fila = _FilaContada()
    _contratacoes(fila, 5)
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: "concluida")
    relogio = [0.0]
    servico = pi.Servico(fila=fila, lote=None, armazem=None, dono="a",
                         fontes_da_pista=("pncp_contratacao",), relogio=lambda: relogio[0])
    assert servico.passo() == 1
    fila.ajustar_controle(pausado=True)
    relogio[0] += 31
    assert servico.passo() == 0
    fila.ajustar_controle(pausado=False)
    assert servico.passo() == 1                      # sem esperar o cache


def test_lider_perdido_nao_trabalha_mesmo_com_cache():
    fila = pi.FilaEmMemoria()
    _contratacoes(fila, 1)
    assert fila.liderar("outro", 600)
    servico = pi.Servico(fila=fila, lote=None, armazem=None, dono="a",
                         fontes_da_pista=("pncp_contratacao",))
    assert servico.passo() == 0


def test_teto_de_executores_vem_do_controle_sem_reiniciar():
    fila = pi.FilaEmMemoria()
    reg, relogio = _regulador(fila, hora_utc=15)
    assert reg.executores() == 4                       # sem teto: o do processo
    fila.ajustar_controle(concorrencia=2)
    relogio[0] += 61
    assert reg.executores() == 2
    fila.ajustar_controle(concorrencia=8)              # acima das threads abertas
    relogio[0] += 61
    assert reg.executores() == 4
    fila.ajustar_controle(cotacoes_ativas=1)           # cotação vence o teto
    relogio[0] += 61
    assert reg.executores() == 1


def test_concorrencia_ate_trinta_e_dois():
    pistas = pi.montar_pistas(pi.FilaEmMemoria(), None, pi.Limitador(1), dono="p", campanha=None,
                              req_por_s_lote=1, concorrencia=32)
    assert len(pistas) == 3 + 32 + 4     # Compras.gov 3, contratações 32, descoberta 4
    with pytest.raises(ValueError):
        pi.montar_pistas(pi.FilaEmMemoria(), None, pi.Limitador(1), dono="p", campanha=None,
                         req_por_s_lote=1, concorrencia=33)


def test_limitador_volta_ao_ritmo_em_poucos_sucessos_depois_de_rajada():
    """29/11/2026: depois de 429 em rajada o intervalo ficava em 60 s e voltava
    10% por sucesso (meia hora a 1 chamada/min). Teto de 15 s; volta 20% por
    sucesso (03/12/2026: à metade, o Compras.gov oscilava entre 429 e o ritmo
    cheio) — ainda poucos segundos de chamadas, não meia hora."""
    lim = pi.Limitador(3.0, dormir=lambda s: None)
    for _ in range(10):
        lim.respeitar("pncp.gov.br", 0)
    assert lim.intervalo("pncp.gov.br") == pi.Limitador.INTERVALO_MAXIMO_S
    sucessos = 0
    while lim.intervalo("pncp.gov.br") > lim.base:
        lim.sucesso("pncp.gov.br")
        sucessos += 1
    assert 10 <= sucessos <= 20


def test_retry_after_longo_continua_obedecido_mesmo_com_teto_do_intervalo():
    esperas, relogio = [], [0.0]
    lim = pi.Limitador(1.0, relogio=lambda: relogio[0], dormir=esperas.append)
    lim.respeitar("h", 120)
    lim.aguardar("h")
    assert esperas[-1] >= 119 and lim.intervalo("h") <= pi.Limitador.INTERVALO_MAXIMO_S


def test_erro_http_guarda_o_inicio_do_corpo():
    http = pi.ClienteHttp(pi.Limitador(1000, dormir=lambda s: None),
                          abrir=lambda url: (400, {}, b'{"message": "parametro invalido"}' + b"x" * 500))
    with pytest.raises(pi.FalhaTransitoria) as erro:
        http.json("https://dadosabertos.compras.gov.br/x")
    assert str(erro.value).startswith('http 400: {"message": "parametro invalido"}')
    assert len(str(erro.value)) < 200


def test_banco_muito_lento_pausa_e_lento_reduz():
    relogio = [0.0]
    atraso = [5.0]

    class Lenta(pi.FilaEmMemoria):
        def cotacoes_ativas(self):
            relogio[0] += atraso[0]
            return 0
    agora = datetime(2026, 11, 29, 5, 0, tzinfo=timezone.utc)
    reg = pi.Regulador(Lenta(), concorrencia=4, relogio=lambda: relogio[0], agora=lambda: agora)
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0
    atraso[0] = 2.0
    relogio[0] += 61
    assert reg.modo() == pi.MODO_BANCO_LENTO and reg.executores() == 1


def test_tres_timeouts_de_gravacao_pausam():
    fila = pi.FilaEmMemoria()
    reg, _ = _regulador(fila, hora_utc=5)
    for _ in range(3):
        reg.registrar_falha_gravacao("canceling statement due to statement timeout")
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0


def test_sem_banco_nenhuma_requisicao_a_fonte_e_retoma_controlado(monkeypatch):
    """01/12/2026, item 6: perdida a comunicação com o banco, o serviço não faz
    NENHUMA chamada à fonte; quando o banco volta, retoma — primeiro pela
    pausa do regulador, depois pelo teto."""
    chamadas = []
    fora = [True]

    class Banco(pi.FilaEmMemoria):
        def _checar(self):
            if fora[0]:
                raise RuntimeError("Connection terminated due to connection timeout")

        def liderar(self, dono, lease_s):
            self._checar()
            return super().liderar(dono, lease_s)

        def controle(self):
            self._checar()
            return super().controle()

        def cotacoes_ativas(self):
            self._checar()
            return super().cotacoes_ativas()

    fila = Banco()
    fora[0] = False
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "prioridade": 1,
                 "particao": f"{i:014d}-1-{i:06d}/2026"} for i in range(6)])
    fila.ajustar_controle(req_por_s=1000)
    fora[0] = True
    relogio = [0.0]
    agora = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    reg = pi.Regulador(fila, concorrencia=2, relogio=lambda: relogio[0], agora=lambda: agora)
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: chamadas.append(tarefa["particao"]))
    servico = pi.Servico(fila=fila, lote=None, armazem=None, dono="a",
                         fontes_da_pista=("pncp_contratacao",), regulador=reg,
                         relogio=lambda: relogio[0])
    # banco fora: o passo falha antes de qualquer reserva ou chamada à fonte
    for _ in range(3):
        with pytest.raises(RuntimeError):
            servico.passo()
        relogio[0] += 61
    assert chamadas == []
    assert reg.modo() == pi.MODO_PAUSA and reg.executores() == 0
    # banco volta: a pausa dura até a próxima avaliação, depois retoma
    fora[0] = False
    assert servico.passo() == 0                      # ainda na pausa avaliada sem banco
    relogio[0] += 61
    assert reg.modo() != pi.MODO_PAUSA
    assert servico.passo() > 0 and chamadas


# ---------------------------------------------------------------------------
# 0060 (03/12/2026): recusa rastreável, coberturas distintas, ritmo do
# Compras.gov pelo controle
# ---------------------------------------------------------------------------
def test_cada_recusa_do_compras_gov_tem_registro_motivo_e_justificativa():
    _, lote = _cenario()
    armazem = pncp_indice.ArmazemEmMemoria()
    totais = pi.importar_dia(lote, armazem, DIA, tarefa_id=77)
    assert totais.recusadas == {pncp_indice.CRITERIO_MAIOR_DESCONTO: 1}
    assert len(armazem.recusas) == 1 and totais.recusas_registradas == 1
    (fonte, registro, motivo), linha = next(iter(armazem.recusas.items()))
    c2 = "22222222000122-1-000002/2026"
    assert fonte == "comprasgov_lote" and motivo == pncp_indice.CRITERIO_MAIOR_DESCONTO
    assert registro == c2.replace("-", "")[:17].ljust(17, "0") + "00002:1"
    assert linha["numero_controle"] == c2 and linha["numero_item"] == 2
    assert "Maior desconto" in linha["detalhe"]
    assert linha["tarefa_id"] == 77 and linha["versao_coletor"] == pi.VERSAO
    # nenhum dado de fornecedor vai para o diagnóstico
    assert "EMPRESA" not in json.dumps(linha) and "10498974000109" not in json.dumps(linha)
    # reler o dia não duplica: a chave (fonte, registro, motivo) é a mesma
    _, lote = _cenario()
    pi.importar_dia(lote, armazem, DIA, tarefa_id=77)
    assert len(armazem.recusas) == 1


def test_item_nao_homologado_diz_a_situacao_que_a_fonte_publicou():
    fonte, lote = _cenario()
    c1 = "11111111000111-1-000001/2026".replace("-", "")[:17].ljust(17, "0")
    fonte.itens[c1][1]["situacaoCompraItem"] = "1"
    armazem = pncp_indice.ArmazemEmMemoria()
    pi.importar_dia(lote, armazem, DIA)
    linha = armazem.recusas[("comprasgov_lote", f"{c1}00002:1",
                             pncp_indice.ITEM_NAO_HOMOLOGADO)]
    assert linha["detalhe"] == "situacao do item na fonte: '1'"


def test_compra_que_faltou_tem_uma_recusa_por_registro_com_o_motivo_da_fonte():
    _, lote, c2, _ = _cenario_compra_faltando()
    armazem = pncp_indice.ArmazemEmMemoria()
    totais = pi.importar_dia(lote, armazem, DIA)
    faltas = {k: v for k, v in armazem.recusas.items()
              if k[2] == "contratacao_incompleta_na_fonte"}
    assert len(faltas) == 2 == totais.faltantes
    assert all(v["detalhe"].startswith("cabecalho") for v in faltas.values())
    # o fornecedor PF da compra que faltou não vai para o diagnóstico
    assert "FULANO" not in json.dumps(list(faltas.values()))
    assert "12345678901" not in json.dumps(list(faltas.values()))


def test_falha_ao_registrar_recusa_nao_derruba_o_preco_e_fica_contada():
    class SemRecusa(pncp_indice.ArmazemEmMemoria):
        def gravar_recusas(self, linhas):
            raise RuntimeError("tabela fora do ar")
    _, lote = _cenario()
    armazem = SemRecusa()
    totais = pi.importar_dia(lote, armazem, DIA)
    assert totais.gravadas == 3 and len(armazem.resultados) == 3
    assert totais.falhas_registro_recusa == 1 and totais.recusas_registradas == 0
    assert totais.registro()["falhas_registro_recusa"] == 1


def test_recusas_vao_ao_banco_aos_lotes_sem_esperar_o_preco():
    _, lote = _cenario()
    armazem = pncp_indice.ArmazemEmMemoria()
    idas = []
    original = armazem.gravar_recusas
    armazem.gravar_recusas = lambda linhas: (idas.append(len(linhas)), original(linhas))
    totais = pi.Totais()
    for i in range(pi.RECUSAS_LOTE + 3):
        totais.recusar_registro("ITEM_NAO_HOMOLOGADO", {"idCompraItem": f"x{i}"})
    pi.registrar_recusas(armazem, totais)
    assert idas == [pi.RECUSAS_LOTE, 3] and totais.recusas_registradas == pi.RECUSAS_LOTE + 3
    assert totais.recusas_pendentes == []


def test_memoria_das_recusas_tem_teto_e_o_excesso_aparece():
    totais = pi.Totais()
    for i in range(pi.RECUSAS_PENDENTES_MAX + 5):
        totais.recusar_registro("ITEM_NAO_HOMOLOGADO", {"idCompraItem": f"x{i}"})
    assert len(totais.recusas_pendentes) == pi.RECUSAS_PENDENTES_MAX
    assert totais.recusas_descartadas == 5
    assert totais.recusadas["ITEM_NAO_HOMOLOGADO"] == pi.RECUSAS_PENDENTES_MAX + 5


def test_tres_coberturas_nao_se_confundem():
    # 2 compras, 4 resultados declarados; a 2ª compra faltou (2 resultados);
    # dos 2 lidos, os 2 viraram preço
    _, lote, _, _ = _cenario_compra_faltando()
    totais = pi.importar_dia(lote, pncp_indice.ArmazemEmMemoria(), DIA)
    r = totais.registro()
    assert r["cobertura_compras"] == 0.5
    assert r["cobertura_itens"] == 0.5
    assert r["precos_validos"] == 2 and r["taxa_validos"] == 1.0
    # dia completo, um resultado recusado: compras e itens 100%, preço 3 de 4
    _, lote = _cenario()
    r = pi.importar_dia(lote, pncp_indice.ArmazemEmMemoria(), DIA).registro()
    assert (r["cobertura_compras"], r["cobertura_itens"]) == (1.0, 1.0)
    assert r["precos_validos"] == 3 and r["taxa_validos"] == 0.75


def test_recuperacao_soma_precos_validos_e_mantem_as_coberturas_do_dia():
    fonte, lote, c2, guardada = _cenario_compra_faltando()
    fila = _fila_com([DIA])
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila)
    assert fila.tarefas[0]["totais"]["cobertura_compras"] == 0.5
    fonte.contratacoes[c2] = guardada
    fila.tarefas[0]["proxima_em"] = datetime.now(timezone.utc)
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    lote._contratacoes.clear()
    lote._itens.clear()
    pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila)
    t = fila.tarefas[0]["totais"]
    assert t["cobertura_compras"] == 1.0 and t["cobertura_itens"] == 1.0
    assert t["precos_validos"] == 3                    # 2 do dia + 1 recuperado
    assert t["taxa_validos"] == 0.75                   # 3 preços de 4 lidos (desconto recusado)


def test_ritmo_do_compras_gov_muda_pelo_controle_sem_reiniciar():
    fila = pi.FilaEmMemoria()
    fila.ctl["req_por_s"] = 1.0
    lim = pi.Limitador(1.0, dormir=lambda s: None)
    servicos = pi.montar_pistas(fila, pncp_indice.ArmazemEmMemoria(), lim, dono="d",
                                campanha=None, req_por_s_lote=2.0, concorrencia=3)
    lote = [s for s in servicos if s.lote is not None][0]
    lote.passo()
    assert lim.intervalo("dadosabertos.compras.gov.br") == pytest.approx(1 / 2.0)
    fila.ajustar_controle(req_por_s_lote=3.5)
    lote._controle = (float("-inf"), {})               # o cache de 30 s venceu
    lote.passo()
    assert lim.intervalo("dadosabertos.compras.gov.br") == pytest.approx(1 / 3.5)
    assert lim.intervalo("pncp.gov.br") == pytest.approx(1 / 1.0)   # PNCP não muda


def test_mesmo_registro_e_motivo_vai_uma_vez_por_lote():
    # o upsert do banco recusa a mesma chave duas vezes no mesmo comando
    armazem = pncp_indice.ArmazemEmMemoria()
    recebido = []
    armazem.gravar_recusas = recebido.extend
    totais = pi.Totais()
    for _ in range(3):
        totais.recusar_registro("ITEM_NAO_HOMOLOGADO", {"idCompraItem": "x", "sequencialResultado": 1})
    pi.registrar_recusas(armazem, totais)
    assert len(recebido) == 1 and totais.recusadas["ITEM_NAO_HOMOLOGADO"] == 3


def test_recuperacao_de_dia_lido_pela_v5_parte_das_gravadas():
    # o dia lido antes da v6 não tem `precos_validos` nos totais
    fonte, lote, c2, guardada = _cenario_compra_faltando()
    fila = _fila_com([DIA])
    armazem = pncp_indice.ArmazemEmMemoria()
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila)
    fila.tarefas[0]["totais"].pop("precos_validos")
    fonte.contratacoes[c2] = guardada
    fila.tarefas[0]["proxima_em"] = datetime.now(timezone.utc)
    tarefa = fila.reservar("w", ["comprasgov_lote"], 1, 60)[0]
    lote._contratacoes.clear()
    lote._itens.clear()
    pi.executar(tarefa, lote=lote, armazem=armazem, fila=fila)
    assert fila.tarefas[0]["totais"]["precos_validos"] == 3


def test_compra_ja_no_indice_com_cancelamento_publicado_e_lida_de_novo():
    armazem = pncp_indice.ArmazemEmMemoria()
    _, lote = _cenario()
    pi.importar_dia(lote, armazem, DIA)
    fonte, lote = _cenario()
    fonte.resultados[0]["dataCancelamentoPncp"] = "2026-10-30T00:00:00"
    t = pi.importar_dia(lote, armazem, DIA)
    assert t.compras_ja_no_indice == 0                  # nenhuma pulada
    assert any("1.1_" in u for u in fonte.urls)


@pytest.mark.parametrize("campo, novo", [
    ("dataResultadoPncp", "2026-10-28T00:00:00"),       # data corrigida, mesmo valor
    ("niFornecedor", "99999999000199"),                 # fornecedor corrigido
])
def test_correcao_de_data_ou_fornecedor_sem_mudar_o_valor_e_lida_de_novo(campo, novo):
    armazem = pncp_indice.ArmazemEmMemoria()
    _, lote = _cenario()
    pi.importar_dia(lote, armazem, DIA)
    antes = dict(armazem.resultados)
    fonte, lote = _cenario()
    alvo = fonte.resultados[0]
    alvo[campo] = novo
    t = pi.importar_dia(lote, armazem, DIA)
    assert t.atualizadas >= 1                           # a correção chegou ao índice
    assert armazem.resultados != antes


def test_compra_inteira_e_igual_no_indice_e_pulada():
    armazem = pncp_indice.ArmazemEmMemoria()
    _, lote = _cenario()
    pi.importar_dia(lote, armazem, DIA)
    fonte, lote = _cenario()
    t = pi.importar_dia(lote, armazem, DIA)
    assert t.compras_ja_no_indice >= 1 and t.atualizadas == 0


def test_consulta_ao_indice_que_falha_le_o_dia_inteiro_como_antes():
    class SemConsulta(pncp_indice.ArmazemEmMemoria):
        def vigentes(self, ids):
            raise RuntimeError("timeout")
    armazem = SemConsulta()
    _, lote = _cenario()
    pi.importar_dia(lote, armazem, DIA)
    _, lote = _cenario()
    t = pi.importar_dia(lote, armazem, DIA)
    assert t.compras_ja_no_indice == 0 and t.inalteradas == 3


def test_atualizacao_espalha_a_revisita_em_vez_de_furar_a_fila():
    # 05/12/2026: 14 mil contratações já lidas voltaram para "agora" de uma
    # vez e a gravação de preço novo parou ~25 min. Agora a página p de N
    # volta em JANELA_REVISITA_S * (p-1)/N; a primeira, já.
    agora = datetime.now(timezone.utc)
    controles = [f"17935388000115-1-{n:06d}/2026" for n in range(1, 9)]
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": c}
                for c in controles]
               + [{"campanha": "c", "fonte": "pncp_descoberta", "particao": "u:6:2026-11-13"}])
    for t in fila.tarefas[:8]:
        t.update(estado="concluida", proxima_em=agora + timedelta(days=60))
    tarefa = fila.reservar("w", ["pncp_descoberta"], 1, 60)[0]
    portal = PortalPncp([_contr_pncp(c) for c in controles], [], {}, pagina=2)
    totais = pi.executar_descoberta(tarefa, pncp=_pncp(portal), fila=fila)
    assert totais["reagendadas"] == 8
    voltas = [fila.tarefas[i]["proxima_em"] - agora for i in range(8)]
    janela = timedelta(seconds=pi.JANELA_REVISITA_S)
    assert all(t["estado"] == "pendente" for t in fila.tarefas[:8])
    assert voltas[0] < timedelta(minutes=1) and voltas[1] < timedelta(minutes=1)   # página 1
    assert abs(voltas[2] - janela / 4) < timedelta(minutes=1)                      # página 2 de 4
    assert abs(voltas[7] - janela * 3 / 4) < timedelta(minutes=1)                  # página 4 de 4
    assert sum(v <= timedelta(minutes=1) for v in voltas) == 2   # só 1/4 fura a fila


def test_revisita_adianta_a_pendente_mas_nunca_adia():
    agora = datetime.now(timezone.utc)
    fila = pi.FilaEmMemoria()
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "particao": p}
                for p in ("vencida", "futura", "lida", "rodando")])
    fila.tarefas[0].update(proxima_em=agora - timedelta(hours=1))
    fila.tarefas[1].update(proxima_em=agora + timedelta(days=30))
    fila.tarefas[2].update(estado="concluida", proxima_em=agora + timedelta(days=30))
    fila.tarefas[3].update(estado="em_execucao")
    quando = agora + timedelta(hours=2)
    n = fila.reagendar("c", "pncp_contratacao", ["vencida", "futura", "lida", "rodando"],
                       quando=quando)
    assert n == 2
    assert fila.tarefas[0]["proxima_em"] == agora - timedelta(hours=1)   # não adia
    assert fila.tarefas[1]["proxima_em"] == quando                       # adianta
    assert fila.tarefas[2]["estado"] == "pendente" and fila.tarefas[2]["proxima_em"] == quando
    assert fila.tarefas[3]["estado"] == "em_execucao"


# ---------------------------------------------------------------------------
# `ritmo 60` (11/12/2026): `recentes` filtrava o tempo e ordenava pelo id com
# OFFSET — varredura de 3,2 GB e 57014 em produção. Agora pagina por chave
# na ordem do índice da 0062. O dublê avalia os filtros de verdade e recusa
# OFFSET e ordem que não seja a do índice.
# ---------------------------------------------------------------------------
class _PostgrestDaFila:
    def __init__(self, linhas, depois_da_1a=None):
        self.linhas, self.paginas, self._depois = linhas, 0, depois_da_1a

    def table(self, nome):
        assert nome == "precos_pncp_tarefas"
        return _ConsultaDaFila(self)


class _ConsultaDaFila:
    def __init__(self, banco):
        self.b, self.filtros, self.ordem, self.lim, self.colunas = banco, [], [], None, None

    def select(self, colunas):
        self.colunas = colunas.split(",")
        return self

    def gte(self, coluna, valor):
        assert coluna == "atualizado_em"
        self.filtros.append(lambda l, v=datetime.fromisoformat(valor): l["_t"] >= v)
        return self

    def or_(self, texto):
        import re
        achado = re.fullmatch(r'atualizado_em\.gt\."([^"]+)",id\.gt\.(\d+)', texto)
        assert achado, texto
        t, i = datetime.fromisoformat(achado.group(1)), int(achado.group(2))
        self.filtros.append(lambda l: l["_t"] > t or l["id"] > i)
        return self

    def order(self, coluna):
        self.ordem.append(coluna)
        return self

    def limit(self, n):
        self.lim = n
        return self

    def range(self, *_):
        raise AssertionError("OFFSET numa fila de milhões de linhas")

    def execute(self):
        assert self.ordem == ["atualizado_em", "id"], self.ordem   # a ordem do índice
        assert self.lim and self.lim <= 1000
        self.b.paginas += 1
        assert self.b.paginas < 50, "não termina"
        vivas = sorted((l for l in self.b.linhas if all(f(l) for f in self.filtros)),
                       key=lambda l: (l["_t"], l["id"]))[:self.lim]
        dados = [{c: (l["_t"].isoformat() if c == "atualizado_em" else l[c])
                  for c in self.colunas} for l in vivas]
        if self.b.paginas == 1 and self.b._depois:
            self.b._depois(self.b.linhas)
        return type("R", (), {"data": dados})()


def _fila_de_tarefas(agora):
    linhas, i = [], 0

    def nova(t, estado="concluida"):
        nonlocal i
        i += 1
        linhas.append({"id": i, "_t": t, "fonte": "pncp_contratacao", "faixa": "historico",
                       "estado": estado, "particao": f"p{i}", "totais": {"inseridas": 1},
                       "erro": ""})
    for k in range(300):                                     # fora da janela
        nova(agora - timedelta(minutes=90, seconds=k))
    empate = agora - timedelta(minutes=30)
    for _ in range(1500):                                    # 1.500 no MESMO instante
        nova(empate)                                         # (atravessa a página)
    for k in range(1200):
        nova(agora - timedelta(minutes=59, seconds=-k))
    return linhas


def test_recentes_pagina_pelo_indice_sem_offset_e_sem_perder_empate(monkeypatch):
    agora = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pi, "_agora", lambda: agora)
    linhas = _fila_de_tarefas(agora)
    banco = _PostgrestDaFila(linhas)
    saida = pi.FilaSupabase(banco).recentes(60)
    esperado = {l["id"] for l in linhas if l["_t"] >= agora - timedelta(minutes=60)}
    assert len(esperado) == 2700
    assert [t["id"] for t in saida] and len(saida) == len({t["id"] for t in saida})
    assert {t["id"] for t in saida} == esperado
    assert banco.paginas == 3                                # 1.000 + 1.000 + 700
    r = pi.ritmo(saida, 60)
    assert r["fontes"]["pncp_contratacao"]["inseridas"] == 2700


def test_recentes_tarefa_atualizada_no_meio_da_leitura_conta_uma_vez_a_mais_nova(monkeypatch):
    agora = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pi, "_agora", lambda: agora)
    linhas = _fila_de_tarefas(agora)
    primeira_da_janela = min((l for l in linhas if l["_t"] >= agora - timedelta(minutes=60)),
                             key=lambda l: (l["_t"], l["id"]))

    def concluiu_agora(tabela):                              # o executor confirmou
        primeira_da_janela.update(_t=agora + timedelta(seconds=1), estado="parcial")
    saida = pi.FilaSupabase(_PostgrestDaFila(linhas, concluiu_agora)).recentes(60)
    ids = [t["id"] for t in saida]
    assert len(ids) == len(set(ids)) == 2700
    ela = next(t for t in saida if t["id"] == primeira_da_janela["id"])
    assert ela["estado"] == "parcial"
# Fatia da atualização (0063, 12/12/2026): com o PNCP a ~1–2 req/s, a releitura
# da faixa `atualizacao` (0,05 inserção por chamada) tomava o orçamento inteiro
# e `recente`/`historico` (0,73) ficaram 3 h sem uma execução. A contratação
# da atualização mora numa banda e tem 1 de cada 4 reservas.
# ---------------------------------------------------------------------------
def _pista_pncp(fila, monkeypatch):
    executadas = []
    monkeypatch.setattr(pi, "executar",
                        lambda tarefa, **_: executadas.append(tarefa["faixa"]) or "concluida")
    servico = pi.Servico(fila=fila, lote=None, armazem=None, dono="a",
                         fontes_da_pista=("pncp_contratacao",), reserva=3)
    return servico, executadas


def _enfileirar(fila, faixa, n, prioridade):
    fila.criar([{"campanha": "c", "fonte": "pncp_contratacao", "faixa": faixa,
                 "prioridade": prioridade, "particao": f"{faixa}-{i}"} for i in range(n)])


def test_atualizacao_tem_um_quarto_das_reservas_e_nao_toma_a_fila(monkeypatch):
    fila = pi.FilaEmMemoria()
    _enfileirar(fila, "atualizacao", 300, pi.BANDA_ATUALIZACAO)   # o retrato de 12/12
    _enfileirar(fila, "recente", 100, 30)
    _enfileirar(fila, "historico", 100, 4)
    servico, executadas = _pista_pncp(fila, monkeypatch)
    for _ in range(40):
        servico.passo()
    assert len(executadas) == 120
    assert executadas.count("atualizacao") == 30                  # 1 de cada 4 reservas
    assert executadas.count("historico") + executadas.count("recente") == 90
    assert executadas[:3] == ["atualizacao"] * 3                  # a fatia vem desde já


def test_sem_atualizacao_a_fatia_vai_para_a_fila_comum_e_vice_versa(monkeypatch):
    fila = pi.FilaEmMemoria()
    _enfileirar(fila, "historico", 30, 4)
    servico, executadas = _pista_pncp(fila, monkeypatch)
    for _ in range(8):
        servico.passo()
    assert executadas == ["historico"] * 24                       # nada ocioso
    fila = pi.FilaEmMemoria()
    _enfileirar(fila, "atualizacao", 30, pi.BANDA_ATUALIZACAO)
    servico, executadas = _pista_pncp(fila, monkeypatch)
    for _ in range(8):
        servico.passo()
    assert executadas == ["atualizacao"] * 24


def test_urgente_continua_na_frente_da_fila_comum(monkeypatch):
    fila = pi.FilaEmMemoria()
    _enfileirar(fila, "historico", 30, 4)
    _enfileirar(fila, "urgente", 3, pi.PRIORIDADE_URGENTE)
    _enfileirar(fila, "atualizacao", 30, pi.BANDA_ATUALIZACAO)
    servico, executadas = _pista_pncp(fila, monkeypatch)
    servico.passo()                                               # fatia da banda
    servico.passo()
    assert executadas == ["atualizacao"] * 3 + ["urgente"] * 3


def test_contratacao_publicada_ha_pouco_nasce_na_banda_e_a_antiga_fora_dela():
    hoje = date.today()
    tarefa = {"faixa": "urgente", "prioridade": pi.PRIORIDADE_URGENTE}
    nova = {"dataPublicacaoPncp": (hoje - timedelta(days=5)).isoformat() + "T10:00:00"}
    velha = {"dataPublicacaoPncp": (hoje - timedelta(days=40)).isoformat() + "T10:00:00"}
    assert pi._lugar_da_contratacao(nova, tarefa) == ("atualizacao", pi.BANDA_ATUALIZACAO + 10)
    assert pi._lugar_da_contratacao(velha, tarefa) == ("recente", 40)
    # a DESCOBERTA da atualização não entra na banda: é outra pista, barata
    assert pi.faixa_e_prioridade(5, fonte="pncp_descoberta") == ("atualizacao", 10)


class _RpcFalso:
    def __init__(self, erro_banda=None):
        self.chamadas, self.erro_banda = [], erro_banda

    def rpc(self, nome, params):
        self.chamadas.append((nome, params))
        rpc = self

        class _Exec:
            def execute(self):
                if nome == "precos_pncp_reservar_banda" and rpc.erro_banda:
                    raise rpc.erro_banda
                return type("R", (), {"data": [{"id": 1, "rpc": nome}]})()
        return _Exec()


def test_banco_sem_a_0063_usa_a_reserva_comum_e_avisa_uma_vez(capsys):
    cliente = _RpcFalso(RuntimeError(
        "{'code': 'PGRST202', 'message': 'Could not find the function "
        "public.precos_pncp_reservar_banda'}"))
    fila = pi.FilaSupabase(cliente)
    for _ in range(3):
        assert fila.reservar_banda("d", ["pncp_contratacao"], 3, 600, 7)[0]["rpc"] == \
            "precos_pncp_reservar"
    nomes = [n for n, _ in cliente.chamadas]
    assert nomes.count("precos_pncp_reservar_banda") == 1
    assert capsys.readouterr().out.count("reserva_sem_banda") == 1


def test_com_a_0063_passa_a_prioridade_minima_e_outro_erro_nao_e_engolido():
    cliente = _RpcFalso()
    fila = pi.FilaSupabase(cliente)
    fila.reservar_banda("d", ["pncp_contratacao"], 3, 600, pi.BANDA_ATUALIZACAO)
    assert cliente.chamadas == [("precos_pncp_reservar_banda", {
        "p_dono": "d", "p_fontes": ["pncp_contratacao"], "p_limite": 3, "p_lease_s": 600,
        "p_prioridade_minima": pi.BANDA_ATUALIZACAO})]
    fila = pi.FilaSupabase(_RpcFalso(RuntimeError("canceling statement due to statement timeout")))
    with pytest.raises(RuntimeError, match="statement timeout"):
        fila.reservar_banda("d", ["pncp_contratacao"], 3, 600, 7)


def test_pista_do_compras_gov_nao_usa_a_banda(monkeypatch):
    class _SemBanda(pi.FilaEmMemoria):
        def reservar_banda(self, *a, **k):
            raise AssertionError("o Compras.gov não tem fatia")
    fila = _SemBanda()
    fila.criar([{"campanha": "c", "fonte": "comprasgov_lote", "particao": "2026-12-01"}])
    monkeypatch.setattr(pi, "executar", lambda tarefa, **_: "concluida")
    servico = pi.Servico(fila=fila, lote=pi.ComprasGovLote(pi.ClienteHttp(pi.Limitador(1000))),
                         armazem=None, dono="a",
                         fontes_da_pista=("comprasgov_lote",))
    assert servico.passo() == 1
