"""
Cotação externa contra a pilha real: Auth, PostgREST, RLS e domínio.

O servidor convida, o fornecedor responde SEM conta, o servidor aceita e o
preço entra na cesta. Ninguém de fora lê, decide ou baixa; dois envios
simultâneos viram um.
"""

from __future__ import annotations

import base64
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx
import psycopg
import pytest

import pilha as modulo_pilha
from test_rls_precos_escrita import _api, _h



def _pdf():
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "PROPOSTA FICTICIA")
    return doc.tobytes()


PDF = _pdf()
CNPJ = "11.222.333/0001-81"


@pytest.fixture
def ligada(pilha):
    def valor(v):
        with psycopg.connect(pilha.dsn, autocommit=True) as c:
            c.execute("insert into public.config_app (chave, valor) values ('flag_precos_cotacao_externa', %s) "
                      "on conflict (chave) do update set valor = excluded.valor", (v,))
    valor("on")
    yield valor
    valor("off")


def _convidar(api, pilha):
    a1 = pilha.contas["a1"]
    pid = modulo_pilha.semear_emissao(pilha)
    item = api.get(f"/api/v1/precos/pesquisas/{pid}", headers=_h(a1)).json()["itens"][0]
    r = api.post(f"/api/v1/precos/pesquisas/{pid}/convites", headers=_h(a1), json={
        "fornecedor": "Fornecedor Fictício", "cnpj": CNPJ, "solicitacao": "Ofício TESTE 1/2026",
        "justificativa": "fornecedor do ramo na região", "prazo_dias": 10, "itens": [item["id"]]})
    assert r.status_code == 201, r.text
    return pid, item, r.json()


def _responder(api, segredo, item, **extra):
    return api.post("/api/v1/cotacao-externa/resposta", json={
        "segredo": segredo, "chave": str(uuid.uuid4()), "cnpj": CNPJ, "respondente": "Pessoa Fictícia",
        "cargo": "Vendas", "email": "vendas@exemplo.invalid", "confirmado": True,
        "itens": [{"item_id": item["id"], "valor_unitario": "12.34", "unidade": item["unidade"],
                   "valida_ate": (date.today() + timedelta(days=30)).isoformat()}],
        "anexo_nome": "proposta.pdf", "anexo_base64": base64.b64encode(PDF).decode(), **extra})


def test_do_convite_a_cesta(pilha, ligada):
    api, a1 = _api(pilha), pilha.contas["a1"]
    pid, item, convite = _convidar(api, pilha)
    aberto = api.post("/api/v1/cotacao-externa/convite", json={"segredo": convite["segredo"]})
    assert aberto.status_code == 200, aberto.text
    assert [i["id"] for i in aberto.json()["itens"]] == [item["id"]]
    assert "preco" not in aberto.text and "12.34" not in aberto.text

    recibo = _responder(api, convite["segredo"], item)
    assert recibo.status_code == 200, recibo.text
    lista = api.get(f"/api/v1/precos/pesquisas/{pid}/convites", headers=_h(a1)).json()
    (c,) = lista["convites"]
    assert c["situacao"] == "pendente" and c["protocolo"] == recibo.json()["protocolo"]
    detalhe = api.get(f"/api/v1/precos/convites/{c['id']}", headers=_h(a1)).json()
    (preco,) = detalhe["precos"]
    assert preco["decisao"] == "pendente" and preco["valor_unitario"].startswith("12.34")
    resposta = f"/api/v1/precos/respostas/{detalhe['resposta_id']}"
    baixado = api.get(f"{resposta}/anexo", headers=_h(a1))
    assert baixado.status_code == 200 and baixado.content == PDF
    # o colega lê a pesquisa, mas o original é de quem a altera
    assert api.get(f"{resposta}/anexo", headers=_h(pilha.contas["a1_colega"])).status_code == 404

    url = f"/api/v1/precos/respostas-itens/{preco['id']}/decisao"
    pedido = {"decisao": "aceita"}
    assert api.post(url, headers=_h(a1), json=pedido).status_code == 422          # sem conferência
    conferencia = {"assinatura": "manuscrita", "precos_conferem": True, "avisos_vistos": True}
    for quem in ("a1_colega", "b1"):
        assert api.post(f"{resposta}/conferencia", headers=_h(pilha.contas[quem]), json=conferencia).status_code == 404
    assert api.post(f"{resposta}/conferencia", headers=_h(a1), json=conferencia).status_code == 200
    assert api.post(url, headers=_h(pilha.contas["a1_colega"]), json=pedido).status_code in (403, 404)
    assert api.post(url, headers=_h(pilha.contas["b1"]), json=pedido).status_code == 404
    for _ in range(2):                                   # clique repetido
        r = api.post(url, headers=_h(a1), json=pedido)
        assert r.status_code == 200, r.text
    with psycopg.connect(pilha.dsn) as c_:
        linhas = c_.execute("select status, valor_unitario_normalizado::text, ni_fornecedor from "
                            "public.pesquisa_preco_referencias where item_id = %s and "
                            "fonte_id = 'cotacao_direta'", (item["id"],)).fetchall()
    assert len(linhas) == 1 and linhas[0][0] == "selected" and linhas[0][1].startswith("12.34")
    assert api.post(url, headers=_h(a1), json={**pedido, "decisao": "recusada"}).status_code == 409


def test_outro_municipio_nao_ve_nem_baixa(pilha, ligada):
    api = _api(pilha)
    pid, item, convite = _convidar(api, pilha)
    _responder(api, convite["segredo"], item)
    a1, b1 = pilha.contas["a1"], pilha.contas["b1"]
    c = api.get(f"/api/v1/precos/pesquisas/{pid}/convites", headers=_h(a1)).json()["convites"][0]
    assert api.get(f"/api/v1/precos/pesquisas/{pid}/convites", headers=_h(b1)).status_code == 404
    detalhe = api.get(f"/api/v1/precos/convites/{c['id']}", headers=_h(a1)).json()
    assert api.get(f"/api/v1/precos/convites/{c['id']}", headers=_h(b1)).status_code == 404
    assert api.get(f"/api/v1/precos/respostas/{detalhe['resposta_id']}/anexo", headers=_h(b1)).status_code == 404
    assert api.post(f"/api/v1/precos/convites/{c['id']}/revogacao", headers=_h(b1),
                    json={"motivo": "tentativa"}).status_code == 409


def test_registro_manual_so_de_quem_altera_e_sem_duplicar(pilha, ligada):
    api = _api(pilha)
    pid, item, _ = _convidar(api, pilha)
    url = f"/api/v1/precos/pesquisas/{pid}/cotacoes-manuais"
    corpo = {"fornecedor": "Empresa Fictícia", "cnpj": CNPJ, "meio": "E-mail", "referencia": "mensagem de teste",
             "justificativa": "fornecedor do ramo na região", "data": date.today().isoformat(),
             "respondente": "Pessoa Fictícia", "anexo_nome": "p.pdf", "anexo_base64": base64.b64encode(PDF).decode(),
             "itens": [{"item_id": item["id"], "valor_unitario": "12.34", "unidade": item["unidade"],
                        "valida_ate": (date.today() + timedelta(days=30)).isoformat()}]}
    enviar = lambda quem: api.post(url, headers=_h(pilha.contas[quem]), json={**corpo, "chave": str(uuid.uuid4())})  # noqa: E731
    assert enviar("b1").status_code == 404 and enviar("a1_colega").status_code in (403, 404)
    um, dois = enviar("a1"), enviar("a1")
    assert um.status_code == 200 and um.json()["estado"] == "registrada", um.text
    assert dois.json() == {"estado": "duplicada", "convite_id": um.json()["convite_id"], "protocolo": ""}


def test_envios_simultaneos_viram_um(pilha, ligada):
    api = _api(pilha)
    _, item, convite = _convidar(api, pilha)
    with ThreadPoolExecutor(4) as fios:
        saidas = list(fios.map(lambda _: _responder(api, convite["segredo"], item).json(), range(4)))
    assert sorted(s["estado"] for s in saidas) == ["recebido"] + ["respondido"] * 3
    assert len({s["protocolo"] for s in saidas}) == 1


def test_revogado_e_flag_desligada_fecham_a_porta(pilha, ligada):
    api, a1 = _api(pilha), pilha.contas["a1"]
    _, item, convite = _convidar(api, pilha)
    abrir = lambda c: api.post("/api/v1/cotacao-externa/convite", json={"segredo": c["segredo"]})  # noqa: E731
    assert api.post(f"/api/v1/precos/convites/{convite['id']}/revogacao", headers=_h(a1),
                    json={"motivo": "enviado por engano"}).status_code == 200
    assert abrir(convite).status_code == _responder(api, convite["segredo"], item).status_code == 404
    _, _, outro = _convidar(api, pilha)
    ligada("off")
    assert abrir(outro).status_code == 404


def test_anon_direto_no_postgrest_nao_le_tabela(pilha, ligada):
    """Quem pular a API encontra o mesmo muro."""
    cab = {"apikey": pilha.anon}
    for tabela in ("cotacao_convites", "cotacao_convite_itens", "cotacao_respostas",
                   "cotacao_resposta_itens", "cotacao_conferencias", "pesquisas_preco"):
        r = httpx.get(f"{pilha.url}/rest/v1/{tabela}?select=tenant_id", headers=cab)
        assert r.status_code in (401, 403) or r.json() == [], (tabela, r.text)
    r = httpx.post(f"{pilha.url}/rest/v1/rpc/cotacao_convite_criar", headers=cab, json={})
    assert r.status_code in (401, 403, 404)
