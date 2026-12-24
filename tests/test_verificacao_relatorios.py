"""
O selo de verificação nos relatórios de preços e a entrega registrada.

Documentos fictícios de ponta a ponta no domínio: código, matriz do QR conferida na imagem
impressa no PDF, hash do arquivo final, ordem arquivar → registrar → entregar.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone

import httpx
import pytest

from src.precos import emissao, verificacao as v
from tests.relatorio_cotacao_apoio import cenario

BASE = "https://verifica.exemplo"
QUANDO = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)


def selo() -> v.Selo:
    return v.Selo(v.gerar_codigo(), BASE, QUANDO)


def gerar(formato, tipo, s=None):
    p, i, r = cenario("minima")
    return emissao.renderizar(p, i, r, formato=formato, tipo=tipo, ciencia_doc=None,
                              marca=None, **({"selo": s} if s else {}))


# ---------------------------------------------------------------------------
def test_codigo_tem_80_bits_e_o_formato_do_banco():
    codigos = {v.gerar_codigo() for _ in range(2000)}
    assert len(codigos) == 2000 and len(v.ALFABETO) == 32 and v.TAMANHO == 16
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{16}", c) for c in codigos)


@pytest.mark.parametrize("digitado", [
    "0123-4567-89AB-CDEF", "0123456789abcdef", " 0123 4567 89ab cdef ",
    "O123-4567-89AB-CDEF", "0I23-4567-89AB-CDEF", "0l23-4567-89AB-CDEF",
    "0123\u20114567\u201189AB\u2011CDEF"])
def test_normaliza_o_que_se_digita_do_papel(digitado):
    assert v.normalizar(digitado) == "0123456789ABCDEF"


@pytest.mark.parametrize("ruim", ["", "0123", "0123456789ABCDEFG", "0123-4567-89AB-CDEU",
                                  "../../etc/passwd", "0" * 5000, None, "0123456789ABCDÉF"])
def test_recusa_o_que_nao_e_codigo(ruim):
    assert v.normalizar(ruim) is None


@pytest.mark.parametrize("url,ok", [
    ("https://govconect.com/", True), ("http://localhost:3000", True), ("", True),
    ("http://govconect.com", False), ("https://x.com/app", False),
    ("https://u:p" + "@" + "x.com", False), ("javascript:alert(1)", False)])
def test_endereco_publico_so_https(url, ok):
    if ok:
        assert v.url_publica({v.VARIAVEL_URL: url}).startswith("http")
    else:
        with pytest.raises(ValueError):
            v.url_publica({v.VARIAVEL_URL: url})


# ---------------------------------------------------------------------------
def _texto_docx(conteudo: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        return " ".join(re.sub(r"<[^>]+>", "", z.read(n).decode("utf-8"))
                        for n in z.namelist() if n.endswith(".xml"))


@pytest.mark.parametrize("tipo", ["cotacao", "completo", "resumido"])
def test_docx_leva_codigo_no_corpo_e_no_rodape_qr_e_ressalva(tipo):
    s = selo()
    conteudo, _, _ = gerar("docx", tipo, s)
    texto = _texto_docx(conteudo)
    assert texto.count(s.legivel) >= 2 and v.AVISO in texto
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        assert s.qr_png() in [z.read(n) for n in z.namelist() if n.startswith("word/media/")]
        rodapes = [z.read(n).decode() for n in z.namelist()
                   if re.fullmatch(r"word/footer\d*\.xml", n)]
        assert rodapes and any(s.legivel in r for r in rodapes)
    assert "não tem certificação digital nem código" not in texto


def test_sem_selo_o_documento_e_o_de_antes():
    for formato, tipo in (("docx", "cotacao"), ("docx", "completo"), ("docx", "resumido")):
        texto = _texto_docx(gerar(formato, tipo)[0])
        assert "autenticidade" not in texto.lower() and "/verificar" not in texto
    from openpyxl import load_workbook

    ficha = load_workbook(io.BytesIO(gerar("xlsx", "analitico")[0]))["Identificação"]
    assert not any("verifica" in str(l[0].value).lower() for l in ficha.iter_rows())


def test_xlsx_traz_codigo_e_endereco():
    from openpyxl import load_workbook

    s = selo()
    ficha = load_workbook(io.BytesIO(gerar("xlsx", "analitico", s)[0]))["Identificação"]
    dados = {l[0].value: l[1].value for l in ficha.iter_rows()}
    assert dados["Código de verificação"] == s.legivel and dados["Verificar em"] == s.url


@pytest.fixture
def libreoffice():
    import os
    import shutil

    if not (shutil.which("soffice") or shutil.which("libreoffice")):
        if os.environ.get("GOVDOCS_EXIGIR_LIBREOFFICE") == "1":
            pytest.fail("LibreOffice exigido e ausente")
        pytest.skip("sem LibreOffice")


@pytest.mark.parametrize("tipo", ["cotacao", "analitico_integral", "completo", "resumido"])
def test_pdf_tem_codigo_em_toda_pagina_e_link(libreoffice, tipo):
    import pymupdf

    s = selo()
    doc = pymupdf.open(stream=gerar("pdf", tipo, s)[0], filetype="pdf")
    assert all(s.legivel in pagina.get_text() for pagina in doc)
    assert s.url in {l.get("uri") for p in doc for l in p.get_links()}
    # O QR é impresso com pelo menos 2,5 cm de lado: menor, a câmera não lê.
    lados = [pymupdf.Rect(i["bbox"]).width / 72 * 2.54 for p in doc for i in p.get_image_info()
             if abs(pymupdf.Rect(i["bbox"]).width - pymupdf.Rect(i["bbox"]).height) < 2]
    assert lados and max(lados) >= 2.5


def test_qr_aponta_para_a_pagina_do_codigo():
    import segno

    s = selo()
    esperado = io.BytesIO()
    segno.make(f"{BASE}/verificar/{s.codigo}", error="m", micro=False).save(
        esperado, kind="png", scale=10, border=4)
    assert s.qr_png() == esperado.getvalue()


def test_sem_conversor_o_pdf_selado_e_recusado_em_vez_de_sair_sem_qr(monkeypatch):
    from src import export
    from src.precos.documento_cotacao import ErroDeRenderizacao

    monkeypatch.setattr(export, "_docx_em_pdf", lambda *a, **k: None)
    with pytest.raises(ErroDeRenderizacao):
        gerar("pdf", "completo", selo())


# ---------------------------------------------------------------------------
class SupabaseFalso:
    """Só o bastante para ver a ORDEM e o conteúdo das chamadas."""

    def __init__(self, *, storage=200, rpc=200, codigo=""):
        self.chamadas, self.objetos = [], {}
        self.storage, self.status_rpc, self.codigo = storage, rpc, codigo

    def __call__(self, req: httpx.Request) -> httpx.Response:
        caminho = req.url.path
        self.chamadas.append((req.method, caminho))
        if caminho.startswith("/storage/v1/object/"):
            if req.method == "GET":
                dados = self.objetos.get(caminho)
                return httpx.Response(200 if dados else 404, content=dados or b"")
            if self.storage == 200 and caminho in self.objetos:
                return httpx.Response(400, json={"statusCode": "409", "error": "Duplicate"})
            if self.storage == 200:
                self.objetos[caminho] = req.content
            return httpx.Response(self.storage, json={})
        self.corpo = json.loads(req.content)
        if self.status_rpc != 200:
            return httpx.Response(self.status_rpc, json={"code": self.codigo, "message": "x"})
        return httpx.Response(200, json=[{"codigo": a["codigo"], "numero": n, "estado": "valido"}
                                         for n, a in enumerate(self.corpo["p_arquivos"], 1)])

    def servidor(self):
        return v.ServidorDeVerificacao("https://x.supabase.co", "sb_secret_teste",
                                       transporte=httpx.MockTransport(self))


def _entrega_do_pacote():
    entrega = v.Entrega("p-1", "d" * 64, BASE, QUANDO)
    conteudo, nome = emissao.gerar_selado(
        entrega, lambda f, t, s: (f"{t}.{f}:{s.codigo}".encode(), f"{t}.{f}", ""),
        formato="zip", tipo="pacote", partes=[("pdf", "cotacao"), ("xlsx", "analitico")],
        nome_do_pacote="pacote.zip")
    return entrega, conteudo


def test_pacote_cada_parte_com_o_seu_codigo_e_comprovante_dentro():
    entrega, conteudo = _entrega_do_pacote()
    assert [a.tipo for a in entrega.arquivos] == ["cotacao", "analitico", "pacote"]
    assert len({a.codigo for a in entrega.arquivos}) == 3
    assert entrega.arquivos[-1].hash_arquivo == hashlib.sha256(conteudo).hexdigest()
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        nota = z.read(v.NOME_DO_COMPROVANTE).decode()
    assert all(v.legivel(a.codigo) in nota for a in entrega.arquivos) and v.AVISO in nota


def test_arquiva_todos_antes_de_registrar_e_repetir_e_inofensivo():
    entrega, conteudo = _entrega_do_pacote()
    # ida e volta pelo Redis, como na API
    entrega = v.Entrega.de_json(entrega.para_json())
    falso = SupabaseFalso()
    servidor = falso.servidor()
    for _ in range(2):
        v.registrar_entrega(servidor, entrega, conteudo, tenant_id="t-1", emissor="u-1")
    assert [m for m, c in falso.chamadas[:4]] == ["POST"] * 4
    assert falso.chamadas[3][1] == "/rest/v1/rpc/relatorio_registrar"
    assert len(falso.objetos) == 3
    for a in entrega.arquivos:
        guardado = falso.objetos[f"/storage/v1/object/{v.BUCKET}/t-1/p-1/{a.hash_arquivo}.{a.formato}"]
        assert hashlib.sha256(guardado).hexdigest() == a.hash_arquivo
    assert falso.corpo["p_emissor"] == "u-1" and falso.corpo["p_emitido_em"] == QUANDO.isoformat()


def test_conteudo_trocado_depois_do_selo_nao_e_registrado():
    entrega, conteudo = _entrega_do_pacote()
    falso = SupabaseFalso()
    with pytest.raises((v.RegistroRecusado, zipfile.BadZipFile)):
        v.registrar_entrega(falso.servidor(), entrega, conteudo + b"x", tenant_id="t", emissor="u")
    assert falso.chamadas == []


@pytest.mark.parametrize("falso,erro", [
    (SupabaseFalso(storage=500), v.VerificacaoIndisponivel),
    (SupabaseFalso(rpc=503), v.VerificacaoIndisponivel),
    (SupabaseFalso(rpc=404, codigo="PGRST202"), v.VerificacaoIndisponivel),
    (SupabaseFalso(rpc=403, codigo="42501"), v.RegistroRecusado),
    (SupabaseFalso(rpc=409, codigo="23505"), v.RegistroRecusado)])
def test_falha_vira_erro_nunca_silencio(falso, erro):
    entrega, conteudo = _entrega_do_pacote()
    with pytest.raises(erro):
        v.registrar_entrega(falso.servidor(), entrega, conteudo, tenant_id="t", emissor="u")


def test_original_adulterado_no_armazenamento_nao_e_servido():
    falso = SupabaseFalso()
    falso.objetos[f"/storage/v1/object/{v.BUCKET}/a"] = b"adulterado"
    with pytest.raises(v.VerificacaoIndisponivel):
        falso.servidor().ler("a", hashlib.sha256(b"original").hexdigest())


def test_porta_estreita_da_credencial():
    s = SupabaseFalso().servidor()
    with pytest.raises(ValueError):
        s.rpc("relatorio_revogar", {})
    assert not hasattr(s, "table") and "sb_secret" not in repr(s)
    with pytest.raises(v.VerificacaoIndisponivel):
        v.ServidorDeVerificacao("https://x", "")


# ---------------------------------------------------------------------------
# A tela atual (Streamlit)
# ---------------------------------------------------------------------------
def _tela_com_verificacao(monkeypatch, falso):
    from src import db, governanca
    from src.ui import precos_ui
    from tests.test_relatorio_cotacao_tela import _tela

    at, cliente, c = _tela(monkeypatch, visual=True)
    antes = db.flag_ativa
    monkeypatch.setattr(db, "flag_ativa", lambda n: n == governanca.FLAG_RELATORIO_VERIFICACAO
                        or antes(n))
    monkeypatch.setattr(precos_ui, "_servidor_de_verificacao", falso.servidor)
    return at


def test_tela_registra_antes_de_oferecer_o_download(monkeypatch):
    from tests.test_cotacoes_g2_ui import _botao

    falso = SupabaseFalso()
    at = _tela_com_verificacao(monkeypatch, falso)
    at.run()
    _botao(at, "Relatório de Cotação (DOCX)").click().run()
    assert not at.exception
    assert at.get("download_button")
    codigo = v.legivel(falso.corpo["p_arquivos"][0]["codigo"])
    assert any(codigo in str(c.value) for c in at.caption)
    _botao(at, "Memória analítica (XLSX)").click().run()
    assert falso.corpo["p_arquivos"][0]["tipo"] == "analitico"


def test_tela_sem_registro_nao_oferece_arquivo(monkeypatch):
    from tests.test_cotacoes_g2_ui import _botao

    at = _tela_com_verificacao(monkeypatch, SupabaseFalso(rpc=503))
    at.run()
    _botao(at, "Relatório de Cotação (DOCX)").click().run()
    assert not at.get("download_button")
    assert any("registro de autenticidade" in str(e.value) for e in at.error)
