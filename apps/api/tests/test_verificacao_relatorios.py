"""
Verificação externa (ADR-013): registro na entrega, consulta pública e ações
internas. PostgREST e Storage simulados; o banco de verdade está em
`tests_rls/test_rls_verificacao.py`.
"""

import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from govconect_api import artefatos, relatorios, verificacao_relatorios
from govconect_api.config import ConfiguracaoInvalida, carregar
from govconect_api.main import criar_app
from govconect_api.verificador import VerificadorSupabase
from src import governanca
from src.precos import emissao, relatorio, verificacao

from apoio_jwt import EMISSOR, TENANT_A, USUARIO_A, PostgrestFalso
from test_relatorios import (JOB, OUTRO, P, URL_REL, FilaFalsa, _banco, _h, _job, _processar,
                             dominio, emissor, flags)  # noqa: F401 — fixtures

R = "eeeeeeee-0000-4000-8000-000000000001"
CODIGO = "0123456789ABCDEF"
ORIGINAL = b"%PDF original"
SHA = hashlib.sha256(ORIGINAL).hexdigest()


class Servidor:
    """O Supabase visto pela credencial de verificação."""

    def __init__(self):
        self.consulta, self.arquivo, self.objetos, self.chamadas = [], [], {}, []
        self.fora = False

    def __call__(self, req):
        self.chamadas.append(req.url.path)
        if self.fora:
            return httpx.Response(503, json={})
        caminho = req.url.path
        if caminho.startswith("/storage/"):
            if req.method == "POST":
                self.objetos[caminho] = req.content
                return httpx.Response(200, json={})
            return httpx.Response(200, content=self.objetos.get(caminho, ORIGINAL))
        corpo = json.loads(req.content)
        if caminho.endswith("relatorio_registrar"):
            self.registro = corpo
            return httpx.Response(200, json=[{"codigo": a["codigo"], "numero": 1,
                                              "estado": "valido"} for a in corpo["p_arquivos"]])
        self.pedido = corpo
        return httpx.Response(200, json=self.consulta if caminho.endswith("consultar")
                              else self.arquivo)

    def cliente(self):
        return verificacao.ServidorDeVerificacao("https://x.supabase.co", "sb_secret_v",
                                                 transporte=httpx.MockTransport(self))


def _api(emissor, banco=None, servidor=None, deposito=None, fila=None, **env):
    config = carregar({"APP_ENV": "test", "SUPABASE_URL": "https://exemplo-staging.supabase.co",
                       "SUPABASE_KEY": "chave-publicavel-de-teste", "PRICE_RESEARCH_ENABLED": "1",
                       **env})
    rest = (banco or PostgrestFalso()).cliente()
    return TestClient(criar_app(
        config, rest=rest, fila=fila or FilaFalsa(),
        deposito=deposito or artefatos.DepositoMemoria(),
        servidor_de_verificacao=servidor.cliente() if servidor else None,
        verificador=VerificadorSupabase(emissor=EMISSOR, rest=rest, chave_para=emissor.chave_para)),
        raise_server_exceptions=False)


@pytest.fixture
def selado(dominio, flags, monkeypatch):
    """O domínio de `test_relatorios` com a flag ligada e o selo aceito."""
    flags[governanca.FLAG_RELATORIO_VERIFICACAO] = True
    monkeypatch.setattr(relatorio, "identificador_da_versao", lambda *a: "d" * 64)
    selos = []

    def renderizar(pesquisa, itens, referencias, *, formato, tipo, ciencia_doc, marca=None,
                   branding_legado=None, selo=None):
        selos.append(selo)
        return f"{tipo}-{formato}-{selo and selo.codigo}".encode(), f"rel-{tipo}.{formato}", "x/x"

    monkeypatch.setattr(emissao, "renderizar", renderizar)
    dominio["selos"] = selos
    return dominio


# ---------------------------------------------------------------------------
# Emissão
# ---------------------------------------------------------------------------
def _baixar(emissor, deposito, servidor):
    banco = PostgrestFalso()
    banco.responder("GET", "api_jobs", 200, [_job(estado="succeeded")])
    return _api(emissor, banco, servidor, deposito).get(f"/api/v1/jobs/{JOB}/artefato",
                                                        headers=_h(emissor))


def test_worker_sela_e_a_api_registra_na_entrega(emissor, selado):
    estado, _, deposito = _processar(PostgrestFalso())
    assert estado == "succeeded" and selado["selos"][0] is not None
    servidor = Servidor()
    r = _baixar(emissor, deposito, servidor)
    assert r.status_code == 200, r.text
    (a,) = servidor.registro["p_arquivos"]
    assert a["hash_arquivo"] == hashlib.sha256(r.content).hexdigest()
    assert a["codigo"].encode() in r.content and a["tipo"] == "cotacao"
    assert servidor.registro["p_tenant"] == TENANT_A and servidor.registro["p_emissor"] == USUARIO_A
    assert servidor.chamadas[0].startswith("/storage/")      # o original antes do registro


def test_pacote_registra_as_partes_e_o_zip(emissor, selado):
    _, _, deposito = _processar(PostgrestFalso(), parametros={
        "tipo": "pacote", "formato": "zip", "com_integral": False})
    servidor = Servidor()
    assert _baixar(emissor, deposito, servidor).status_code == 200
    assert [a["tipo"] for a in servidor.registro["p_arquivos"]] == ["cotacao", "analitico", "pacote"]
    assert len(servidor.objetos) == 3


@pytest.mark.parametrize("com_servidor", [True, False])
def test_sem_registro_nao_ha_entrega(emissor, selado, com_servidor):
    _, _, deposito = _processar(PostgrestFalso())
    servidor = Servidor() if com_servidor else None
    if servidor:
        servidor.fora = True
    r = _baixar(emissor, deposito, servidor)
    assert r.status_code == 503 and r.json()["code"] == "VERIFICATION_UNAVAILABLE"
    assert b"cotacao-docx" not in r.content


def test_flag_ligada_sem_credencial_recusa_antes_de_gerar(emissor, selado):
    banco, fila = _banco(), FilaFalsa()
    r = _api(emissor, banco, fila=fila).post(
        URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-v0001"}),
        json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 503 and fila.avisos == []
    assert not [c for c in banco.chamadas if c.method == "POST"]
    preparo = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao",
                                          headers=_h(emissor)).json()
    assert preparo["disponivel"] is False and preparo["motivo"] == relatorios.SEM_REGISTRO


def test_flag_desligada_nao_toca_na_verificacao(emissor, dominio):
    _, _, deposito = _processar(PostgrestFalso())
    assert deposito.ler(JOB).entrega == ""
    servidor = Servidor()
    assert _baixar(emissor, deposito, servidor).status_code == 200
    assert servidor.chamadas == []


# ---------------------------------------------------------------------------
# Consulta pública
# ---------------------------------------------------------------------------
LINHA = {"codigo": CODIGO, "estado": "valido", "tipo": "cotacao", "formato": "pdf", "numero": 3,
         "versao": 2, "emitido_em": "2026-12-24T03:00:00+00:00", "orgao": "Prefeitura Fictícia",
         "hash_arquivo": SHA, "hash_decisorio": "d" * 64, "tamanho_bytes": 13,
         "substituido_em": None, "revogado_em": None, "download": True}
PUB = "/publico/v1/verificacao/"


def test_consulta_publica_sem_sessao_e_so_com_o_necessario(emissor):
    s = Servidor()
    s.consulta = [LINHA]
    r = _api(emissor, servidor=s).get(PUB + "o123-4567-89ab-cdef")
    assert r.status_code == 200, r.text
    assert s.pedido == {"p_codigo": CODIGO}
    assert set(r.json()) == {"codigo", "situacao", "tipo", "formato", "numero", "versao",
                             "emitido_em", "orgao", "sha256", "identificador", "tamanho",
                             "substituido_em", "revogado_em", "download"}
    assert r.json()["identificador"] == "d" * 16
    assert r.headers["cache-control"] == "no-store" and "noindex" in r.headers["x-robots-tag"]


def test_malformado_e_inexistente_sao_indistinguiveis(emissor):
    api = _api(emissor, servidor=Servidor())
    respostas = [api.get(PUB + c) for c in (CODIGO, "abc", "Z" * 60, "UUUU-UUUU-UUUU-UUUU")]
    respostas += [api.get(PUB + CODIGO + "/arquivo")]
    corpos = [{k: v for k, v in r.json().items() if k != "request_id"} for r in respostas]
    assert {r.status_code for r in respostas} == {404} and all(c == corpos[0] for c in corpos)


@pytest.mark.parametrize("caminho", [CODIGO, "abc", CODIGO + "/arquivo"])
def test_fora_do_ar_nunca_vira_inexistente(emissor, caminho):
    assert _api(emissor).get(PUB + caminho).status_code == 503
    if caminho != "abc":
        s = Servidor()
        s.fora = True
        assert _api(emissor, servidor=s).get(PUB + caminho).status_code == 503


def test_arquivo_publico_sai_com_nome_neutro_e_conferido(emissor):
    s = Servidor()
    s.arquivo = [{"caminho": "t/p/x.pdf", "hash_arquivo": SHA, "nome_arquivo": "Objeto-sigiloso.pdf",
                  "formato": "pdf"}]
    r = _api(emissor, servidor=s).get(PUB + CODIGO + "/arquivo")
    assert r.status_code == 200 and r.content == ORIGINAL
    assert "sigiloso" not in str(r.headers).lower() and CODIGO in r.headers["content-disposition"]
    s.arquivo[0]["hash_arquivo"] = "0" * 64
    assert _api(emissor, servidor=s).get(PUB + CODIGO + "/arquivo").status_code == 503


def test_varredura_e_contida_por_visitante_e_no_total(emissor, monkeypatch):
    api = _api(emissor, servidor=Servidor())
    n = verificacao_relatorios.POR_CLIENTE
    ip = {"X-Visitante": "203.0.113.7"}
    assert {api.get(PUB + "abc", headers=ip).status_code for _ in range(n)} == {404}
    r = api.get(PUB + "abc", headers=ip)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert api.get(PUB + "abc", headers={"X-Visitante": "203.0.113.8"}).status_code == 404
    # a mesma casa em IPv6 divide a cota
    for i in range(n):
        api.get(PUB + "abc", headers={"X-Visitante": f"2001:db8:1:2::{i + 1:x}"})
    assert api.get(PUB + "abc", headers={"X-Visitante": "2001:db8:1:2::ffff"}).status_code == 429
    monkeypatch.setattr(verificacao_relatorios, "TOTAL", 2)
    api = _api(emissor, servidor=Servidor())
    assert [api.get(PUB + "abc", headers={"X-Visitante": f"198.51.100.{i}"}).status_code
            for i in range(3)] == [404, 404, 429]


# ---------------------------------------------------------------------------
# Interno
# ---------------------------------------------------------------------------
REGISTRO = {"id": R, "codigo": CODIGO, "estado": "valido", "tipo": "cotacao", "formato": "pdf",
            "numero": 1, "versao_pesquisa": 1, "emitido_em": "2026-12-24T03:00:00+00:00",
            "emitido_por_nome": "Servidor Fictício", "nome_arquivo": "r.pdf", "tamanho_bytes": 13,
            "hash_arquivo": SHA, "acesso_publico": False, "substituido_em": None,
            "revogado_em": None, "motivo_revogacao": None}
INT = f"/api/v1/precos/relatorios-emitidos/{R}"


def test_historico_junta_as_revisoes_da_cotacao(emissor):
    banco = PostgrestFalso()
    banco.responder("GET", "pesquisas_preco", 200,
                    [{"id": P, "raiz_id": OUTRO, "auth_user_id": OUTRO}])
    banco.responder("GET", "relatorios_emitidos", 200, [REGISTRO])
    r = _api(emissor, banco).get(f"/api/v1/precos/pesquisas/{P}/relatorios-emitidos",
                                 headers=_h(emissor))
    assert r.status_code == 200, r.text
    assert r.json()["pode_gerir"] is False
    assert r.json()["itens"][0]["codigo"] == "0123-4567-89AB-CDEF"
    assert banco.chamadas[-1].url.params["raiz_id"] == f"eq.{OUTRO}"


@pytest.mark.parametrize("corpo,status", [({"code": "PGRST205"}, 200), ({"code": "42501"}, 503)])
def test_historico_sem_a_migracao_e_vazio_e_outro_erro_nao(emissor, corpo, status):
    banco = PostgrestFalso()
    banco.responder("GET", "pesquisas_preco", 200, [{"id": P, "auth_user_id": USUARIO_A}])
    banco.responder("GET", "relatorios_emitidos", 404, corpo)
    r = _api(emissor, banco).get(f"/api/v1/precos/pesquisas/{P}/relatorios-emitidos",
                                 headers=_h(emissor))
    assert r.status_code == status
    assert status != 200 or r.json()["itens"] == []


@pytest.mark.parametrize("pg,status", [("42501", 403), ("PT409", 409), ("22023", 422), ("", 503)])
def test_recusas_do_banco_viram_resposta_clara(emissor, pg, status):
    banco = PostgrestFalso()
    banco.responder("GET", "relatorios_emitidos", 200, [REGISTRO])
    banco.responder("POST", "relatorio_revogar", 400, {"code": pg, "message": "detalhe interno"})
    r = _api(emissor, banco).post(INT + "/revogacao", headers=_h(emissor),
                                  json={"motivo": "erro no quantitativo"})
    assert r.status_code == status and "detalhe interno" not in r.text


def test_revogar_usa_o_token_do_usuario_e_nao_a_credencial(emissor):
    banco, servidor = PostgrestFalso(), Servidor()
    banco.responder("GET", "relatorios_emitidos", 200, [REGISTRO])
    banco.responder("POST", "relatorio_revogar", 204, None)
    banco.responder("GET", "relatorios_emitidos", 200, [{**REGISTRO, "estado": "revogado"}])
    r = _api(emissor, banco, servidor).post(INT + "/revogacao", headers=_h(emissor),
                                            json={"motivo": "erro no quantitativo"})
    assert r.status_code == 200 and r.json()["situacao"] == "revogado"
    assert servidor.chamadas == []


def test_download_interno_so_depois_de_o_banco_autorizar(emissor):
    banco, servidor = PostgrestFalso(), Servidor()
    banco.responder("POST", "relatorio_download_interno", 403, {"code": "42501"})
    assert _api(emissor, banco, servidor).get(INT + "/arquivo",
                                              headers=_h(emissor)).status_code == 404
    assert servidor.chamadas == []
    banco.responder("POST", "relatorio_download_interno", 200,
                    [{"caminho": "t/p/x.pdf", "hash_arquivo": SHA, "nome_arquivo": "r.pdf",
                      "formato": "pdf"}])
    r = _api(emissor, banco, servidor).get(INT + "/arquivo", headers=_h(emissor))
    assert r.status_code == 200 and r.content == ORIGINAL


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------
PROD = {"APP_ENV": "production", "SUPABASE_URL": "https://x.supabase.co", "SUPABASE_KEY": "sb_publishable_x"}


@pytest.mark.parametrize("extra", [
    {"GOVCONECT_VERIFICACAO_KEY": "sb_publishable_x"},
    {"GOVCONECT_VERIFICACAO_KEY": "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.x"},
    {"GOVCONECT_VERIFICACAO_KEY": "sb_secret_a", "GOVCONECT_AUTH_ADMIN_KEY": "sb_secret_a"},
    {"GOVCONECT_VERIFICACAO_KEY": "sb_secret_a", "GOVCONECT_DOCUMENTOS_ESCRITA_KEY": "sb_secret_a"},
    {"GOVCONECT_URL_PUBLICA": "http://govconect.com"},
    {"GOVCONECT_URL_PUBLICA": "http://localhost:3000"},
    {"GOVCONECT_URL_PUBLICA": "https://govconect.com/app"}])
def test_configuracao_errada_nao_sobe(extra):
    with pytest.raises(ConfiguracaoInvalida) as e:
        carregar({**PROD, **extra})
    assert "sb_secret_a" not in str(e.value)


def test_configuracao_certa_sobe_e_nao_mostra_a_chave():
    c = carregar({**PROD, "GOVCONECT_VERIFICACAO_KEY": "sb_secret_a",
                  "GOVCONECT_URL_PUBLICA": "https://govconect.com/"})
    assert c.url_publica == "https://govconect.com" and "sb_secret_a" not in repr(c)


def test_worker_nao_fica_com_a_credencial(monkeypatch):
    import os

    from govconect_api import fila

    monkeypatch.setenv("GOVCONECT_VERIFICACAO_KEY", "sb_secret_a")
    fila.sem_credencial_de_servidor()
    assert "GOVCONECT_VERIFICACAO_KEY" not in os.environ
    assert fila._config.verificacao_chave == ""
