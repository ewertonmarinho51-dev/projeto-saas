"""
Cotação externa pela API: a porta sem conta e o lado do servidor.

Aqui, com PostgREST simulado, o que é da API: segredo só no corpo, limite,
anexo conferido antes de gravar e ao baixar, só duas funções sem conta,
decisão e corrida entre dois servidores. Isolamento, prazo e envio único são
do banco: `tests_rls/test_rls_cotacao_externa.py` e `tests/test_migracao_0068.py`.
"""

import base64
import io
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


def pdf(texto="PROPOSTA FICTICIA"):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), texto)
    return doc.tobytes()


PDF = pdf()
PDF_ATIVO = PDF.replace(b"/Type/Page", b"/JavaScript 1/Type/Page", 1)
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
            "cargo": "Vendas", "email": "vendas@exemplo.invalid", "confirmado": True,
            "itens": [{"item_id": ITEM, "valor_unitario": "12.34", "unidade": "UN", "valida_ate": AMANHA}],
            "anexo_nome": "proposta.pdf", "anexo_base64": base64.b64encode(PDF).decode(), **extra}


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
    assert enviado["p_itens"][0]["valor_unitario"] == "12.34" and enviado["p_confirmado"] is True
    assert enviado["p_contato"] == {"cargo": "Vendas", "email": "vendas@exemplo.invalid", "telefone": ""}


@pytest.mark.parametrize("troca", [
    {"confirmado": False}, {"cargo": ""}, {"email": "sem-arroba"}, {"anexo_base64": ""}, {"anexo_nome": ""}])
def test_sem_confirmar_sem_contato_ou_sem_pdf_nao_envia(emissor, troca):
    b = _banco()
    assert _api(emissor, b).post(f"{BASE}/resposta", json=_resposta(**troca)).status_code == 422
    assert b.chamadas == []


def test_planilha_so_com_convite_aberto_e_previa_nao_grava(emissor):
    from openpyxl import load_workbook

    b = _banco()
    api = _api(emissor, b)
    r = api.post(f"{BASE}/planilha", json={"segredo": SEGREDO})
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
    livro = load_workbook(io.BytesIO(r.content))
    livro.active["E5"] = 7.5
    saida = io.BytesIO()
    livro.save(saida)
    enviar = lambda dados: api.post(f"{BASE}/planilha/leitura", json={  # noqa: E731
        "segredo": SEGREDO, "planilha_base64": base64.b64encode(dados).decode()})
    assert enviar(saida.getvalue()).json() == {
        "precos": [{"item_id": ITEM, "valor_unitario": "7.5"}], "nao_cotados": [], "erros": []}
    livro.active["E5"] = "=1+1"
    saida = io.BytesIO()
    livro.save(saida)
    recusa = enviar(saida.getvalue())
    assert recusa.status_code == 422 and "fórmula" in recusa.json()["message"]
    assert {c.url.path.rsplit("/", 1)[-1] for c in b.chamadas} == {"cotacao_externa_abrir"}
    for estado, esperado in (({"estado": "indisponivel"}, 404), (
            {"estado": "respondido", "protocolo": "CE-1", "recebida_em": AMANHA}, 409)):
        fechada = _api(emissor, _banco(abrir=estado))
        assert fechada.post(f"{BASE}/planilha", json={"segredo": SEGREDO}).status_code == esperado


@pytest.mark.parametrize("erro,trecho", [("pdf", "PDF"), ("cnpj", "CNPJ"), ("dados", "Confira os dados")])
def test_recusa_do_banco_vira_mensagem(emissor, erro, trecho):
    r = _api(emissor, _banco(responder={"estado": "recusado", "erro": erro})).post(
        f"{BASE}/resposta", json=_resposta())
    assert r.status_code == 422 and trecho in r.json()["message"]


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
    ("proposta.svg", b"<svg onload='x()'/>"), ("proposta.png", PNG), ("proposta.pdf", PDF_ATIVO)])
def test_anexo_que_nao_e_proposta_e_recusado_antes_de_gravar(emissor, nome, dados):
    b = _banco()
    r = _api(emissor, b).post(f"{BASE}/resposta", json=_resposta(
        anexo_nome=nome, anexo_base64=base64.b64encode(dados).decode()))
    assert r.status_code == 422 and "PDF" in r.json()["message"]
    assert [c.url.path.rsplit("/", 1)[-1] for c in b.chamadas] == ["cotacao_externa_abrir"]


def test_sem_convite_aberto_o_anexo_nem_e_lido(emissor, monkeypatch):
    monkeypatch.setattr(cotacao_externa, "_conferir_pdf", lambda *a: pytest.fail("leu"))
    api = _api(emissor, _banco(abrir={"estado": "indisponivel"}))
    r = api.post(f"{BASE}/resposta", json=_resposta())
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
        "ligada": False, "convites": [], "contadores": {}, "total": 0, "pagina": 1, "paginas": 1}


def test_anexo_e_conferido_de_novo_ao_baixar(emissor):
    def baixar(dados):
        b = PostgrestFalso()
        b.responder("GET", "cotacao_respostas", 200, [{"protocolo": 'CE-1"\r\nx', "anexo_nome": "p.pdf"}])
        b.responder("POST", "cotacao_resposta_anexo", 200, base64.b64encode(dados).decode())
        return _api(emissor, b).get(f"/api/v1/precos/respostas/{RESP}/anexo", headers=_h(emissor))

    bom = baixar(PDF)
    assert bom.status_code == 200 and bom.headers["content-type"] == "application/pdf"
    assert bom.headers["content-disposition"] == 'attachment; filename="proposta-CE-1x.pdf"'
    assert baixar(b"<html><script>").status_code == baixar(PDF_ATIVO).status_code == 422


def _linha(decisao="pendente", valida=AMANHA, assinatura="manuscrita", data=None):
    return {"id": PRECO, "item_id": ITEM, "valor_unitario": 12.34, "unidade": "UN", "valida_ate": valida,
            "marca": None, "observacao": None, "decisao": decisao, "cotacao_respostas": {
                "protocolo": "CE-1", "respondente": "Pessoa", "recebida_em": AGORA.isoformat(),
                "data_proposta": data, "anexo_nome": "p.pdf", "anexo_sha256": "a" * 64, "anexo_bytes": 9,
                "cotacao_conferencias": [{"assinatura": "nao_localizada", "criado_em": "2026-01-01T00:00:00Z"}, {
                    "assinatura": assinatura, "criado_em": "2026-01-02T00:00:00Z"}] if assinatura else [],
                "cotacao_convites": {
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


def _decidir(emissor, b, decisao="aceita", motivo="preço compatível"):
    return _api(emissor, b).post(f"/api/v1/precos/respostas-itens/{PRECO}/decisao", headers=_h(emissor),
                                 json={"decisao": decisao, **({"motivo": motivo} if motivo else {})})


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


def test_recusa_sem_motivo_e_sem_conferencia_nao_toca_a_cesta(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha(assinatura=None)])
    b.responder("POST", "cotacao_resposta_decidir", 200, True)
    assert _decidir(emissor, b, "recusada", motivo="").status_code == 200
    assert cesta_falsa["incluidas"] == [] and json.loads(b.chamadas[-1].content)["p_motivo"] is None


def test_aceite_sem_motivo(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 200, True)
    assert _decidir(emissor, b, motivo="").status_code == 200
    assert cesta_falsa["incluidas"][0].motivos[-1] == "resposta CE-1 aceita"


@pytest.mark.parametrize("assinatura,trecho", [(None, "Confira a proposta"), ("nao_localizada", "sem assinatura")])
def test_aceite_exige_conferencia_com_assinatura(emissor, cesta_falsa, assinatura, trecho):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha(assinatura=assinatura)])
    r = _decidir(emissor, b)
    assert r.status_code == 422 and trecho in r.json()["message"] and cesta_falsa["incluidas"] == []


def test_decisao_nao_gravada_tira_o_preco_da_cesta(emissor, cesta_falsa):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 400, {"code": "22023"})
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    assert _decidir(emissor, b).status_code == 422
    assert len(cesta_falsa["incluidas"]) == 1 and cesta_falsa["retiradas"] == [("r1", False)]


@pytest.mark.parametrize("depois,status,retiradas", [
    ((200, [_linha("aceita")]), 200, []),           # gravou e a volta se perdeu
    ((200, [_linha()]), 503, [("r1", False)]),      # não gravou
    ((503, None), 503, [])])                        # não dá para saber: não mexe
def test_resposta_perdida_quem_diz_a_decisao_e_o_banco(emissor, cesta_falsa, depois, status, retiradas):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha()])
    b.responder("POST", "cotacao_resposta_decidir", 504, None)
    b.responder("GET", "cotacao_resposta_itens", *depois)
    assert _decidir(emissor, b).status_code == status
    assert cesta_falsa["retiradas"] == retiradas


def test_registro_manual_conta_os_seis_meses_da_data_do_documento(emissor, cesta_falsa):
    velha = (AGORA - timedelta(days=200)).date().isoformat()
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_resposta_itens", 200, [_linha(data=velha)])
    r = _decidir(emissor, b)
    assert r.status_code == 422 and "6 meses" in r.json()["message"]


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


def _convite(nome, cnpj, decisoes=None, **extra):
    return {"id": str(uuid.uuid4()), "criado_em": AGORA.isoformat(), "origem": "convite", "fornecedor": nome,
            "cnpj": cnpj, "solicitacao": "Ofício 1", "expira_em": (AGORA + timedelta(days=2)).isoformat(),
            "revogado_em": None, "cotacao_convite_itens": [{"item_id": ITEM}] * 3,
            "cotacao_respostas": None if decisoes is None else {
                "id": RESP, "recebida_em": AGORA.isoformat(), "protocolo": "CE-1",
                "cotacao_resposta_itens": [{"decisao": d} for d in decisoes]}, **extra}


CONVITES = [_convite("Álamo Comércio", "11222333000181", ["pendente", "aceita"]),
            _convite("Beta", "00000000000191", ["aceita", "recusada"]), _convite("Gama", "11444777000161", ["recusada"]),
            _convite("Delta", "11444777000161"),
            _convite("Épsilon", "11444777000161", expira_em=(AGORA - timedelta(days=1)).isoformat()),
            _convite("Zeta", "11444777000161", revogado_em=AGORA.isoformat(), origem="manual")]


@pytest.mark.parametrize("filtro,nomes", [
    ("", ["Beta", "Delta", "Gama", "Zeta", "Álamo Comércio", "Épsilon"]), ("&situacao=pendente", ["Álamo Comércio"]),
    ("&situacao=aceita", ["Beta"]), ("&situacao=vencida", ["Épsilon"]), ("&origem=manual", ["Zeta"]),
    ("&q=alamo", ["Álamo Comércio"]), ("&q=00.000.000/0001-91", ["Beta"]), ("&q=comercio beta", [])])
def test_lista_filtra_e_conta_no_servidor(emissor, filtro, nomes):
    b = _pesquisa(PostgrestFalso())
    b.responder("GET", "cotacao_convites", 200, CONVITES)
    r = _api(emissor, b).get(f"/api/v1/precos/pesquisas/{P}/convites?ordenar=empresa&direcao=asc{filtro}",
                             headers=_h(emissor)).json()
    assert [c["fornecedor"] for c in r["convites"]] == nomes and r["total"] == len(nomes)
    # o contador é de tudo, não do que o filtro deixou
    assert r["contadores"] == {"todas": 6, "pendente": 1, "aceita": 1, "recusada": 1, "aguardando": 1,
                               "vencida": 1, "cancelada": 1}


def _detalhe(emissor, dono=USUARIO_A):
    b = _pesquisa(PostgrestFalso(), dono)
    b.responder("GET", "cotacao_convites", 200, [{
        **CONVITES[0], "pesquisa_id": P, "motivo_revogacao": None, "cotacao_convite_itens": [
            {"item_id": ITEM, "numero": 1, "descricao": "CANETA", "unidade": "UN", "quantidade": 3},
            {"item_id": PRECO, "numero": 2, "descricao": "PAPEL", "unidade": "RESMA", "quantidade": 1}],
        "cotacao_respostas": {
            "id": RESP, "recebida_em": AGORA.isoformat(), "protocolo": "CE-1", "respondente": "Pessoa",
            "cargo": "Vendas", "email": "v@exemplo.invalid", "telefone": None, "condicoes": None,
            "data_proposta": None, "anexo_nome": "p.pdf", "anexo_sha256": "a" * 64, "cotacao_conferencias": [
                {"assinatura": "digital_nao_validada", "observacao": None, "criado_em": AMANHA, "autor": USUARIO_A}],
            "cotacao_resposta_itens": [{
                "id": PRECO, "item_id": ITEM, "valor_unitario": 0.125, "unidade": "cx", "valida_ate": AMANHA,
                "marca": None, "observacao": None, "decisao": "pendente", "motivo": None, "decidido_em": None,
                "decidido_por": None}]}}])
    return b, _api(emissor, b).get(f"/api/v1/precos/convites/{RESP}", headers=_h(emissor)).json()


def test_detalhe_confere_valores_e_aponta_divergencias(emissor):
    b, d = _detalhe(emissor)
    (preco,) = d["precos"]
    assert (preco["valor_unitario"], preco["total"], d["total_cotado"]) == ("0.125", "0.38", "0.38")
    assert preco["avisos"] == ["Unidade diferente da pedida (UN)", "Marca não informada"]
    assert [i["descricao"] for i in d["nao_cotados"]] == ["PAPEL"] and d["pode_alterar"] is True
    assert d["conferencias"][0]["assinatura"] == "digital_nao_validada" and d["conferencias"][0]["por_mim"]
    assert all(TENANT_A in str(c.url) for c in b.chamadas if "cotacao_convites" in str(c.url))
    assert _detalhe(emissor, OUTRO)[1]["pode_alterar"] is False


def test_conferencia_exige_as_duas_declaracoes_e_leva_o_hash_do_banco(emissor):
    url, corpo = f"/api/v1/precos/respostas/{RESP}/conferencia", {
        "assinatura": "manuscrita", "precos_conferem": True, "avisos_vistos": True}
    b = PostgrestFalso()
    b.responder("GET", "cotacao_respostas", 200, [{"anexo_sha256": "a" * 64}])
    b.responder("POST", "cotacao_resposta_conferir", 200, str(uuid.uuid4()))
    api = _api(emissor, b)
    for torto in ({"precos_conferem": False}, {"avisos_vistos": False}, {"assinatura": "verificada"}):
        assert api.post(url, headers=_h(emissor), json={**corpo, **torto}).status_code == 422
    assert not any("cotacao" in str(c.url) for c in b.chamadas)
    assert api.post(url, headers=_h(emissor), json=corpo).status_code == 200
    assert json.loads(b.chamadas[-1].content)["p_anexo_sha256"] == "a" * 64


MANUAL = {"fornecedor": "Empresa Fictícia", "cnpj": CNPJ, "meio": "Ofício", "referencia": "12/2026",
          "justificativa": "fornecedor do ramo na região", "data": AGORA.date().isoformat(),
          "respondente": "Pessoa Fictícia", "anexo_nome": "p.pdf", "itens": _resposta()["itens"]}


def test_registro_manual(emissor):
    url = f"/api/v1/precos/pesquisas/{P}/cotacoes-manuais"
    corpo = lambda dados: {**MANUAL, "chave": str(uuid.uuid4()),  # noqa: E731
                           "anexo_base64": base64.b64encode(dados).decode()}

    def enviar(resposta, dados=PDF, dono=USUARIO_A):
        b = _pesquisa(PostgrestFalso(), dono)
        b.responder("POST", "cotacao_manual_registrar", 200, resposta)
        return b, _api(emissor, b).post(url, headers=_h(emissor), json=corpo(dados))

    b, r = enviar({"estado": "registrada", "convite_id": RESP, "protocolo": "CM-1"})
    assert r.json() == {"estado": "registrada", "convite_id": RESP, "protocolo": "CM-1"}
    assert json.loads(b.chamadas[-1].content)["p_origem"] == "Ofício: 12/2026"
    _, r = enviar({"estado": "recusado", "erro": "duplicada", "convite_id": RESP})
    assert r.json() == {"estado": "duplicada", "convite_id": RESP, "protocolo": ""}
    b, r = enviar({}, dados=PNG)
    assert r.status_code == 422 and not any("registrar" in str(c.url) for c in b.chamadas)
    assert enviar({}, dono=OUTRO)[1].status_code == 403
