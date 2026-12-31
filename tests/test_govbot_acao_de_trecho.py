"""
Reescrita de um trecho: a ação oferecida ao motor tem de caber no alvo.

Medido em produção em 31/12/2026: o mesmo pedido ("Reescreva este trecho…")
passou uma vez e foi recusado na outra com "campo desconhecido não é
substituível" — o motor escolheu a ação de campo de formulário para um
parágrafo do DFD, porque as dez ações eram oferecidas sempre, e a nova
tentativa não dizia qual era a certa. Aqui, com motor sintético.
"""

import json

import pytest

from src import govbot

TEXTO = "# 2. JUSTIFICATIVA\n\nA contratação temporária atende ao ensaio autorizado."
PEDIDO = "Reescreva este trecho com linguagem mais objetiva."
NOVO = "A contratação temporária atende ao ensaio."
CAMPO = {"suggest_field", "replace_form_field"}
BLOCO = {"suggest_section_patch", "apply_section_patch"}


@pytest.fixture
def trecho():
    path = "dfd/clausula/2/1"
    return path, govbot.montar_contexto_minimo(etapa=1, documentos={"dfd": TEXTO}, foco=path)


def _json(intent, target, payload):
    return json.dumps({"intent": intent, "response": "Sugiro esta redação.",
                       "target": target, "payload": payload, "sources": []})


def _como_campo(path):
    """A resposta que o motor deu em produção: ação de campo, alvo de trecho."""
    return _json("suggest_field", path, {"value": NOVO, "reason": "Mais direto."})


def _como_trecho(path):
    return _json("suggest_section_patch", path, {"new_value": NOVO, "reason": "Mais direto."})


def _oferecidas(contexto, **k):
    return set(json.loads(govbot.montar_prompt(contexto, PEDIDO, **k)[1])["allowlist"])


# ---------------------------------------------------------------------------
# O que se oferece ao motor
# ---------------------------------------------------------------------------
def test_com_trecho_em_foco_nao_oferece_acao_de_campo(trecho):
    path, contexto = trecho
    assert contexto.bloco_em_foco == path
    acoes = _oferecidas(contexto)
    assert not acoes & CAMPO and BLOCO <= acoes
    assert acoes <= set(govbot.ACOES_PERMITIDAS) and "explain_current" in acoes


def test_com_campo_em_foco_nao_oferece_acao_de_trecho():
    contexto = govbot.montar_contexto_minimo(dados={"justificativa": "atual"}, foco="justificativa")
    acoes = _oferecidas(contexto)
    assert CAMPO <= acoes and not acoes & BLOCO


def test_sem_foco_nao_oferece_proposta_nenhuma():
    acoes = _oferecidas(govbot.montar_contexto_minimo())
    assert not acoes & (CAMPO | BLOCO) and "explain_current" in acoes


def test_alvos_dados_por_quem_chama_mandam_na_oferta(trecho):
    # O painel do Streamlit passa a lista dele, que pode ter campo E trecho.
    path, contexto = trecho
    assert CAMPO | BLOCO <= _oferecidas(contexto, alvos_permitidos=(path, "justificativa"))


def test_instrucao_do_trecho_so_existe_com_trecho_em_foco(trecho):
    com = govbot.montar_prompt(trecho[1], PEDIDO)[0]
    sem = govbot.montar_prompt(govbot.montar_contexto_minimo(), PEDIDO)[0]
    assert "contexto.bloco_em_foco" in com and "contexto.bloco_em_foco" not in sem


# ---------------------------------------------------------------------------
# A nova tentativa
# ---------------------------------------------------------------------------
def test_nova_tentativa_diz_a_acao_e_o_alvo_e_a_proposta_sai(trecho):
    path, contexto = trecho
    pedidos = []

    def motor(_system, user, **k):
        pedidos.append((k["finalidade"], user))
        if len(pedidos) == 1:
            return _como_campo(path)
        # Só acerta se a correção disser o que fazer, como o motor de verdade.
        correcao = user.rsplit("\n\n", 1)[-1]
        certo = "intent suggest_section_patch" in correcao and f"target {path} " in correcao
        return _como_trecho(path) if certo else _como_campo(path)

    saida = govbot.consultar_ia(contexto, PEDIDO, motor)
    assert [f for f, _ in pedidos] == ["govbot", "govbot_json_repair"]
    assert saida.action == "suggest_section_patch" and saida.target == path
    assert saida.payload["new_value"] == NOVO
    correcao = pedidos[1][1].rsplit("\n\n", 1)[-1]
    assert "campo desconhecido" in correcao and "suggest_field" not in correcao


def test_insistir_na_acao_errada_continua_recusado(trecho):
    # A conferência não afrouxou: a ação de campo num trecho nunca passa.
    path, contexto = trecho
    chamadas = []

    def motor(*_a, **_k):
        chamadas.append(1)
        return _como_campo(path)

    saida = govbot.consultar_ia(contexto, PEDIDO, motor)
    assert len(chamadas) == 2
    assert saida.action == "explain_current" and not saida.payload
    assert saida.response == govbot.RESPOSTA_REDACAO_RECUSADA


# ---------------------------------------------------------------------------
# O que a pessoa lê quando nada passou
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("pedido", [
    PEDIDO, "Melhore o texto", "Resuma este parágrafo", "Simplifique", "Corrija a redação",
    "Pode reformular?", "Quero uma nova redação",
])
def test_reescrita_recusada_nao_manda_citar_assunto_juridico(trecho, pedido):
    saida = govbot.consultar_ia(trecho[1], pedido, lambda *a, **k: "não é JSON")
    assert saida.response == govbot.RESPOSTA_REDACAO_RECUSADA
    assert "dispensa" not in saida.response


def test_pergunta_sobre_o_trecho_mantem_a_resposta_sem_lastro(trecho):
    saida = govbot.consultar_ia(trecho[1], "Como escrevo a justificativa?", lambda *a, **k: "não é JSON")
    assert saida.response == govbot.RESPOSTA_SEM_LASTRO


def test_reescrita_sem_trecho_em_foco_nao_fala_em_trecho():
    saida = govbot.consultar_ia(govbot.montar_contexto_minimo(), PEDIDO, lambda *a, **k: "não é JSON")
    assert saida.response == govbot.RESPOSTA_SEM_LASTRO
