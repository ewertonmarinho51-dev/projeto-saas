"""
Cotação externa pela API: a porta sem conta e o lado do servidor.

Aqui, com PostgREST simulado, o que é da API: segredo só no corpo, limite,
anexo conferido antes de gravar e ao baixar, só duas funções sem conta,
decisão e corrida entre dois servidores. Isolamento, prazo e envio único são
do banco: `tests_rls/test_rls_cotacao_externa.py` e `tests/test_migracao_0068.py`.
"""

import base64
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from govconect_api import cotacao_externa
from govconect_api.limites import Limitador
from src import db
from src.precos import cotacao, cotacoes
from src.precos import repositorio as repo

from apoio_jwt import TENANT_A, USUARIO_A, Emissor, PostgrestFalso
from test_precos_escrita import OUTRO, P, _api, _h

SEGREDO = "s" * 43
CNPJ = "11.222.333/0001-81"
ITEM, PRECO, RESP = (str(uuid.uuid4()) for _ in range(3))
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 30
AGORA = datetime.now(timezone.utc)
AMANHA = (AGORA + timedelta(days=2)).date().isoformat()
BASE = "/api/v1/cotacao-externa"


@pytest.fixture
def emissor():
    return Emissor()


@pytest.fixture(autouse=True)
def _ligada(monkeypatch):
    monkeypatch.setattr(db, "flag_ativa", lambda nome: nome == "precos_cotacao_externa")


def _resposta(**extra):
    return {"segredo": SEGREDO, "chave": str(uuid.uuid4()), "cnpj": CNPJ, "respondente": "Pessoa Fictícia",
            "itens": [{"item_id": ITEM, "valor_unitario": "12.34", "unidade": "UN", "valida_ate": AMANHA}],
            **extra}


def _banco(abrir=None, responder=None):
    b = PostgrestFalso()
    for _ in range(3):
        b.responder("POST", "cotacao_externa_abrir", 200, abrir or {
            "estado": "aberto", "orgao": "Município Fictício", "fornecedor": "Fornecedor", "solicitacao": "Ofício 1",
            "expira_em": AMANHA, "itens": [{"id": ITEM, "numero": 1, "descricao": "CANETA", "unidade": "UN",
                                            "quantidade": "10"}]})
        b.responder("POST", "cotacao_externa_responder", 200, responder or {
            "estado": "recebido", "protocolo": "CE-1", "recebida_em": AGORA.isoformat(), "itens": 1})
    return b


# -- a porta sem conta ------------------------------------------------------
def test_abre_sem_conta_e_o_segredo_nao_vai_em_endereco(emissor):
    b = _banco()
    r = _api(emissor, b).post(f"{BASE}/convite", json={"segredo": SEGREDO})
    assert r.status_code == 200 and r.json()["itens"][0]["descricao"] == "CANETA"
    (chamada,) = b.chamadas
    assert "authorization" not in chamada.headers and SEGREDO not in str(chamada.url)


def test_convite_indisponivel_e_um_404_so(emissor):
    api = _api(emissor, _banco(abrir={"estado": "indisponivel"}))
    r = api.post(f"{BASE}/convite", json={"segredo": SEGREDO})
    assert r.status_code == 404 and "vencido ou cancelado" in r.json()["message"]
    assert api.post(f"{BASE}/convite", json={"segredo": "curto"}).status_code == 422


def test_resposta_vira_recibo_com_valor_exato(emissor):
    b = _banco()
    r = _api(emissor, b).post(f"{BASE}/resposta", json=_resposta())
    assert r.status_code == 200 and r.json()["protocolo"] == "CE-1"
    enviado = json.loads(b.chamadas[-1].content)
    assert enviado["p_cnpj"] == "11222333000181"
    assert enviado["p_itens"][0]["valor_unitario"] == "12.34"


@pytest.mark.parametrize("troca", [
    {"valor_unitario": "0"}, {"valor_unitario": "-1"}, {"valor_unitario": "1.23456"},
    {"valor_unitario": "NaN"}, {"valor_unitario": "Infinity"}, {"valor_unitario": "9999999999"},
    {"unidade": " "}, {"valida_ate": "ontem"}, {"tenant_id": "x"}])
def test_preco_torto_nao_chega_ao_banco(emissor, troca):
    b = _banco()
    corpo = _resposta()
    corpo["itens"][0].update(troca)
    assert _api(emissor, b).post(f"{BASE}/resposta", json=corpo).status_code == 422
    assert b.chamadas == []


def test_item_repetido_e_cnpj_invalido(emissor):
    b = _banco()
    api = _api(emissor, b)
    corpo = _resposta()
    assert api.post(f"{BASE}/resposta", json={**corpo, "itens": corpo["itens"] * 2}).status_code == 422
    assert api.post(f"{BASE}/resposta", json={**corpo, "cnpj": "11.222.333/0001-82"}).status_code == 422
    assert b.chamadas == []


@pytest.mark.parametrize("nome,dados", [
    ("proposta.pdf", b"MZ\x90\x00 executavel"), ("proposta.exe", PNG), ("planilha.xlsm", b"PK\x03\x04"),
    ("proposta.svg", b"<svg onload='x()'/>")])
def test_anexo_que_nao_e_proposta_e_recusado_antes_de_gravar(emissor, nome, dados):
    b = _banco()
    r = _api(emissor, b).post(f"{BASE}/resposta", json=_resposta(
        anexo_nome=nome, anexo_base64=base64.b64encode(dados).decode()))
    assert r.status_code == 422 and "PDF, PNG ou JPEG" in r.json()["message"]
    assert [c.url.path.rsplit("/", 1)[-1] for c in b.chamadas] == ["cotacao_externa_abrir"]


def test_sem_convite_aberto_o_anexo_nem_e_lido(emissor, monkeypatch):
    monkeypatch.setattr(cotacao_externa, "_conferir_anexo", lambda *a: pytest.fail("leu"))
    api = _api(emissor, _banco(abrir={"estado": "indisponivel"}))
    r = api.post(f"{BASE}/resposta", json=_resposta(anexo_nome="a.png",
                                                    anexo_base64=base64.b64encode(PNG).decode()))
    assert r.status_code == 404


def test_erro_do_banco_nao_vaza(emissor):
    b = PostgrestFalso()
    b.responder("POST", "cotacao_externa_responder", 409,
                {"code": "23503", "message": "violates foreign key", "details": "tabela interna"})
    r = _api(emissor, b).post(f"{BASE}/resposta", json=_resposta())
    assert r.status_code == 422 and "foreign" not in r.text and "tabela" not in r.text


def test_limite_por_convite_e_total(emissor):
    api = _api(emissor, _banco())
    api.app.state.limitador_externo = (Limitador(3), Limitador(2))
    pedir = lambda s: api.post(f"{BASE}/convite", json={"segredo": s * 43}).status_code  # noqa: E731
    assert [pedir("a"), pedir("a"), pedir("a")] == [200, 200, 429]
    r = api.post(f"{BASE}/convite", json={"segredo": "b" * 43})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1      # total esgotado


def test_cliente_sem_conta_so_chama_as_duas_funcoes():
    with pytest.raises(ValueError):
        PostgrestFalso().cliente().chamar_sem_conta("cotacao_convite_criar", {})


# -- o servidor ---------------------------------------------------------------
CONVITE = {"fornecedor": "Fornecedor Fictício", "cnpj": CNPJ, "solicitacao": "Ofício TESTE 1/2026",
           "justificativa": "fornecedor do ramo na região", "prazo_dias": 10, "itens": [ITEM]}


def _pesquisa(b, dono=USUARIO_A):
    b.responder("GET", "pesquisas_preco", 200, [{"id": P, "auth_user_id": dono}])
    return b


def test_convite_devolve_o_segredo_uma_vez_e_grava_o_hash(emissor):
    import hashlib

    b = _pesquisa(PostgrestFalso())
    b.responder("POST", "cotacao_convite_criar", 200, str(uuid.uuid4()))
    r = _api(emissor, b).post(f"/api/v1/precos/pesquisas/{P}/convites", json=CONVITE, headers=_h(emissor))
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    segredo, enviado = r.json()["segredo"], json.loads(b.chamadas[-1].content)
    assert enviado["p_segredo_sha256"] == hashlib.sha256(segredo.encode()).hexdigest()
    assert segredo not in b.chamadas[-1].content.decode() and len(segredo) == 43


def test_colega_nao_convida_e_flag_desligada_e_404(emissor, monkeypatch):
    url = f"/api/v1/precos/pesquisas/{P}/convites"
    assert _api(emissor, _pesquisa(PostgrestFalso(), OUTRO)).post(
        url, json=CONVITE, headers=_h(emissor)).status_code == 403
    monkeypatch.setattr(db, "flag_ativa", lambda nome: False)
    b = _pesquisa(PostgrestFalso())
    assert _api(emissor, b).post(url, json=CONVITE, headers=_h(emissor)).status_code == 404
    assert _api(emissor, _pesquisa(PostgrestFalso())).get(url, headers=_h(emissor)).json() == {
        "ligada": False, "convites": []}


def test_anexo_e_conferido_de_novo_ao_baixar(emissor):
    def baixar(dados):
        b = PostgrestFalso()
        b.responder("GET", "cotacao_respostas", 200, [{"protocolo": 'CE-1"\r\nx', "anexo_nome": "p.png"}])
        b.responder("POST", "cotacao_resposta_anexo", 200, base64.b64encode(dados).decode())
        return _api(emissor, b).get(f"/api/v1/precos/respostas/{RESP}/anexo", headers=_h(emissor))

    bom = baixar(PNG)
    assert bom.status_code == 200 and bom.headers["content-type"] == "image/png"
    assert bom.headers["content-disposition"] == 'attachment; filename="proposta-CE-1x.png"'
    assert baixar(b"<html><script>").status_code == 422


def _linha(decisao="pendente", valida=AMANHA):
    return {"id": PRECO, "item_id": ITEM, "valor_unitario": 12.34, "unidade": "UN", "valida_ate": valida,
            "marca": None, "observacao": None, "decisao": decisao, "cotacao_respostas": {
                "protocolo": "CE-1", "respondente": "Pessoa", "recebida_em": AGORA.isoformat(),
                "anexo_nome": None, "anexo_sha256": None, "anexo_bytes": None, "cotacao_convites": {
                    "pesquisa_id": P, "fornecedor": "Fornecedor Fictício", "cnpj": "11222333000181",
                    "solicitacao": "Ofício TESTE 1/2026", "justificativa": "fornecedor do ramo na região"}}}


@pytest.fixture
def cesta_falsa(monkeypatch):
    feito = {"incluidas": [], "retiradas": []}
    monkeypatch.setattr(repo, "obter_pesquisa", lambda pid: {
        "id": pid, "estado": "review", "data_base": "2026-01-01", "perfil_normativo": "lei_14133"})
    monkeypatch.setattr(repo, "obter_item", lambda iid: {
        "id": iid, "numero": 1, "descricao": "CANETA", "unidade": "UN", "estado": feito.get("estado", "review")})
    monkeypatch.setattr(cotacao, "registrar", lambda p, i, ref, *a, **k: feito["incluidas"].append(ref))
    monkeypatch.setattr(repo, "listar_referencias", lambda iid: [{"id": "r1", "id_externo": f"cotext-{PRECO}"}])
    monkeypatch.setattr(cotacoes, "alterar_status_referencia",
                        lambda *a, **k: feito["retiradas"].append((a[3], k["incluir"])))
    return feito


def _decidir(emissor, b, decisao="aceita"):
    return _api(emissor, b).post(f"/api/v1/precos/respostas-itens/{PRECO}/decisao", headers=_h(emissor),
                                 json={"decisao": decisao, "motivo": "preço compatível"})


def test_aceite_inclui_pela_cotacao_direta_e_so_depois_decide(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 200, True)
    r = _decidir(emissor, b)
    assert r.status_code == 200, r.text
    (ref,) = cesta_falsa["incluidas"]
    # a data-base é de janeiro: a resposta posterior a ela continua válida
    assert ref.id_externo == f"cotext-{PRECO}" and str(ref.valor_unitario_original) == "12.34"
    assert cotacao.admissivel(ref) and "CE-1 aceita: preço compatível" in ref.motivos[-1]
    assert json.loads(b.chamadas[-1].content)["p_referencia"] == f"cotext-{PRECO}"


def test_recusa_nao_toca_a_cesta(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 200, True)
    assert _decidir(emissor, b, "recusada").status_code == 200
    assert cesta_falsa["incluidas"] == []


def test_dois_servidores_ao_mesmo_tempo_vale_a_primeira_decisao(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 200, False)
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha("recusada")])
    r = _decidir(emissor, b)
    assert r.status_code == 409 and "recusada" in r.json()["message"]
    assert cesta_falsa["retiradas"] == [("r1", False)]


@pytest.mark.parametrize("linha,estado,esperado", [
    (_linha("aceita"), "review", 200), (_linha("recusada"), "review", 409),
    (_linha(valida="2026-01-01"), "review", 422), (_linha(), "complete", 422)])
def test_aceite_repetido_vencido_ou_de_item_concluido(emissor, cesta_falsa, linha, estado, esperado):
    cesta_falsa["estado"] = estado
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [linha])
    assert _decidir(emissor, b).status_code == esperado
    assert cesta_falsa["incluidas"] == []


def test_colega_nao_decide(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso(), OUTRO)
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    assert _decidir(emissor, b).status_code == 403 and cesta_falsa["incluidas"] == []


def test_tenant_do_token_filtra_a_pesquisa(emissor):
    b = _pesquisa(PostgrestFalso())
    _api(emissor, b).get(f"/api/v1/precos/pesquisas/{P}/convites", headers=_h(emissor))
    assert any(TENANT_A in str(c.url) for c in b.chamadas if "pesquisas_preco" in str(c.url))
