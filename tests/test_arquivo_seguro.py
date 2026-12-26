"""
Arquivos inofensivos que IMITAM ataques: a barreira recusa cada um antes
de a biblioteca abrir, e a mensagem não vaza caminho nem exceção.
"""

import io
import json
import os
import sys
import zipfile
from datetime import datetime

import pytest

from src import arquivo_isolado, arquivo_seguro as seguro, planilha, rag
from src.arquivo_seguro import ArquivoRecusado


def _xlsx(linhas=None, abas=1) -> bytes:
    from openpyxl import Workbook

    livro = Workbook()
    for n in range(abas):
        folha = livro.active if n == 0 else livro.create_sheet(f"A{n}")
        for linha in linhas or [["Descrição", "Quantidade", "Unidade"], ["Caneta azul", 10, "un"]]:
            folha.append(linha)
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _mexer(dados: bytes, *, trocar=None, somar=None) -> bytes:
    """Reescreve o pacote trocando partes (`{nome: função}`) ou somando novas."""
    saida = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(dados)) as origem, \
            zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as destino:
        for e in origem.infolist():
            conteudo = origem.read(e)
            if trocar and e.filename in trocar:
                conteudo = trocar[e.filename](conteudo)
            destino.writestr(e.filename, conteudo)
        for nome, conteudo in (somar or {}).items():
            destino.writestr(nome, conteudo)
    return saida.getvalue()


def _docx(texto="Memorando de teste. " * 10) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph(texto)
    saida = io.BytesIO()
    doc.save(saida)
    return saida.getvalue()


def _pdf(texto="Proposta comercial de teste, item 1, dez canetas, valor unitario 2,50.") -> bytes:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), texto)
    return doc.tobytes()


FOLHA = "xl/worksheets/sheet1.xml"


@pytest.mark.parametrize("dados,trecho", [
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 600, "formato antigo"),
    (b"MZ\x90\x00" + b"0" * 600, "válido"),
    (b"<html>oi</html>", "válido"),
    (b"PK\x03\x04quebrado", "válido"),
])
def test_tipo_real_e_nao_extensao(dados, trecho):
    with pytest.raises(ArquivoRecusado, match=trecho):
        seguro.conferir_xlsx(dados)


def test_docx_renomeado_nao_e_planilha():
    with pytest.raises(ArquivoRecusado, match="válido"):
        seguro.conferir_xlsx(_docx())


@pytest.mark.parametrize("nome,trecho", [
    ("xl/vbaProject.bin", "macro"),
    ("xl/activeX/activeX1.xml", "macro"),
    ("xl/embeddings/oleObject1.bin", "embutido"),
    ("xl/externalLinks/externalLink1.xml", "vínculo"),
    ("xl/connections.xml", "vínculo"),
    ("../fora.xml", "estrutura"),
    ("XL/WORKBOOK.XML", "estrutura"),
])
def test_parte_ativa_recusada(nome, trecho):
    with pytest.raises(ArquivoRecusado, match=trecho):
        seguro.conferir_xlsx(_mexer(_xlsx(), somar={nome: b"<x/>"}))


def test_macro_so_no_tipo_de_conteudo():
    dados = _mexer(_xlsx(), trocar={"[Content_Types].xml": lambda x: x.replace(
        b"spreadsheetml.sheet.main+xml", b"spreadsheetml.sheet.main+xml;macroEnabled")})
    with pytest.raises(ArquivoRecusado, match="macro"):
        seguro.conferir_xlsx(dados)


@pytest.mark.parametrize("codificacao", ["utf-8", "utf-16"])
def test_entidade_xml_recusada(codificacao):
    xml = '<!DOCTYPE a [<!ENTITY b "bbbb">]><a>&b;</a>'.encode(codificacao)
    with pytest.raises(ArquivoRecusado, match="estrutura"):
        seguro.conferir_xlsx(_mexer(_xlsx(), somar={"xl/x.xml": xml}))


def test_bomba_de_descompressao_recusada_sem_descompactar(monkeypatch):
    monkeypatch.setattr(seguro, "MAX_DESCOMPACTADO", 1024 * 1024)
    bomba = _mexer(_xlsx(), somar={"xl/media/a.png": b"\0" * (2 * 1024 * 1024)})
    assert len(bomba) < 20_000
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *a, **k: pytest.fail("descompactou"))
    with pytest.raises(ArquivoRecusado, match="grande demais"):
        seguro.conferir_xlsx(bomba)


def test_pacote_com_partes_demais(monkeypatch):
    monkeypatch.setattr(seguro, "MAX_ENTRADAS", 5)
    with pytest.raises(ArquivoRecusado, match="partes"):
        seguro.conferir_xlsx(_xlsx())


@pytest.mark.parametrize("formula", [
    'WEBSERVICE("http://exemplo.invalid/")', "cmd|'/c echo'!A0", 'CALL("x","y")'])
def test_formula_que_sai_da_planilha(formula):
    with pytest.raises(ArquivoRecusado, match="fórmula"):
        seguro.conferir_xlsx(_xlsx([["Descrição", "Unidade"], ["=" + formula, "un"]]))


def test_formula_comum_e_hyperlink_passam():
    from openpyxl import Workbook

    livro = Workbook()
    folha = livro.active
    folha.append(["Descrição", "Quantidade", "Total"])
    folha.append(["Recall de peça", 2, "=B2*3"])
    folha["A2"].hyperlink = "https://exemplo.invalid/item"
    saida = io.BytesIO()
    livro.save(saida)
    seguro.conferir_xlsx(saida.getvalue())


def _folha(corpo: str):
    return lambda _: ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                      f"<sheetData>{corpo}</sheetData></worksheet>").encode()


def _celula(ref: str, texto: str = "x") -> str:
    return f'<c r="{ref}" t="inlineStr"><is><t>{texto}</t></is></c>'


@pytest.mark.parametrize("corpo,trecho", [
    (f'<row r="1048576">{_celula("A1048576")}</row>', "depois da linha"),
    (f'<row r="1">{_celula("XFD1")}</row>', "colunas"),
])
def test_celula_perdida_no_fim_da_grade(corpo, trecho):
    dados = _mexer(_xlsx(), trocar={FOLHA: _folha(corpo)})
    with pytest.raises(ArquivoRecusado, match=trecho):
        seguro.ler_abas(dados)


def test_linhas_demais(monkeypatch):
    monkeypatch.setattr(seguro, "MAX_LINHAS", 3)
    with pytest.raises(ArquivoRecusado, match="linhas"):
        seguro.ler_abas(_xlsx([["a"]] * 4))


def test_linha_em_branco_no_meio_preserva_o_numero():
    tabela = planilha.ler_tabela_xlsx(_xlsx(
        [["Descrição", "Unidade"], ["Caneta", "un"], [None], ["Lápis", datetime(2026, 1, 2)]]))
    assert tabela["linhas"] == [(2, ["Caneta", "un"]), (3, []),
                                (4, ["Lápis", datetime(2026, 1, 2)])]


# -- processo filho --------------------------------------------------------
def test_filho_nao_herda_segredo(monkeypatch):
    monkeypatch.setenv("GOVCONECT_AUTH_ADMIN_KEY", "segredo-de-teste")
    vistos = {}
    real = arquivo_isolado.subprocess.run

    def espiar(*a, **k):
        vistos.update(k["env"])
        return real(*a, **k)

    monkeypatch.setattr(arquivo_isolado.subprocess, "run", espiar)
    assert arquivo_isolado.executar("abas", _xlsx())[0][1] == [2, ["Caneta azul", 10, "un"]]
    assert "segredo-de-teste" not in json.dumps(vistos)
    assert set(vistos) <= set(arquivo_isolado._HERDADAS)


def test_arquivo_que_trava_e_morto_no_prazo(monkeypatch):
    real = arquivo_isolado.subprocess.run

    def lento(comando, **k):
        return real([comando[0], "-c", "import sys, time; sys.stdin.buffer.read(); time.sleep(20)"], **{**k, "timeout": 0.5})

    monkeypatch.setattr(arquivo_isolado.subprocess, "run", lento)
    with pytest.raises(ArquivoRecusado, match="demorou"):
        arquivo_isolado.executar("abas", _xlsx())
    # a vaga volta: a próxima leitura funciona
    monkeypatch.setattr(arquivo_isolado.subprocess, "run", real)
    assert arquivo_isolado.executar("abas", _xlsx())


def test_filho_derrubado_vira_recusa(monkeypatch):
    real = arquivo_isolado.subprocess.run
    monkeypatch.setattr(arquivo_isolado.subprocess, "run", lambda comando, **k: real(
        [comando[0], "-c", "import os; os._exit(9)"], **k))
    with pytest.raises(ArquivoRecusado, match="recursos"):
        arquivo_isolado.executar("abas", _xlsx())


@pytest.mark.skipif(os.name == "nt", reason="RLIMIT só existe em Unix")
def test_teto_de_memoria_do_filho():
    codigo = ("import sys; sys.path.insert(0, %r); from src import arquivo_isolado as a; "
              "a._limitar(); "
              "\ntry:\n    x = bytearray(900 * 1024 * 1024)\nexcept MemoryError:\n    print('barrado')"
              "\ntry:\n    import subprocess; subprocess.run(['true'])\nexcept OSError:\n    print('sem filho')"
              ) % arquivo_isolado._RAIZ
    feito = arquivo_isolado.subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True)
    assert "barrado" in feito.stdout, feito.stderr


# -- texto e anexo ---------------------------------------------------------
def test_mensagem_nao_vaza_detalhe():
    for nome, dados in (("a.pdf", b"%PDF-1.7 lixo"), ("a.docx", b"PK\x03\x04lixo"), ("a.pdf", b"nada")):
        with pytest.raises(rag.ErroRAG) as erro:
            rag.extrair_texto(nome, dados)
        texto = str(erro.value).lower()
        assert not any(t in texto for t in ("traceback", "zipfile", "pypdf", "0x", "/app", "c:\\"))


def test_docx_com_modelo_remoto():
    rel = (b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           b'<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
           b'relationships/attachedTemplate" Target="http://exemplo.invalid/a.dotm" '
           b'TargetMode="External"/></Relationships>')
    with pytest.raises(rag.ErroRAG, match="endereço externo"):
        rag.extrair_texto("m.docx", _mexer(_docx(), somar={"word/_rels/settings.xml.rels": rel}))


def test_docx_e_pdf_legitimos_continuam_lidos():
    assert "Memorando de teste" in rag.extrair_texto("m.docx", _docx())
    assert "Proposta comercial" in rag.extrair_texto("m.pdf", _pdf())


def test_binario_renomeado_para_txt():
    with pytest.raises(rag.ErroRAG, match="não é um arquivo de texto"):
        rag.extrair_texto("a.txt", b"MZ\x00\x01" * 100)


def test_anexo_tipo_pelo_conteudo():
    assert arquivo_isolado.executar("anexo", _pdf(), "proposta.pdf") == "application/pdf"
    assert seguro.conferir_anexo("foto.JPG", b"\xff\xd8\xff\xe0resto") == "image/jpeg"
    for nome, dados in (("a.pdf", b"\xff\xd8\xff"), ("a.exe", b"MZ"), ("a.svg", b"<svg/>"),
                        ("a.html", _pdf()), ("a.pdf", b"")):
        with pytest.raises(ArquivoRecusado):
            seguro.conferir_anexo(nome, dados)


def test_anexo_acima_do_limite():
    with pytest.raises(ArquivoRecusado, match="1 MB"):
        seguro.conferir_anexo("a.pdf", b"%PDF-" + b"0" * (1024 * 1024), limite=1024 * 1024)


@pytest.mark.parametrize("acao", ["/JavaScript", "/J#61vaScript", "/Launch"])
@pytest.mark.parametrize("comprimido", [False, True])
def test_anexo_pdf_ativo(acao, comprimido):
    import pymupdf

    doc = pymupdf.open(stream=_pdf(), filetype="pdf")
    xref = doc.get_new_xref()
    doc.update_object(xref, "<</S %s/JS(app.alert\\(1\\))>>" % acao if acao != "/Launch" else "<</S/Launch/F(x)>>")
    doc.xref_set_key(doc.pdf_catalog(), "OpenAction", f"{xref} 0 R")
    dados = doc.tobytes(use_objstms=1, deflate=True) if comprimido else doc.tobytes()
    if comprimido:
        assert b"/JavaScript" not in dados and b"/Launch" not in dados
    with pytest.raises(ArquivoRecusado, match="script"):
        seguro.conferir_anexo("a.pdf", dados)


def test_anexo_pdf_com_arquivo_embutido():
    import pymupdf

    doc = pymupdf.open(stream=_pdf(), filetype="pdf")
    doc.embfile_add("x.exe", b"MZ", filename="x.exe")
    with pytest.raises(ArquivoRecusado, match="embutido"):
        seguro.conferir_anexo("a.pdf", doc.tobytes())


def test_modelo_com_pagina_gigante():
    import pymupdf

    from src import branding

    doc = pymupdf.open()
    doc.new_page(width=14000, height=14000)
    with pytest.raises(branding.ErroBranding, match="grande demais"):
        branding.renderizar_modelo("m.pdf", doc.tobytes())


# -- exportação --------------------------------------------------------------
def test_celula_segura():
    for perigosa in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1"):
        assert seguro.celula_segura(perigosa) == "'" + perigosa
    assert seguro.celula_segura(-5) == -5 and seguro.celula_segura("caneta") == "caneta"


def test_filho_nao_carrega_numpy():
    """No Linux, com os tetos ligados, as threads do numpy matavam o filho."""
    import subprocess
    import sys

    codigo = ("import sys; from src.arquivo_isolado import _sem_numpy; _sem_numpy(); "
              "import openpyxl, pypdf, pymupdf; print(sys.modules['numpy'], openpyxl.NUMPY)")
    feito = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True,
                           cwd=arquivo_isolado._RAIZ, timeout=60)
    assert feito.stdout.split() == ["None", "False"], feito.stderr[-400:]
