"""
Emissão dos relatórios pela API (P04d): preparo, ciência, pedido, worker,
download.

PostgREST simulado e domínio substituído: aqui se prova a orquestração —
ciência exigida pelo SERVIDOR na hora de gerar, flag ilegível nunca vira
"desligada", quem pode registrar a ciência, idempotência do pedido, o
download só do dono e com o tipo que o worker deu. O ciclo com banco e
Redis reais é `tests_rls/test_rls_relatorios.py`.
"""

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from govconect_api import artefatos, coleta, relatorios
from govconect_api.config import carregar
from govconect_api.main import criar_app
from govconect_api.verificador import VerificadorSupabase
from src import db, governanca
from src.precos import ciencia, emissao, relatorio
from src.precos.documento_cotacao import ErroDeRenderizacao

from apoio_jwt import EMISSOR, TENANT_A, USUARIO_A, Emissor, PostgrestFalso

P = "dddddddd-0000-4000-8000-000000000002"
JOB = "abababab-0000-4000-8000-000000000002"
OUTRO = "99999999-0000-4000-8000-000000000009"
ASSINATURA = "a" * 64


class FilaFalsa:
    def __init__(self):
        self.avisos = []

    def enfileirar(self, **aviso):
        self.avisos.append(aviso)


@pytest.fixture
def emissor():
    return Emissor()


@pytest.fixture
def flags(monkeypatch):
    ligadas = {governanca.FLAG_CIENCIA_EMISSAO: True, governanca.FLAG_RELATORIO_VISUAL: True}
    monkeypatch.setattr(db, "flag_ativa", lambda nome: ligadas.get(nome, False))
    return ligadas


@pytest.fixture
def dominio(monkeypatch, flags):
    estado = {"preparo": ciencia.Preparo(pesquisa_id=P, revisao="r1", assinatura=ASSINATURA),
              "registrada": None, "exigir": {"payload": {"assinatura": ASSINATURA}},
              "registros": [], "renderizados": [], "bloqueio": None}
    pesquisa = {"id": P, "tenant_id": TENANT_A, "nome": "Pesquisa", "versao": 1,
                "estado": "completed"}
    estado["pesquisa"] = pesquisa
    monkeypatch.setattr(relatorios, "_carregar",
                        lambda pid, tenant: (pesquisa, [{"id": "i1", "numero": 1}], {"i1": []}))
    monkeypatch.setattr(relatorio, "identificador_da_versao", lambda *a: "id-decisorio")
    monkeypatch.setattr(ciencia, "pareceres_do_jev", lambda *a: {})
    monkeypatch.setattr(ciencia, "preparar", lambda *a, **k: estado["preparo"])
    monkeypatch.setattr(ciencia, "localizar", lambda *a: estado["registrada"])

    def exigir(*a, **k):
        if estado["exigir"] is None:
            raise ciencia.CienciaNecessaria(estado["preparo"])
        return estado["exigir"]

    def conferir(*a):
        if estado["bloqueio"]:
            raise ErroDeRenderizacao(estado["bloqueio"])

    def renderizar(pesquisa, itens, referencias, *, formato, tipo, ciencia_doc, marca=None,
                   branding_legado=None):
        estado["renderizados"].append((tipo, formato, ciencia_doc))
        return (f"{tipo}-{formato}".encode(), f"rel-{tipo}.{formato}", "x/x")

    def registrar(pesquisa, itens, referencias, **k):
        estado["registros"].append(k)
        return {"hash_decisorio": "h" * 64}, True

    monkeypatch.setattr(ciencia, "exigir", exigir)
    monkeypatch.setattr(ciencia, "registrar",
                        lambda *a, **k: estado.update(ator=k["ator"]) or
                        {"payload": {"registrada_em": "2026-10-22T20:00:00+00:00"}})
    monkeypatch.setattr(emissao, "conferir_cestas", conferir)
    monkeypatch.setattr(emissao, "renderizar", renderizar)
    monkeypatch.setattr(emissao, "registrar", registrar)
    monkeypatch.setattr(emissao, "marca_do_relatorio", lambda pesquisa: None)
    return estado


def _banco(dono=USUARIO_A):
    b = PostgrestFalso()
    b.responder("GET", "pesquisas_preco", 200, [{"id": P, "auth_user_id": dono,
                                                 "estado": "completed"}])
    return b


def _api(emissor, banco, fila=None, deposito=None):
    config = carregar({"APP_ENV": "test", "SUPABASE_URL": "https://exemplo-staging.supabase.co",
                       "SUPABASE_KEY": "chave-publicavel-de-teste", "PRICE_RESEARCH_ENABLED": "1"})
    rest = banco.cliente()
    return TestClient(criar_app(config, rest=rest, fila=fila or FilaFalsa(),
                                deposito=deposito or artefatos.DepositoMemoria(),
                                verificador=VerificadorSupabase(
                                    emissor=EMISSOR, rest=rest, chave_para=emissor.chave_para)),
                      raise_server_exceptions=False)


def _h(emissor, **extra):
    return {"Authorization": f"Bearer {emissor.token()}", **extra}


def _alerta():
    from src.precos.saneamento import Alerta

    return Alerta(item_id="i1", numero=1, descricao="Caneta", referencia_id="r1",
                  valor="12.3456", mediana="2.0000", codigos=["ATIPICO"],
                  mensagem="muito acima da mediana", origem="PNCP — Prefeitura X")


# ---------------------------------------------------------------------------
# Preparo
# ---------------------------------------------------------------------------
def test_preparo_mostra_alertas_em_string_e_quem_pode_ciente(emissor, dominio):
    dominio["preparo"] = ciencia.Preparo(pesquisa_id=P, revisao="r1", assinatura=ASSINATURA,
                                         alertas=[_alerta()])
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["disponivel"] and corpo["requer_ciencia"] and corpo["pode_registrar_ciencia"]
    assert corpo["alertas"][0]["valor"] == {"valor": "12.3456", "exibicao": "R$ 12,35"}
    assert corpo["assinatura"] == ASSINATURA and corpo["ciencia"] is None
    assert ("cotacao", "pdf") in {(o["tipo"], o["formato"]) for o in corpo["opcoes"]}


def test_colega_ve_o_preparo_mas_nao_registra_ciencia(emissor, dominio):
    r = _api(emissor, _banco(dono=OUTRO)).get(f"/api/v1/precos/pesquisas/{P}/emissao",
                                              headers=_h(emissor))
    assert r.status_code == 200 and r.json()["pode_registrar_ciencia"] is False


def test_cesta_acima_do_teto_aparece_como_bloqueio(emissor, dominio):
    dominio["bloqueio"] = "O relatório não pode ser gerado: item 3"
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.json()["bloqueio"].startswith("O relatório não pode ser gerado")


def test_flag_ilegivel_e_503_nunca_desligada(emissor, dominio, monkeypatch):
    def quebra(nome):
        raise db.ErroBanco("flags indisponíveis")

    monkeypatch.setattr(db, "flag_ativa", quebra)
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.status_code == 503 and r.json()["code"] == "DATABASE_UNAVAILABLE"


def test_gerador_antigo_oferece_os_formatos_antigos(emissor, dominio, flags):
    flags[governanca.FLAG_RELATORIO_VISUAL] = False
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    pares = {(o["tipo"], o["formato"]) for o in r.json()["opcoes"]}
    assert ("resumido", "pdf") in pares and ("cotacao", "pdf") not in pares


# ---------------------------------------------------------------------------
# Ciência
# ---------------------------------------------------------------------------
URL_CIENCIA = f"/api/v1/precos/pesquisas/{P}/ciencia"


def test_ciencia_registrada_com_o_ator_verificado(emissor, dominio):
    dominio["preparo"] = ciencia.Preparo(pesquisa_id=P, revisao="r1", assinatura=ASSINATURA,
                                         alertas=[_alerta()])
    r = _api(emissor, _banco()).post(URL_CIENCIA, headers=_h(emissor),
                                     json={"assinatura": ASSINATURA})
    assert r.status_code == 201, r.text
    assert dominio["ator"] == USUARIO_A


def test_ciencia_de_cesta_que_mudou_e_409_e_nao_grava(emissor, dominio):
    dominio["preparo"] = ciencia.Preparo(pesquisa_id=P, revisao="r2", assinatura="b" * 64,
                                         alertas=[_alerta()])
    r = _api(emissor, _banco()).post(URL_CIENCIA, headers=_h(emissor),
                                     json={"assinatura": ASSINATURA})
    assert r.status_code == 409 and r.json()["code"] == "CIENCIA_DESATUALIZADA"
    assert "ator" not in dominio


def test_colega_nao_registra_ciencia(emissor, dominio):
    r = _api(emissor, _banco(dono=OUTRO)).post(URL_CIENCIA, headers=_h(emissor),
                                               json={"assinatura": ASSINATURA})
    assert r.status_code == 403 and "ator" not in dominio


@pytest.mark.parametrize("assinatura", ["z" * 64, "A" * 64])
def test_assinatura_fora_do_formato(emissor, dominio, assinatura):
    r = _api(emissor, _banco()).post(URL_CIENCIA, headers=_h(emissor),
                                     json={"assinatura": assinatura})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Pedido
# ---------------------------------------------------------------------------
URL_REL = f"/api/v1/precos/pesquisas/{P}/relatorios"


def _job(**extra):
    base = {"id": JOB, "tipo": "relatorio_precos", "recurso_id": P, "estado": "queued",
            "feitos": 0, "total": 1, "tentativas": 0, "erro_codigo": "",
            "parametros": {"tipo": "cotacao", "formato": "docx", "com_integral": False},
            "criado_em": "2026-10-22T18:00:00+00:00", "iniciado_em": None,
            "concluido_em": None, "resultado": {}}
    return {**base, **extra}


def test_pedido_cria_job_e_poe_na_fila_de_relatorio(emissor, dominio):
    banco, fila = _banco(), FilaFalsa()
    banco.responder("POST", "api_jobs", 201, [_job()])
    r = _api(emissor, banco, fila).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00001"}),
                                        json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 202, r.text
    criado = [banco.corpo(c) for c in banco.chamadas if c.method == "POST"][0]
    assert criado["tipo"] == "relatorio_precos" and criado["auth_user_id"] == USUARIO_A
    assert criado["parametros"] == {"tipo": "cotacao", "formato": "docx", "com_integral": False}
    (aviso,) = fila.avisos
    assert aviso["tarefa"] == "relatorio" and aviso["job_id"] == JOB


def test_sem_ciencia_ligada_a_api_nao_emite(emissor, dominio, flags):
    flags[governanca.FLAG_CIENCIA_EMISSAO] = False
    banco = _banco()
    r = _api(emissor, banco).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00002"}),
                                  json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 409 and r.json()["code"] == "EMISSION_UNAVAILABLE"
    assert not [c for c in banco.chamadas if c.method == "POST"]


def test_formato_do_outro_gerador_e_recusado(emissor, dominio):
    r = _api(emissor, _banco()).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00003"}),
                                     json={"tipo": "resumido", "formato": "pdf"})
    assert r.status_code == 422


def test_mesma_chave_com_outro_pedido_e_409(emissor, dominio):
    banco = _banco()
    banco.responder("POST", "api_jobs", 409, {"code": "23505", "message": "duplicate"})
    banco.responder("GET", "api_jobs", 200, [_job()])
    r = _api(emissor, banco).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00004"}),
                                  json={"tipo": "analitico", "formato": "xlsx"})
    assert r.status_code == 409 and r.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_mesma_chave_mesmo_pedido_devolve_o_job(emissor, dominio):
    banco, fila = _banco(), FilaFalsa()
    banco.responder("POST", "api_jobs", 409, {"code": "23505", "message": "duplicate"})
    banco.responder("GET", "api_jobs", 200, [_job()])
    r = _api(emissor, banco, fila).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00005"}),
                                        json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 200 and r.headers["Idempotent-Replayed"] == "true"
    assert fila.avisos == []


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
def _processar(banco, deposito=None, **job):
    banco.responder("GET", "api_jobs", 200, [_job(**job)])
    deposito = deposito or artefatos.DepositoMemoria()
    estado = relatorios.processar_relatorio(
        job_id=JOB, token="t.e.s", tenant_id=TENANT_A, auth_user_id=USUARIO_A,
        secretaria_id=None, usuario_id="", rest=banco.cliente(), deposito=deposito)
    patches = [banco.corpo(c) for c in banco.chamadas if c.method == "PATCH"]
    return estado, patches, deposito


def test_worker_gera_guarda_e_registra(dominio):
    estado, patches, deposito = _processar(PostgrestFalso())
    assert estado == "succeeded"
    final = patches[-1]
    assert final["estado"] == "succeeded" and final["resultado"]["nome"] == "rel-cotacao.docx"
    guardado = deposito.ler(JOB)
    assert guardado.conteudo == b"cotacao-docx"
    assert guardado.mimetype.endswith("wordprocessingml.document")
    (registro,) = dominio["registros"]
    assert registro["tipo"] == "completo" and registro["ator"] == USUARIO_A
    assert dominio["renderizados"][0][2] is not None, "a ciência vai para o documento"


def test_worker_sem_ciencia_nao_gera_nada(dominio):
    dominio["exigir"] = None
    estado, patches, deposito = _processar(PostgrestFalso())
    assert estado == "failed" and patches[-1]["erro_codigo"] == "CIENCIA_REQUIRED"
    assert dominio["renderizados"] == [] and deposito.ler(JOB) is None
    assert dominio["registros"] == []


def test_worker_com_ciencia_desligada_no_meio_do_caminho(dominio, flags):
    flags[governanca.FLAG_CIENCIA_EMISSAO] = False
    estado, patches, _ = _processar(PostgrestFalso())
    assert patches[-1]["erro_codigo"] == "EMISSION_UNAVAILABLE"
    assert dominio["renderizados"] == []


def test_cesta_acima_do_teto_falha_com_a_mensagem_do_dominio(dominio):
    dominio["bloqueio"] = "O relatório não pode ser gerado: item 3: 20 preços na cesta"
    estado, patches, _ = _processar(PostgrestFalso())
    assert patches[-1]["erro_codigo"] == "RENDER_REFUSED"
    assert "item 3" in patches[-1]["resultado"]["mensagem"]


def test_pacote_zipa_as_partes_do_gerador_ativo(dominio):
    estado, _, deposito = _processar(
        PostgrestFalso(), parametros={"tipo": "pacote", "formato": "zip", "com_integral": False})
    assert estado == "succeeded"
    with zipfile.ZipFile(io.BytesIO(deposito.ler(JOB).conteudo)) as zf:
        assert sorted(zf.namelist()) == ["rel-analitico.xlsx", "rel-cotacao.pdf"]


def test_banco_fora_e_transitorio(dominio, monkeypatch):
    def quebra(*a):
        raise db.ErroBanco("conexão")

    monkeypatch.setattr(relatorios, "_carregar", quebra)
    with pytest.raises(coleta.ErroTransitorio):
        _processar(PostgrestFalso())


def test_aviso_repetido_de_job_pronto_nao_gera_de_novo(dominio):
    estado, patches, _ = _processar(PostgrestFalso(), estado="succeeded")
    assert estado == "succeeded" and patches == [] and dominio["renderizados"] == []


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------
def _url_artefato():
    return f"/api/v1/jobs/{JOB}/artefato"


def test_download_do_dono_com_o_tipo_que_o_worker_deu(emissor, dominio):
    deposito = artefatos.DepositoMemoria()
    deposito.guardar(JOB, artefatos.montar("relatório-cotação.docx", b"PK conteudo"))
    banco = PostgrestFalso()
    # `resultado` adulterado pelo dono: o download não o lê.
    banco.responder("GET", "api_jobs", 200, [_job(estado="succeeded",
                                                  resultado={"mimetype": "text/html"})])
    r = _api(emissor, banco, deposito=deposito).get(_url_artefato(), headers=_h(emissor))
    assert r.status_code == 200 and r.content == b"PK conteudo"
    assert r.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in r.headers["content-disposition"]
    assert "relat%C3%B3rio-cota%C3%A7%C3%A3o.docx" in r.headers["content-disposition"]
    assert "no-store" in r.headers["cache-control"]


def test_download_de_job_alheio_e_404(emissor, dominio):
    deposito = artefatos.DepositoMemoria()
    deposito.guardar(JOB, artefatos.montar("r.docx", b"x"))
    banco = PostgrestFalso()
    banco.responder("GET", "api_jobs", 200, [])       # o RLS não devolveu
    r = _api(emissor, banco, deposito=deposito).get(_url_artefato(), headers=_h(emissor))
    assert r.status_code == 404


def test_download_expirado_e_410(emissor, dominio):
    banco = PostgrestFalso()
    banco.responder("GET", "api_jobs", 200, [_job(estado="succeeded")])
    r = _api(emissor, banco).get(_url_artefato(), headers=_h(emissor))
    assert r.status_code == 410 and r.json()["code"] == "ARTIFACT_EXPIRED"


def test_download_de_job_em_andamento_e_404(emissor, dominio):
    banco = PostgrestFalso()
    banco.responder("GET", "api_jobs", 200, [_job(estado="running")])
    r = _api(emissor, banco).get(_url_artefato(), headers=_h(emissor))
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Artefato e resultado
# ---------------------------------------------------------------------------
def test_extensao_fora_da_lista_nao_vira_artefato():
    with pytest.raises(ValueError):
        artefatos.montar("pagina.html", b"<script>")


def test_artefato_acima_do_limite(monkeypatch):
    monkeypatch.setattr(artefatos, "LIMITE_BYTES", 10)
    with pytest.raises(artefatos.ArtefatoGrandeDemais):
        artefatos.montar("r.pdf", b"x" * 11)


def test_deposito_expira():
    agora = [1000.0]
    deposito = artefatos.DepositoMemoria(validade_s=60, agora=lambda: agora[0])
    deposito.guardar(JOB, artefatos.montar("r.pdf", b"%PDF"))
    agora[0] += 61
    assert deposito.ler(JOB) is None


def test_resultado_do_job_so_com_campos_conhecidos():
    job = coleta.job_do_banco(_job(resultado={"nome": "r.pdf", "tamanho": 10, "html": "<b>",
                                              "registrado": "sim", "tamanho_falso": True}))
    assert job.resultado == {"nome": "r.pdf", "tamanho": 10}


# ---------------------------------------------------------------------------
# Pacote de 14/11/2026 (UX-08): relatório só com a cotação CONCLUÍDA
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("estado", ["draft", "collecting", "review", "archived"])
def test_pedido_de_cotacao_aberta_e_409_e_nao_cria_job(emissor, dominio, estado):
    banco, fila = PostgrestFalso(), FilaFalsa()
    banco.responder("GET", "pesquisas_preco", 200, [{"id": P, "auth_user_id": USUARIO_A,
                                                     "estado": estado}])
    r = _api(emissor, banco, fila).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00099"}),
                                        json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 409 and r.json()["code"] == "QUOTATION_NOT_COMPLETED"
    assert not [c for c in banco.chamadas if c.method == "POST"] and fila.avisos == []


@pytest.mark.parametrize("estado", ["completed", "applied"])
def test_cotacao_concluida_ou_aplicada_emite(emissor, dominio, estado):
    banco, fila = PostgrestFalso(), FilaFalsa()
    banco.responder("GET", "pesquisas_preco", 200, [{"id": P, "auth_user_id": USUARIO_A,
                                                     "estado": estado}])
    banco.responder("POST", "api_jobs", 201, [_job()])
    r = _api(emissor, banco, fila).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00098"}),
                                        json={"tipo": "cotacao", "formato": "docx"})
    assert r.status_code == 202, r.text


def test_preparo_de_cotacao_aberta_diz_por_que_nao_emite(emissor, dominio):
    dominio["pesquisa"]["estado"] = "review"
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.status_code == 200
    assert r.json()["disponivel"] is False
    assert r.json()["motivo"] == relatorios.COTACAO_ABERTA


def test_worker_recusa_cotacao_reaberta_depois_do_pedido(dominio):
    dominio["pesquisa"]["estado"] = "review"
    estado, patches, _ = _processar(PostgrestFalso())
    assert estado == "failed"
    assert patches[-1]["erro_codigo"] == "QUOTATION_NOT_COMPLETED"
    assert dominio["renderizados"] == [] and dominio["registros"] == []


# ---------------------------------------------------------------------------
# Proposta do fornecedor anexada
# ---------------------------------------------------------------------------
RESP = "cdcdcdcd-0000-4000-8000-000000000003"


def _pdf(texto):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), texto)
    return doc.tobytes()


PROPOSTA = _pdf("PROPOSTA FICTICIA")


def _com_proposta(banco, dados=PROPOSTA, sha=None, aceitas=True):
    import base64
    import hashlib

    banco.responder("GET", "cotacao_respostas", 200, [{
        "id": RESP, "protocolo": "CE-1", "recebida_em": "2026-10-22T18:00:00+00:00", "anexo_nome": "p.pdf",
        "anexo_sha256": sha or hashlib.sha256(PROPOSTA).hexdigest(), "cotacao_convites": {
            "fornecedor": "Fornecedor Fictício", "cnpj": "11222333000181", "pesquisa_id": P},
        "cotacao_resposta_itens": [{"decisao": "aceita"}]}] if aceitas else [])
    banco.responder("POST", "cotacao_resposta_anexo", 200, base64.b64encode(dados).decode())
    return banco


def _parametros(tipo, formato, propostas=(RESP,)):
    return {"tipo": tipo, "formato": formato, "com_integral": False, "propostas": list(propostas)}


def test_pdf_leva_copia_identificada_e_a_trilha_guarda_o_hash(dominio, monkeypatch):
    import pymupdf

    monkeypatch.setattr(emissao, "renderizar", lambda *a, **k: (_pdf("RELATORIO"), "rel.pdf", "x/x"))
    estado, _, deposito = _processar(_com_proposta(PostgrestFalso()), parametros=_parametros("cotacao", "pdf"))
    assert estado == "succeeded"
    textos = [p.get_text() for p in pymupdf.open(stream=deposito.ler(JOB).conteudo, filetype="pdf")]
    assert len(textos) == 3 and "RELATORIO" in textos[0] and "PROPOSTA FICTICIA" in textos[2]
    assert "11.222.333/0001-81" in textos[1] and "22/10/2026 15:00" in textos[1]
    (registro,) = dominio["registros"][0]["propostas"]
    assert registro["protocolo"] == "CE-1" and registro["sha256"] in textos[1]


@pytest.mark.parametrize("propostas,selado", [((RESP,), False), ((), True)])
def test_com_proposta_anexada_o_relatorio_nao_e_selado(dominio, monkeypatch, propostas, selado):
    """Verificação ligada (#277) e proposta anexada (0068): o anexo entra
    DEPOIS da geração e mudaria o SHA-256 registrado. Sela-se só o que sai
    sem anexo; com anexo, sai sem código e com a proposta dentro."""
    chamadas = []

    def selar(entrega, gerar, **k):
        chamadas.append(entrega)
        return _pdf("RELATORIO SELADO"), "rel.pdf"

    monkeypatch.setattr(relatorios, "com_verificacao", lambda: True)
    monkeypatch.setattr(emissao, "gerar_selado", selar)
    monkeypatch.setattr(emissao, "renderizar", lambda *a, **k: (_pdf("RELATORIO"), "rel.pdf", "x/x"))
    banco = _com_proposta(PostgrestFalso()) if propostas else PostgrestFalso()
    estado, _, deposito = _processar(banco, parametros=_parametros("cotacao", "pdf", propostas))
    assert estado == "succeeded"
    assert bool(chamadas) is selado
    if not selado:
        import pymupdf
        textos = [p.get_text() for p in pymupdf.open(stream=deposito.ler(JOB).conteudo, filetype="pdf")]
        assert "PROPOSTA FICTICIA" in textos[-1]


def test_pacote_leva_o_original_byte_a_byte(dominio):
    estado, _, deposito = _processar(_com_proposta(PostgrestFalso()), parametros=_parametros("pacote", "zip"))
    assert estado == "succeeded"
    with zipfile.ZipFile(io.BytesIO(deposito.ler(JOB).conteudo)) as z:
        assert z.read("propostas/01-CE-1.pdf") == PROPOSTA


@pytest.mark.parametrize("troca", [
    {"aceitas": False}, {"sha": "b" * 64}, {"dados": b"<html>", "sha": __import__("hashlib").sha256(b"<html>").hexdigest()}])
def test_proposta_nao_aceita_trocada_ou_que_nao_e_pdf_nao_sai(dominio, troca):
    estado, patches, _ = _processar(_com_proposta(PostgrestFalso(), **troca),
                                    parametros=_parametros("pacote", "zip"))
    assert estado == "failed" and patches[-1]["erro_codigo"] == "PROPOSAL_UNAVAILABLE"
    assert dominio["registros"] == []


def test_sem_pedir_nada_muda(dominio):
    banco = PostgrestFalso()
    assert _processar(banco)[0] == "succeeded"
    assert not any("cotacao" in str(c.url) for c in banco.chamadas)
    assert "propostas" not in relatorios.PedidoDeRelatorio(tipo="cotacao", formato="pdf").parametros()


@pytest.mark.parametrize("corpo,dono,esperado", [
    ({"tipo": "analitico", "formato": "xlsx"}, USUARIO_A, 422), ({"tipo": "cotacao", "formato": "docx"}, USUARIO_A, 422),
    ({"tipo": "cotacao", "formato": "pdf"}, OUTRO, 403), ({"tipo": "cotacao", "formato": "pdf"}, USUARIO_A, 202)])
def test_pedido_com_proposta_so_pdf_ou_zip_e_so_quem_altera(emissor, dominio, corpo, dono, esperado):
    banco = _banco(dono)
    banco.responder("POST", "api_jobs", 201, [_job()])
    r = _api(emissor, banco).post(URL_REL, headers=_h(emissor, **{"Idempotency-Key": "rel-00009"}),
                                  json={**corpo, "propostas": [RESP]})
    assert r.status_code == esperado, r.text


def test_preparo_oferece_proposta_so_a_quem_altera(emissor, dominio, flags):
    flags["precos_cotacao_externa"] = True
    url = f"/api/v1/precos/pesquisas/{P}/emissao"
    ver = lambda dono: _api(emissor, _com_proposta(_banco(dono))).get(url, headers=_h(emissor)).json()["propostas"]  # noqa: E731
    assert ver(USUARIO_A) == [{"resposta_id": RESP, "fornecedor": "Fornecedor Fictício", "protocolo": "CE-1"}]
    assert ver(OUTRO) == []


# ---------------------------------------------------------------------------
# Barreira por atributo na emissão (auditoria de 31/12/2026, §7): a
# conferência REAL do domínio, sobre a cesta gravada — preparo e worker.
# ---------------------------------------------------------------------------
_CONFERIR_REAL = emissao.conferir_cestas


def _linha(rid, descricao, status="selected"):
    return {"id": rid, "status": status, "descricao_original": descricao,
            "fonte_id": "pncp", "fonte_nome": "PNCP — Prefeitura X", "id_externo": rid,
            "natureza_valor": "homologado", "unidade_original": "UN",
            "unidade_normalizada": "UN", "valor_unitario_original": "10.00",
            "valor_unitario_normalizado": "10.00"}


@pytest.fixture
def cesta_gravada(dominio, monkeypatch):
    from src.precos import cotacoes
    from src.precos import repositorio as repo

    monkeypatch.setattr(emissao, "conferir_cestas", _CONFERIR_REAL)
    monkeypatch.setattr(cotacoes, "politica_automatica", lambda: None)
    monkeypatch.setattr(repo, "referencias_decididas_por_humano", lambda *a: [])
    gravado = {"itens": [], "referencias": {}}
    monkeypatch.setattr(relatorios, "_carregar", lambda pid, tenant: (
        dominio["pesquisa"], gravado["itens"], gravado["referencias"]))
    return gravado


def _contraditoria(gravado):
    gravado["itens"] = [{"id": "i270", "numero": 270, "estado": "completed",
                         "descricao": "LUVA DE CORRER SOLDAVEL 40 MM"}]
    gravado["referencias"] = {"i270": [_linha("r1", "LUVA DE CORRER SOLDAVEL 40 MM"),
                                       _linha("r2", "LUVA DE CORRER SOLDAVEL 20 MM")]}


def _equivalente(gravado):
    gravado["itens"] = [{"id": "i410", "numero": 410, "estado": "completed",
                         "descricao": "VERGALHAO CA-50 10 MM"},
                        {"id": "i120", "numero": 120, "estado": "completed",
                         "descricao": "FITA CREPE 25 MM X 50 M"}]
    gravado["referencias"] = {"i410": [_linha("v1", 'VERGALHAO CA-50 3/8"')],
                              "i120": [_linha("f1", "FITA CREPE 24MM X 50M")]}


def test_preparo_mostra_referencia_de_outra_medida_como_bloqueio(emissor, cesta_gravada):
    _contraditoria(cesta_gravada)
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.status_code == 200, r.text
    bloqueio = r.json()["bloqueio"]
    assert "item 270" in bloqueio and "LUVA DE CORRER SOLDAVEL 20 MM" in bloqueio
    assert "20 mm na fonte; o item pede 40 mm" in bloqueio


def test_preparo_com_equivalencia_comercial_nao_bloqueia(emissor, cesta_gravada):
    _equivalente(cesta_gravada)
    r = _api(emissor, _banco()).get(f"/api/v1/precos/pesquisas/{P}/emissao", headers=_h(emissor))
    assert r.status_code == 200, r.text
    assert r.json()["bloqueio"] == ""


def test_worker_recusa_cesta_gravada_com_referencia_contraditoria(dominio, cesta_gravada):
    _contraditoria(cesta_gravada)
    estado, patches, deposito = _processar(PostgrestFalso())
    assert estado == "failed" and patches[-1]["erro_codigo"] == "RENDER_REFUSED"
    assert "item 270" in patches[-1]["resultado"]["mensagem"]
    assert dominio["renderizados"] == [] and dominio["registros"] == []
    assert deposito.ler(JOB) is None


def test_worker_emite_cesta_com_equivalencia_comercial(dominio, cesta_gravada):
    _equivalente(cesta_gravada)
    estado, _, _ = _processar(PostgrestFalso())
    assert estado == "succeeded" and len(dominio["registros"]) == 1
