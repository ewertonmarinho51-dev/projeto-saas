"""
Lote da cotação automática: desfecho por item, falha na trilha e
"Reprocessar pendentes" (cotação multiportal, PR 3, 10/11/2026).

O que estas provas guardam:

* cada item termina com UM desfecho acionável (pronto para revisão,
  revisar similaridade, revisar CV, amostra insuficiente, sem referência
  compatível, falha técnica), mais os motivos adicionais (consulta parcial);
  indisponibilidade de fonte não se confunde com pesquisa sem preço;
* a exceção de um item não fica só no retorno do lote: vai para a trilha;
* a cotação automática volta SOZINHA ao item pendente quando há dado novo
  aplicável (fonte nova, item alterado, falha transitória) — nunca ao
  concluído — e preserva a decisão de pessoa;
* sem dado novo, rodar de novo não refaz nem duplica referência;
* "Concluir cotação" aceita junto as propostas aptas pelo perfil.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.precos import cotacoes, estados, execucao
from src.precos import repositorio as repo
from src.precos.fontes import Desfecho, ResultadoBusca
from src.precos.modelo import Fonte
from tests.cotacoes_apoio import ligar_banco_falso
from tests.test_cotacao_equivalencia import _ref
from tests.test_cotacoes_g2_servico import CTX

FONTE = Fonte("compras_gov_precos", "Compras.gov", "sistema_oficial")
FONTE_B = Fonte("pncp", "PNCP", "contratacao_similar")


def _r(**kw):
    base = dict(item_id="i", modo="automatico", diagnostico="ok")
    return cotacoes.ResultadoPesquisa(**{**base, **kw})


# ---------------------------------------------------------------------------
# Desfecho por item
# ---------------------------------------------------------------------------
def test_desfechos_distinguiveis():
    assert _r().desfecho == "pronto_para_revisao"
    assert _r(diagnostico="fonte_indisponivel").desfecho == "falha_tecnica"
    assert _r(diagnostico="zero_resultados").desfecho == "sem_referencia_compativel"
    assert _r(diagnostico="sem_comparaveis").desfecho == "sem_referencia_compativel"
    assert _r(diagnostico="amostra_insuficiente").desfecho == "amostra_insuficiente"
    assert _r(barreira_cv={"aprovada": False, "quantidade": 3}).desfecho == "revisar_cv"
    # série proposta abaixo do mínimo: amostra curta, não dispersão
    assert _r(barreira_cv={"aprovada": False, "motivo": "cv_indisponivel",
                           "quantidade": 1}).desfecho == "amostra_insuficiente"
    assert _r(barreira_cv={"aprovada": False, "quantidade": 2}).desfecho == "amostra_insuficiente"
    # CV aprovado com preço atípico à espera de decisão: não conta como pronto
    from types import SimpleNamespace
    assert _r(estimativa=SimpleNamespace(pendencias=["1 preço(s) atípico(s) aguardam decisão"])
              ).desfecho == "revisar_atipico"
    # há candidato similar à espera do servidor: a ação é revisar similaridade
    assert _r(diagnostico="sem_comparaveis",
              equivalencias={"similar": 2}).desfecho == "revisar_similaridade"
    assert _r(diagnostico="amostra_insuficiente",
              equivalencias={"similar": 1}).desfecho == "revisar_similaridade"


def test_sem_preco_com_fonte_caida_e_consulta_parcial_e_volta_sozinho():
    # 14/12/2026: 35 dos 39 "sem referência" do lote de 12/12 eram o índice
    # do PNCP em tempo esgotado. Falta de preço com fonte caída é
    # transitória, não ausência.
    caida = {"compras_gov_precos": Desfecho.SEM_RESULTADO.value, "pncp": Desfecho.FALHA.value}
    for diagnostico in ("zero_resultados", "sem_comparaveis", "amostra_insuficiente"):
        r = _r(diagnostico=diagnostico, desfechos=caida)
        assert r.desfecho == "consulta_parcial", diagnostico
        assert "consulta_parcial" not in r.motivos_extras
        assert execucao.reavaliar_pendencia(
            {"estado": "pending"}, {"desfecho": r.desfecho, "assinatura": "a"}, "a")
    # com todas as fontes de pé, continua sendo ausência de preço
    assert _r(diagnostico="zero_resultados").desfecho == "sem_referencia_compativel"
    # similar à espera do servidor continua pedindo revisão, com o aviso extra
    r = _r(diagnostico="sem_comparaveis", desfechos=caida, equivalencias={"similar": 1})
    assert r.desfecho == "revisar_similaridade" and "consulta_parcial" in r.motivos_extras


def test_motivos_adicionais_sem_contar_o_item_duas_vezes():
    r = _r(desfechos={"compras_gov_precos": Desfecho.COM_PRECOS.value,
                      "pncp": Desfecho.FALHA.value},
           equivalencias={"similar": 1, "equivalente": 3})
    assert r.desfecho == "pronto_para_revisao"
    assert r.motivos_extras == ["consulta_parcial", "revisar_similaridade"]
    assert set(cotacoes.PENDENTES) == set(cotacoes.DESFECHOS) - {"pronto_para_revisao"}


# ---------------------------------------------------------------------------
# Quem o "Reprocessar pendentes" pega
# ---------------------------------------------------------------------------
def test_precisa_de_reprocesso():
    r = execucao.precisa_de_reprocesso
    assert r({"estado": "pending"}) and r({"estado": "error"})
    assert r({"estado": "incomplete", "preco_estimado": None})
    assert r({"estado": "review", "preco_estimado": None})
    assert r({"estado": "review", "preco_estimado": "10",
              "estatisticas": {"barreira_cv": {"aprovada": False}}})
    assert not r({"estado": "review", "preco_estimado": "10",
                  "estatisticas": {"barreira_cv": {"aprovada": True}}})
    assert not r({"estado": "complete", "preco_estimado": None})   # aceito


# ---------------------------------------------------------------------------
# Pelo domínio
# ---------------------------------------------------------------------------
class _Fonte:
    fonte = FONTE

    def __init__(self, valores=("24.90", "25.40", "26.10"), fonte=FONTE):
        self.valores = list(valores)
        self.fonte = fonte
        self.chamadas = 0

    def pesquisar(self, consulta):
        self.chamadas += 1
        return ResultadoBusca(fonte=self.fonte, referencias=[
            _ref("PAPEL SULFITE A4 75 G/M2 500 FOLHAS", valor=v, ident=f"{self.fonte.id}{i}",
                 fonte=self.fonte)
            for i, v in enumerate(self.valores)])


ITEM = {"descricao": "papel sulfite A4 75 g/m², 500 folhas", "unidade": "RESMA",
        "quantidade": "10"}


def _cotacao(monkeypatch, n=2):
    cliente = ligar_banco_falso(monkeypatch)
    c = cotacoes.criar_cotacao(CTX, {"nome": "Lote", "data_base": "2026-10-01"})
    itens = [cotacoes.salvar_item(CTX, str(c["id"]), {**ITEM, "descricao": f"{ITEM['descricao']}"})
             for _ in range(n)]
    return cliente, str(c["id"]), [str(i["id"]) for i in itens]


def test_falha_de_um_item_vai_para_a_trilha(monkeypatch):
    cliente, cid, (i1, i2) = _cotacao(monkeypatch)
    verdadeira = cotacoes.pesquisar_item

    def quebra_no_primeiro(ctx, cotacao_id, item_id, **kw):
        if item_id == i1:
            raise estados.TransicaoInvalida("rodada anterior interrompida")
        return verdadeira(ctx, cotacao_id, item_id, **kw)

    monkeypatch.setattr(cotacoes, "pesquisar_item", quebra_no_primeiro)
    resultados, restantes = cotacoes.pesquisar_em_lote(
        CTX, cid, modo="automatico", tamanho=5, fontes=[_Fonte()])
    assert restantes == 0
    assert {r.item_id: r.desfecho for r in resultados}[i1] == "falha_tecnica"
    falhas = [e for e in cliente.tabelas["pesquisa_preco_eventos"]
              if e["tipo"] == "busca_falhou" and e["item_id"] == i1]
    assert falhas and falhas[0]["payload"]["desfecho"] == "falha_tecnica"
    assert "TransicaoInvalida" in falhas[0]["payload"]["erro"]
    # o outro item foi pesquisado e o desfecho também está na trilha
    feito = [e for e in cliente.tabelas["pesquisa_preco_eventos"]
             if e["tipo"] == "busca_concluida" and e["item_id"] == i2][-1]
    assert feito["payload"]["desfecho"] == "pronto_para_revisao"


def test_dado_novo_reavalia_o_pendente_e_preserva_aceito_e_decisao_de_pessoa(monkeypatch):
    cliente, cid, (i1, i2) = _cotacao(monkeypatch)
    curta = _Fonte(("24.90", "25.40"))
    # primeira rodada: amostra curta (2 preços) → os dois sem preço proposto
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[curta])
    assert all(execucao.precisa_de_reprocesso(repo.obter_item(i)) for i in (i1, i2))
    # o servidor concluiu i1 (aceite humano, p. ex. com cotação direta)
    next(i for i in cliente.tabelas["pesquisa_preco_itens"]
         if str(i["id"]) == i1)["estado"] = "complete"
    # e retira uma referência de i2 à mão
    ref_i2 = repo.listar_referencias(i2)[0]
    cotacoes.alterar_status_referencia(CTX, cid, i2, str(ref_i2["id"]), incluir=False,
                                       motivo="marca fora da especificação")
    # sem dado novo, a automática não volta a ninguém
    resultados, _ = cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5,
                                               fontes=[curta])
    assert resultados == [] and curta.chamadas == 4   # 2 itens × 2 fases, só a 1ª vez
    # chegou fonte nova (dado aplicável): o pendente volta sozinho
    nova = _Fonte(("25.00", "25.80"), fonte=FONTE_B)
    resultados, _ = cotacoes.pesquisar_em_lote(
        CTX, cid, modo="automatico", tamanho=5, fontes=[curta, nova])
    assert [r.item_id for r in resultados] == [i2]          # i1 aceito não entra
    assert repo.obter_item(i1)["estado"] == "complete"
    retirada = next(l for l in repo.listar_referencias(i2) if l["id"] == ref_i2["id"])
    assert retirada["status"] == "rejected"                 # decisão de pessoa
    assert resultados[0].desfecho == "pronto_para_revisao"


def test_item_alterado_e_falha_transitoria_reavaliam(monkeypatch):
    cliente, cid, (i1,) = _cotacao(monkeypatch, n=1)
    fonte = _Fonte(("24.90",))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    assert cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5,
                                      fontes=[fonte])[0] == []
    # o servidor corrige a descrição: assinatura nova → volta
    linha = next(i for i in cliente.tabelas["pesquisa_preco_itens"] if str(i["id"]) == i1)
    linha["descricao"] = "papel sulfite A4 75 g/m², resma com 500 folhas"
    assert len(cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5,
                                          fontes=[fonte])[0]) == 1
    # falha transitória gravada: volta mesmo sem dado novo
    ultima = execucao.ultima_busca_por_item(repo.buscas_da_pesquisa(cid))[i1]
    assert execucao.reavaliar_pendencia(repo.obter_item(i1),
                                        {**ultima, "desfecho": "falha_tecnica"},
                                        ultima["assinatura"])
    assert not execucao.reavaliar_pendencia(repo.obter_item(i1), ultima,
                                            ultima["assinatura"])


def test_rodar_de_novo_sem_dado_novo_nao_duplica_referencia(monkeypatch):
    cliente, cid, _ = _cotacao(monkeypatch, n=1)
    fonte = _Fonte(("24.90", "25.40"))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    antes = len(cliente.tabelas["pesquisa_preco_referencias"])
    for _ in range(2):
        cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    assert len(cliente.tabelas["pesquisa_preco_referencias"]) == antes
    assert fonte.chamadas == 2          # inicial + variantes locais, uma vez


def test_concluir_cotacao_aceita_as_propostas_aptas(monkeypatch):
    cliente, cid, (apto, curto) = _cotacao(monkeypatch)
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, item_ids=[apto],
                               fontes=[_Fonte()])
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, item_ids=[curto],
                               fontes=[_Fonte(("24.90",))])
    assert cotacoes.proposta_apta(repo.obter_item(apto))
    assert not cotacoes.proposta_apta(repo.obter_item(curto))
    # a cotação não conclui com item faltando, mas a apta foi aceita no ato
    with pytest.raises(cotacoes.ErroCotacao, match="faltam"):
        cotacoes.concluir_cotacao(CTX, cid, aceitar_aptas=True)
    assert repo.obter_item(apto)["estado"] == "complete"
    aceite = [e for e in cliente.tabelas["pesquisa_preco_eventos"]
              if e["tipo"] == "item_concluido" and e["item_id"] == apto]
    assert aceite and "proposta apta" in aceite[0]["descricao"]
    # sem o aceite das aptas (rota antiga), nada é concluído sozinho
    cliente2, cid2, (outro,) = _cotacao(monkeypatch, n=1)
    cotacoes.pesquisar_em_lote(CTX, cid2, modo="automatico", tamanho=5, fontes=[_Fonte()])
    with pytest.raises(cotacoes.ErroCotacao):
        cotacoes.concluir_cotacao(CTX, cid2)
    assert repo.obter_item(outro)["estado"] == "review"


def test_proposta_com_cv_reprovado_ou_pendencia_nao_e_apta():
    base = {"estado": "review", "preco_estimado": "10"}
    assert cotacoes.proposta_apta(base)
    assert not cotacoes.proposta_apta({**base, "barreira_cv": {"aprovada": False}})
    assert not cotacoes.proposta_apta({**base, "estatisticas": {"pendencias": ["discrepante"]}})
    assert not cotacoes.proposta_apta({**base, "preco_estimado": None})
    assert not cotacoes.proposta_apta({**base, "estado": "complete"})


def test_somas_do_lote_fecham(monkeypatch):
    _, cid, ids = _cotacao(monkeypatch, n=3)
    resultados, _ = cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=10,
                                               fontes=[_Fonte()])
    desfechos = [r.desfecho for r in resultados]
    assert len(desfechos) == len(ids) == len(set(r.item_id for r in resultados))
    assert sum(1 for d in desfechos if d in cotacoes.PENDENTES) + \
        desfechos.count("pronto_para_revisao") == len(ids)
    assert all(Decimal(str(repo.obter_item(i)["preco_estimado"])) > 0 for i in ids)


def test_preco_proposto_pela_automatica_com_regra_antiga_volta_uma_vez(monkeypatch):
    # produção, 28/11/2026: cestas montadas com a equivalência antiga tinham
    # referência de outro diâmetro; o item "pronto" nunca voltava
    cliente, cid, (i1,) = _cotacao(monkeypatch, n=1)
    fonte = _Fonte(("24.90", "25.10", "25.30"))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    item = repo.obter_item(i1)
    assert item.get("preco_estimado") not in (None, "")
    ultima = execucao.ultima_busca_por_item(repo.buscas_da_pesquisa(cid))[i1]
    assert ultima["modo"] == "automatico"
    # mesma assinatura: não volta; regra nova (outra assinatura): volta
    assert not execucao.reavaliar_pendencia(item, ultima, ultima["assinatura"])
    assert execucao.reavaliar_pendencia(item, ultima, "assinatura-da-regra-nova")
    # busca manual é do servidor: não volta
    assert not execucao.reavaliar_pendencia(item, {**ultima, "modo": "manual"},
                                            "assinatura-da-regra-nova")
    # concluído nunca volta
    assert not execucao.reavaliar_pendencia({**item, "estado": "complete"}, ultima,
                                            "assinatura-da-regra-nova")
    # no lote: a versão da equivalência mudou → o item entra uma vez, e só uma
    from src.precos import equivalencia

    monkeypatch.setattr(equivalencia, "VERSAO", "regra-nova-de-teste")
    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte]) == [i1]
    resultados, _ = cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5,
                                               item_ids=[i1], fontes=[fonte])
    assert [r.item_id for r in resultados] == [i1]
    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte]) == []


def test_rodada_do_fim_do_lote_nao_reconsulta_o_que_o_lote_ja_fez(monkeypatch):
    # produção, 29/11/2026: a rodada final reconferia no índice os ~350
    # pendentes recém-pesquisados (~18 min) só para achar zero item novo
    cliente, cid, (i1, i2) = _cotacao(monkeypatch)
    fonte = _Fonte(("24.90",))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    conferidos = []
    monkeypatch.setattr(cotacoes, "_novidades_em_paralelo",
                        lambda pares, fontes: conferidos.extend(pares) or set())
    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte],
                                    excluir={i1, i2}) == []
    assert conferidos == []


class _RespostaDaSonda:
    """O que `sondar_novidade` devolve, no formato do registro real."""

    def __init__(self, novidade, *, recuperavel=False):
        self.novidade = novidade
        self.recuperavel = recuperavel

    def para_registro(self):
        return {"versao": "sonda-teste", "novidade": self.novidade, "completo": True,
                "motivos": [f"motivo {self.novidade}"],
                "grupos": [{"chamadas": 2, "vistas": 7}, {"chamadas": 1, "vistas": 3}]}


def test_resposta_da_sonda_vai_para_a_trilha_uma_vez_por_resposta(monkeypatch):
    # produção, 18/12/2026: a sonda paginada respondia "não" e nada ficava
    # na trilha; só o log do banco provava que a consulta existiu
    from src.precos import sonda

    cliente, cid, (i1, i2) = _cotacao(monkeypatch)
    fonte = _Fonte(("24.90",))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    resposta = {i1: sonda.NAO, i2: sonda.SIM}
    monkeypatch.setattr(cotacoes, "sondar_novidade",
                        lambda item, ultima, fontes: _RespostaDaSonda(resposta[str(item["id"])]))
    gravados = []
    verdadeira = repo.registrar_evento
    monkeypatch.setattr(repo, "registrar_evento",
                        lambda *a, **kw: gravados.append((a, kw)) or verdadeira(*a, **kw))

    assert cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte]) == [i2]
    (args, kw), = [g for g in gravados if g[0][1] == "busca_registrada"]
    itens = {i["item_id"]: i for i in kw["payload"]["sonda"]["itens"]}
    assert itens[i1]["novidade"] == sonda.NAO and not itens[i1]["reabre"]
    assert itens[i2]["novidade"] == sonda.SIM and itens[i2]["reabre"]
    assert itens[i1]["chamadas"] == 3 and itens[i1]["vistas"] == 10
    assert kw["payload"]["sonda"]["versao"] == "sonda-teste"
    assert "2 item(ns) conferido(s), 1 reaberto(s)" in kw["descricao"]
    assert any(e["tipo"] == "busca_registrada" for e in cliente.tabelas["pesquisa_preco_eventos"])

    # mesma resposta: mesma chave (o banco não duplica); resposta nova: chave nova
    cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte])
    resposta[i2] = sonda.NAO
    cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte])
    chaves = [kw["idempotency_key"] for a, kw in gravados if a[1] == "busca_registrada"]
    assert chaves[0] == chaves[1] != chaves[2]


def test_falha_ao_gravar_a_sonda_nao_derruba_a_rodada(monkeypatch):
    from src.precos import sonda

    cliente, cid, (i1, i2) = _cotacao(monkeypatch)
    fonte = _Fonte(("24.90",))
    cotacoes.pesquisar_em_lote(CTX, cid, modo="automatico", tamanho=5, fontes=[fonte])
    monkeypatch.setattr(cotacoes, "sondar_novidade",
                        lambda item, ultima, fontes: _RespostaDaSonda(sonda.SIM))

    def quebra(*a, **kw):
        raise RuntimeError("trilha fora do ar")

    monkeypatch.setattr(repo, "registrar_evento", quebra)
    assert sorted(cotacoes.recorte_do_lote(cid, modo="automatico", fontes=[fonte])) == sorted([i1, i2])


def _contar_idas(monkeypatch, cliente):
    """Quantas vezes o repositório vai ao banco."""
    idas = []
    tipo = type(cliente.table("pesquisa_preco_itens"))
    real = tipo.execute
    monkeypatch.setattr(tipo, "execute", lambda s: (idas.append(s.nome), real(s))[1])
    return idas


def test_cotacao_grande_conclui_e_le_referencias_em_poucas_idas(monkeypatch):
    """Produção, 26/12/2026: uma ida ao banco por item estourava o tempo da
    tela já na emissão de 6 itens; com 380, concluir levaria minutos."""
    cliente, cid, ids = _cotacao(monkeypatch, n=120)
    for linha in cliente.tabelas["pesquisa_preco_itens"]:
        linha.update(estado="review", preco_estimado="10.00", estatisticas={}, desfechos={})
    refs = cliente.tabelas["pesquisa_preco_referencias"]
    refs += [{"id": f"r{i}-{n}", "item_id": i, "score": "1", "status": "selected"}
             for i in ids for n in range(3)]
    um_a_um = {i: repo.listar_referencias(i) for i in ids}

    idas = _contar_idas(monkeypatch, cliente)
    assert repo.referencias_dos_itens(ids, pagina=40) == um_a_um   # atravessa páginas
    idas.clear()
    assert repo.referencias_dos_itens(ids) == um_a_um
    assert len(idas) <= 3

    idas.clear()
    cotacoes.concluir_cotacao(CTX, cid, aceitar_aptas=True)
    assert len(idas) < 20
    assert {i["estado"] for i in cliente.tabelas["pesquisa_preco_itens"]} == {"complete"}
    aceites = [e for e in cliente.tabelas["pesquisa_preco_eventos"] if e["tipo"] == "item_concluido"]
    assert sorted(e["item_id"] for e in aceites) == sorted(ids)
    assert {e["ator"] for e in aceites} == {CTX.auth_user_id}
