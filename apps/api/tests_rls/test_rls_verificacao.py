"""
Verificação externa dos relatórios contra a pilha real (ADR-013).

Banco, RLS, PostgREST e GoTrue de verdade; o Storage é o FALSO da pilha
(`storage_falso.py`) — aqui se prova quem pode o quê e o que se registra, não
o serviço de arquivos.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile

import httpx
import pytest

from test_rls_relatorios import _api, _h, _pedir, _processar

PUB = "/publico/v1/verificacao/"


@pytest.fixture
def pesquisa(pilha):
    import pilha as modulo_pilha
    from src import db

    pid = modulo_pilha.semear_emissao(pilha, concluida=True)
    modulo_pilha.ligar_verificacao(pilha)
    db._config_app_inteira.clear()
    yield pid
    modulo_pilha.ligar_verificacao(pilha, False)
    db._config_app_inteira.clear()


def _com_chave(pilha):
    return _api(pilha, GOVCONECT_VERIFICACAO_KEY=pilha.servidor,
                GOVCONECT_URL_PUBLICA="http://localhost:3000")


def _emitir(api, pilha, pid, tipo="analitico", formato="xlsx"):
    """Ciência, pedido, worker e download: devolve (job, bytes)."""
    a1 = pilha.contas["a1"]
    preparo = api.get(f"/api/v1/precos/pesquisas/{pid}/emissao", headers=_h(a1)).json()
    assert preparo.get("disponivel"), preparo
    if preparo["requer_ciencia"] and not preparo["ciencia"]:
        assert api.post(f"/api/v1/precos/pesquisas/{pid}/ciencia", headers=_h(a1),
                        json={"assinatura": preparo["assinatura"]}).status_code == 201
    job = _pedir(api, pid, a1, tipo=tipo, formato=formato)
    assert _processar(api, pilha) == "succeeded"
    r = api.get(f"/api/v1/jobs/{job}/artefato", headers=_h(a1))
    assert r.status_code == 200, r.text
    return job, r.content


def _historico(api, pid, conta):
    r = api.get(f"/api/v1/precos/pesquisas/{pid}/relatorios-emitidos", headers=_h(conta))
    return r.json() if r.status_code == 200 else r.status_code


def test_do_pedido_a_consulta_publica(pilha, pesquisa):
    api, a1 = _com_chave(pilha), pilha.contas["a1"]
    job, conteudo = _emitir(api, pilha, pesquisa, "cotacao", "docx")
    (item,) = _historico(api, pesquisa, a1)["itens"]
    sha = hashlib.sha256(conteudo).hexdigest()
    assert item["sha256"] == sha and item["situacao"] == "valido"
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        partes = b"".join(z.read(n) for n in z.namelist() if n.endswith((".xml", ".rels")))
    assert item["codigo"].encode() in partes, "o código registrado é o impresso"

    publico = api.get(PUB + item["codigo"].lower())
    assert publico.status_code == 200 and publico.json()["sha256"] == sha
    # nada além do necessário: nem o objeto, nem quem emitiu
    assert "Material de expediente" not in publico.text and "a1" not in publico.json().values()

    # baixar de novo não cria outro registro
    assert api.get(f"/api/v1/jobs/{job}/artefato", headers=_h(a1)).content == conteudo
    assert len(_historico(api, pesquisa, a1)["itens"]) == 1


def test_sem_o_download_nao_ha_registro_e_sem_chave_nao_ha_emissao(pilha, pesquisa):
    api, a1 = _com_chave(pilha), pilha.contas["a1"]
    _emitir(api, pilha, pesquisa)
    antes = len(_historico(api, pesquisa, a1)["itens"])
    _pedir(api, pesquisa, a1, tipo="analitico", formato="xlsx")
    assert _processar(api, pilha) == "succeeded"
    assert len(_historico(api, pesquisa, a1)["itens"]) == antes
    r = _api(pilha).post(f"/api/v1/precos/pesquisas/{pesquisa}/relatorios", headers=_h(a1),
                         json={"tipo": "analitico", "formato": "xlsx"})
    assert r.status_code == 503 and r.json()["code"] == "VERIFICATION_UNAVAILABLE"


def test_resultado_novo_substitui_o_anterior(pilha, pesquisa):
    import psycopg

    api, a1 = _com_chave(pilha), pilha.contas["a1"]
    _emitir(api, pilha, pesquisa)
    _emitir(api, pilha, pesquisa)      # mesmo resultado: as duas valem
    assert {i["situacao"] for i in _historico(api, pesquisa, a1)["itens"]} == {"valido"}
    with psycopg.connect(pilha.dsn, autocommit=True) as c:
        c.execute("update public.pesquisa_preco_itens set preco_estimado=9.99, "
                  "preco_total=1498.50 where pesquisa_id=%s", (pesquisa,))
    _emitir(api, pilha, pesquisa)
    itens = _historico(api, pesquisa, a1)["itens"]
    assert [i["situacao"] for i in itens] == ["valido", "substituido", "substituido"]
    assert api.get(PUB + itens[1]["codigo"]).json()["situacao"] == "substituido"


def test_acesso_publico_e_revogacao(pilha, pesquisa):
    api = _com_chave(pilha)
    a1, colega = pilha.contas["a1"], pilha.contas["a1_colega"]
    _, conteudo = _emitir(api, pilha, pesquisa)
    (item,) = _historico(api, pesquisa, a1)["itens"]
    url, arquivo = f"/api/v1/precos/relatorios-emitidos/{item['id']}", PUB + item["codigo"] + "/arquivo"

    assert api.get(arquivo).status_code == 404, "restrito por padrão"
    # quem lê a pesquisa baixa o original, mas não administra
    assert api.get(url + "/arquivo", headers=_h(colega)).content == conteudo
    assert api.post(url + "/acesso", headers=_h(colega), json={"publico": True}).status_code == 403
    assert api.post(url + "/revogacao", headers=_h(colega),
                    json={"motivo": "não sou o dono"}).status_code == 403

    assert api.post(url + "/acesso", headers=_h(a1), json={"publico": True}).json()["acesso_publico"]
    assert api.get(arquivo).content == conteudo
    r = api.post(url + "/revogacao", headers=_h(a1), json={"motivo": "quantitativo errado"})
    assert r.status_code == 200 and r.json()["situacao"] == "revogado"
    assert api.get(arquivo).status_code == 404
    publico = api.get(PUB + item["codigo"])
    assert publico.json()["situacao"] == "revogado" and "quantitativo" not in publico.text
    assert api.post(url + "/revogacao", headers=_h(a1),
                    json={"motivo": "de novo, outra vez"}).status_code == 409
    trilha = [e["tipo"] for e in api.get(url + "/eventos", headers=_h(a1)).json()]
    assert trilha == ["revogado", "download_publico", "acesso_liberado", "download_interno",
                      "emitido"]


def test_outro_municipio_e_anonimo_nao_alcancam_nada(pilha, pesquisa):
    api, a1, b1 = _com_chave(pilha), pilha.contas["a1"], pilha.contas["b1"]
    _emitir(api, pilha, pesquisa)
    (item,) = _historico(api, pesquisa, a1)["itens"]
    url = f"/api/v1/precos/relatorios-emitidos/{item['id']}"
    assert _historico(api, pesquisa, b1) == 404
    assert api.get(url + "/arquivo", headers=_h(b1)).status_code == 404
    assert api.get(url + "/eventos", headers=_h(b1)).status_code == 404
    assert api.post(url + "/revogacao", headers=_h(b1),
                    json={"motivo": "invasão"}).status_code == 404

    # Direto no PostgREST, com o que o navegador poderia ter.
    codigo = re.sub("-", "", item["codigo"])
    for token in (pilha.anon, a1.token, b1.token):
        h = {"apikey": pilha.anon, "Authorization": f"Bearer {token}"}
        for rpc, corpo in (("relatorio_consultar", {"p_codigo": codigo}),
                           ("relatorio_arquivo_publico", {"p_codigo": codigo}),
                           ("relatorio_registrar", {
                               "p_tenant": a1.tenant_id, "p_pesquisa": pesquisa,
                               "p_emissor": a1.auth_user_id, "p_arquivos": [],
                               "p_emitido_em": "2026-12-24T00:00:00Z"})):
            r = httpx.post(f"{pilha.url}/rest/v1/rpc/{rpc}", headers=h, json=corpo)
            assert r.status_code in (401, 403), (rpc, r.status_code, r.text)
        r = httpx.post(f"{pilha.url}/rest/v1/relatorios_emitidos", headers=h, json={"codigo": codigo})
        assert r.status_code in (401, 403)
        r = httpx.patch(f"{pilha.url}/rest/v1/relatorios_emitidos?id=eq.{item['id']}", headers=h,
                        json={"estado": "valido"})
        assert r.status_code in (401, 403)
    r = httpx.get(f"{pilha.url}/rest/v1/relatorios_emitidos?select=codigo",
                  headers={"apikey": pilha.anon, "Authorization": f"Bearer {b1.token}"})
    assert r.status_code == 200 and codigo not in r.text
    # e o arquivo não sai do Storage com a chave do navegador
    r = httpx.get(f"{pilha.url}/storage/v1/object/relatorios-emitidos/x",
                  headers={"Authorization": f"Bearer {a1.token}"})
    assert r.status_code == 400
